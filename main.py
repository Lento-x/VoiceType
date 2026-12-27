"""VoiceType 主程序入口：串联全局快捷键、上下文感知、麦克风录音、大模型转写润色、无感上屏、玻璃胶囊与系统托盘。"""

from __future__ import annotations

import concurrent.futures
import ctypes
import logging
import os
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from clipboard_paste import focused_control, foreground_window, paste_text_safely, set_clipboard_text
from config import ConfigManager, get_app_dir
from context_reader import ContextReader, ContextSnapshot
from hotkey import HoldHotkeyListener
from hotkey_keys import display_shortcuts
from recorder import AudioRecorder
from recordings import Clip, Recordings
from recording_window import RecordingWindow
from settings_ui import SettingsWindow
from startup import is_autostart_enabled, set_autostart
from transcriber import Transcriber, TranscriptionError, TranscriptionRequest, create_transcriber
from ui import (
    MODE_LABELS,
    SoundFeedback,
    StatusCapsule,
    TrayManager,
    create_tray_icon_image,
    enable_dpi_awareness,
)

logger = logging.getLogger("voicetype")

ERROR_ALREADY_EXISTS = 183


def setup_logging() -> None:
    """初始化日志（文件滚动日志 + 有控制台时的标准输出日志，兼容 PyInstaller --noconsole）。"""
    log_dir = get_app_dir() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "voicetype.log"

    handlers: list[logging.Handler] = [
        RotatingFileHandler(
            log_file,
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
    ]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


class SingleInstanceLock:
    """基于 Windows Named Mutex 的单实例锁，避免重复启动多个托盘实例。"""

    def __init__(self, name: str = "Local\\VoiceType_Windows_SingleInstance") -> None:
        self.name = name
        self._handle: int | None = None

    def acquire(self) -> bool:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, self.name)
        if not handle:
            return True
        if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
            kernel32.CloseHandle(handle)
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle:
            try:
                ctypes.WinDLL("kernel32").CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


class VoiceTypeApp:
    """全局语音转文字常驻应用主控制器。"""

    def __init__(self) -> None:
        self.config = ConfigManager()
        self._state_lock = threading.Lock()
        self._capture_lock = threading.RLock()
        self._capture_number = 0
        self._selected_provider = ""
        self._destination_revision = 0
        self._capture_revision = self._last_revision = -1
        self._capture_target = 0
        self._last_target = 0
        self._capture_focus = 0
        self._last_focus = 0
        self._last_wav_id: tuple[Path, int, int] | None = None
        self._pending_text = ""
        self._history_window: RecordingWindow | None = None
        self._busy_transcribing = False
        self._shutting_down = False
        self._transcriber: Transcriber | None = None
        self._pending_ctx_future: concurrent.futures.Future[ContextSnapshot] | None = None
        self._last_context_snapshot: ContextSnapshot | None = None
        self._last_context_text: str = ""

        ui_cfg = self.config.data.get("ui", {})
        self.capsule = StatusCapsule(
            position=str(ui_cfg.get("position", "bottom_center")),
            opacity=float(ui_cfg.get("opacity", 0.94)),
            show_waveform=bool(ui_cfg.get("show_waveform", True)),
            margin_x=int(ui_cfg.get("margin_x", 24)),
            margin_y=int(ui_cfg.get("margin_y", 24)),
        )

        sound_cfg = self.config.data.get("sound_feedback", {})
        self.sound = SoundFeedback(
            enabled=bool(sound_cfg.get("enabled", True)),
            start_freq=int(sound_cfg.get("start_freq", 880)),
            stop_freq=int(sound_cfg.get("stop_freq", 660)),
            error_freq=int(sound_cfg.get("error_freq", 400)),
            duration_ms=int(sound_cfg.get("duration_ms", 45)),
            volume=float(sound_cfg["volume"]),
        )

        ctx_cfg = self.config.context_config
        self.context_reader = ContextReader(
            enabled=bool(ctx_cfg.get("enabled", True)),
            read_uia=bool(ctx_cfg.get("read_uia", True)),
            use_session_memory=bool(ctx_cfg.get("use_session_memory", True)),
            max_chars=int(ctx_cfg.get("max_chars", 600)),
            session_memory_max_items=int(ctx_cfg.get("session_memory_max_items", 6)),
            session_memory_ttl_seconds=float(ctx_cfg.get("session_memory_ttl_seconds", 300)),
            privacy_blacklist=ctx_cfg.get("privacy_blacklist"),
        )

        audio_cfg = self.config.data.get("audio", {})
        self.recorder = AudioRecorder(
            sample_rate=int(audio_cfg.get("sample_rate", 16000)),
            channels=int(audio_cfg.get("channels", 1)),
            device=audio_cfg.get("device"),
            fast_start=bool(audio_cfg.get("fast_start", True)),
            max_duration_seconds=float(self.config.data.get("max_duration_seconds", 600)),
            on_level=self.capsule.update_level,
        )

        self.hotkey_listener = HoldHotkeyListener(
            hotkey=str(self.config.data.get("hotkey", "alt_r")),
            on_press=self._handle_hotkey_press,
            on_release=self._handle_hotkey_release,
            on_prepare=self.recorder.prepare,
            allow_injected_hotkey=bool(self.config.data.get("allow_injected_hotkey", True)),
            mouse_hotkey=self.config.data["mouse_hotkey"],
            suppress_mouse_hotkey=self.config.data["suppress_mouse_hotkey"],
            suppress_hotkey=bool(self.config.data.get("suppress_hotkey", True)),
        )

        self.settings_window = SettingsWindow(
            on_history=self._open_history,
            root=self.capsule.root,
            config_manager=self.config,
            on_saved=self._reload_config,
            hotkey_listener=self.hotkey_listener,
            on_preview_capsule=lambda: self.capsule.preview_demo(**self.settings_window.draft_appearance()),
            on_preview_sound=self.sound.preview,
            icon_image_factory=create_tray_icon_image,
        )

        self.tray = TrayManager(
            get_provider=lambda: self.config.provider,
            get_provider_labels=self.config.provider_labels,
            get_mode=lambda: self.config.mode,
            get_hotkey=self._shortcut_label,
            has_cached_audio=self._has_cached_audio,
            on_open_settings=self._open_settings_window,
            on_switch_provider=lambda value: self._queue_setting_change(self._switch_provider, value),
            on_switch_mode=lambda value: self._queue_setting_change(self._switch_mode, value),
            on_retry_last=self._retry_last_transcription,
            on_history=lambda: self.capsule.run_on_main_thread(self._open_history),
            on_open_config=self._open_config_file,
            on_reload_config=lambda: self._queue_setting_change(self._reload_config),
            on_exit=self.shutdown,
            get_autostart=is_autostart_enabled,
            on_toggle_autostart=self._toggle_autostart,
            get_context_enabled=lambda: bool(self.config.context_config.get("enabled", True)),
            on_toggle_context=lambda: self._queue_setting_change(self._toggle_context),
            has_pending_text=lambda: bool(self._pending_text),
            on_copy_pending=self._copy_pending,
        )

        self._rebuild_transcriber()

    # ---- 后端与配置管理 ----

    def _shortcut_label(self) -> str:
        return display_shortcuts(self.config.data["hotkey"], self.config.data.get("mouse_hotkey", ""))

    def _queue_setting_change(self, change, *args) -> None:
        # 托盘和设置窗口在同一线程提交配置，不能同时替换同一个文件。
        def apply_change() -> None:
            if self._shutting_down:
                return
            try:
                change(*args)
            except (OSError, ValueError) as exc:
                self.tray.notify(f"设置未保存，{exc}")
        self.capsule.run_on_main_thread(apply_change)

    def _rebuild_transcriber(self) -> None:
        with self._state_lock:
            previous = self._transcriber
            try:
                self._transcriber = create_transcriber(self.config)
            except (ValueError, TranscriptionError):
                self._transcriber = None
                logger.warning("当前转写服务的配置无效，请打开设置检查。")
            if (self._selected_provider != self.config.provider or
                    any(getattr(previous, name, None) != getattr(self._transcriber, name, None)
                        for name in ("api_key", "base_url", "audio_mode", "asr_endpoint"))):
                self._selected_provider = self.config.provider
                self._destination_revision += 1
                self._last_context_snapshot = None
                self._last_context_text = ""
                self.context_reader.memory.clear()
            if self._transcriber is None:
                return
            logger.info(
                "已就绪转写后端: provider=%s, mode=%s, hotkey=%s, context=%s",
                self.config.provider,
                self.config.mode,
                self.config.data.get("hotkey"),
                bool(self.config.context_config.get("enabled", True)),
            )

    @property
    def recordings(self) -> Recordings:
        return Recordings(self.config.config_path.parent / "recordings", self.config.last_recording_path)

    def _open_history(self) -> None:
        if not self._history_window:
            self._history_window = RecordingWindow(self.capsule.root, self)
        self._history_window.open()

    def _refresh_history(self) -> None:
        if getattr(self, "_history_window", None) and not self._shutting_down:
            self.capsule.run_on_main_thread(self._history_window.refresh)

    def delete_recording(self, clip: Clip) -> None:
        with self._capture_lock:
            if self._busy_transcribing or self.recorder.is_recording:
                raise OSError("请在录音或转写完成后再删除。")
            self.recordings.delete(clip)
            if self._last_wav_id == clip.identity:
                self._last_wav_id = self._last_context_snapshot = None
                self._last_context_text = ""
                self._last_target = self._last_focus = 0
            self.tray.refresh_menu()

    def retry_recording(self, clip: Clip, revision: int) -> bool:
        with self._capture_lock:
            if (self._shutting_down or self._busy_transcribing or self.recorder.is_recording
                    or self._destination_revision != revision or self.recordings.get(clip.path) != clip):
                return False
            self._start_transcription_task(clip.path, revision=revision, history_only=True)
            return True

    def _has_cached_audio(self) -> bool:
        try:
            return self.recordings.latest() is not None
        except OSError:
            return False

    def _copy_pending(self) -> None:
        with self._state_lock:
            pending = self._pending_text
        if not pending or self._shutting_down:
            return
        try:
            set_clipboard_text(pending, bool(self.config.data.get("exclude_from_clipboard_history", True)))
        except Exception:
            self.tray.notify("剪贴板暂时不可用，转写仍可从托盘复制。")
            return
        with self._state_lock:
            if self._pending_text == pending:
                self._pending_text = ""
        self.tray.refresh_menu()
        self.tray.notify("已复制转写文本，可在目标窗口粘贴。")

    def _switch_provider(self, provider_name: str) -> None:
        if provider_name == self.config.provider or provider_name not in self.config.provider_labels():
            return
        self.config.update_top_level_field("provider", provider_name)
        self._rebuild_transcriber()
        self.tray.refresh_menu()
        label = self.config.provider_labels().get(provider_name, provider_name)
        if not self.config.get_api_key(provider_name):
            self.tray.notify(f"已切换至 {label}，但尚未检测到该平台的 API Key，已为你打开设置窗口。")
            self._open_settings_window()
        else:
            self.tray.notify(f"已切换语音后端至：{label}")

    def _switch_mode(self, mode_name: str) -> None:
        if mode_name == self.config.mode:
            return
        self.config.update_top_level_field("mode", mode_name)
        self.tray.refresh_menu()
        label = MODE_LABELS.get(mode_name, mode_name)
        self.tray.notify(f"已切换转写模式：{label}")

    def _open_settings_window(self) -> None:
        self.capsule.run_on_main_thread(self.settings_window.open)

    def _toggle_autostart(self) -> None:
        ok, msg = set_autostart(not is_autostart_enabled())
        self.tray.refresh_menu()
        self.tray.notify(msg if ok else f"开机自启切换失败：{msg}")

    def _toggle_context(self) -> None:
        ctx_cfg = self.config.data.setdefault("context", {})
        new_val = not bool(ctx_cfg.get("enabled", True))
        ctx_cfg["enabled"] = new_val
        try:
            self.config.save()
        except Exception:
            ctx_cfg["enabled"] = not new_val
            raise
        self._apply_context_settings()
        self.tray.refresh_menu()
        self.tray.notify("已开启上下文同音纠偏" if new_val else "已关闭上下文同音纠偏")

    def _apply_context_settings(self) -> None:
        ctx_cfg = self.config.context_config
        policy_changed = (ctx_cfg.get("privacy_blacklist") != self.context_reader.privacy_blacklist or
                          ctx_cfg.get("max_chars") != self.context_reader.max_chars)
        if (policy_changed or not ctx_cfg.get("enabled") or not ctx_cfg.get("read_uia")
                or not ctx_cfg.get("use_session_memory")):
            with self._state_lock:
                if self._pending_ctx_future is not None:
                    self._pending_ctx_future.cancel()
                self._last_context_text = ""
                self._last_context_snapshot = None
                self._pending_ctx_future = None
        self.context_reader.update_settings(
            enabled=bool(ctx_cfg.get("enabled", True)),
            read_uia=bool(ctx_cfg.get("read_uia", True)),
            use_session_memory=bool(ctx_cfg.get("use_session_memory", True)),
            max_chars=int(ctx_cfg.get("max_chars", 600)),
            session_memory_max_items=int(ctx_cfg.get("session_memory_max_items", 6)),
            session_memory_ttl_seconds=float(ctx_cfg.get("session_memory_ttl_seconds", 300)),
            privacy_blacklist=ctx_cfg.get("privacy_blacklist"),
        )

    def _open_config_file(self) -> None:
        self.config.ensure_config_exists()
        try:
            os.startfile(str(self.config.config_path))  # type: ignore[attr-defined]
        except Exception as exc:
            logger.error("打开配置文件失败: %s", exc)
            self.tray.notify(f"无法打开配置文件：{exc}")

    def _reload_config(self) -> None:
        try:
            self.config.load()
            if self.config.load_error:
                self.tray.notify(self.config.load_error)
                return
            self._rebuild_transcriber()
            self._apply_context_settings()

            audio_cfg = self.config.data.get("audio", {})
            self.recorder.update_settings(
                sample_rate=int(audio_cfg.get("sample_rate", 16000)),
                channels=int(audio_cfg.get("channels", 1)),
                device=audio_cfg.get("device"),
                fast_start=bool(audio_cfg.get("fast_start", True)),
                max_duration_seconds=float(self.config.data.get("max_duration_seconds", 600)),
            )
            self.hotkey_listener.request_prepare()

            sound_cfg = self.config.data.get("sound_feedback", {})
            self.sound.update(
                enabled=bool(sound_cfg.get("enabled", True)),
                start_freq=int(sound_cfg.get("start_freq", 880)),
                stop_freq=int(sound_cfg.get("stop_freq", 660)),
                error_freq=int(sound_cfg.get("error_freq", 400)),
                duration_ms=int(sound_cfg.get("duration_ms", 45)),
                volume=float(sound_cfg["volume"]),
            )

            ui_cfg = self.config.data.get("ui", {})
            self.capsule.update_appearance(
                position=str(ui_cfg.get("position", "bottom_center")),
                opacity=float(ui_cfg.get("opacity", 0.94)),
                show_waveform=bool(ui_cfg.get("show_waveform", True)),
                margin_x=int(ui_cfg.get("margin_x", 24)),
                margin_y=int(ui_cfg.get("margin_y", 24)),
            )

            self.hotkey_listener.update_hotkey(
                allow_injected_hotkey=bool(self.config.data.get("allow_injected_hotkey", True)),
                mouse_hotkey=self.config.data["mouse_hotkey"],
                suppress_mouse_hotkey=self.config.data["suppress_mouse_hotkey"],
                hotkey=str(self.config.data.get("hotkey", "alt_r")),
                suppress_hotkey=bool(self.config.data.get("suppress_hotkey", True)),
            )
            self.tray.refresh_menu()
            self.tray.notify(
                f"设置已生效：{self.config.provider_labels().get(self.config.provider, self.config.provider)} · "
                f"{MODE_LABELS.get(self.config.mode, self.config.mode)} | 快捷键 {self._shortcut_label()}"
            )
        except Exception as exc:
            logger.exception("重新加载配置失败")
            self.tray.notify(f"重新加载配置失败：{exc}")

    # ---- 核心交互流程：按住录音 + 后台抓上下文 -> 批处理转写 -> 自动上屏 ----

    def _handle_hotkey_press(self) -> None:
        with self._capture_lock:
            if self.hotkey_listener.current_press_held():
                self._begin_capture()

    def _begin_capture(self) -> None:
        with self._state_lock:
            if self._shutting_down or self._busy_transcribing or self.recorder.is_recording:
                return
            self._capture_revision = self._destination_revision

        try:
            self._capture_number += 1
            number = self._capture_number
            self._capture_target = foreground_window()
            self._capture_focus = focused_control(self._capture_target)
            started = self.recorder.start(
                on_max_duration=lambda: self._handle_hotkey_release(number),
                still_requested=self.hotkey_listener.current_press_held,
            )
        except Exception as exc:
            logger.error("启动录音失败: %s", exc)
            self.sound.play_error()
            self.capsule.show_error("麦克风打开失败")
            self.tray.notify(f"无法启动录音：{exc}")
            return

        if started:
            self.sound.play_start()
            self.capsule.show_listening("正在聆听")
            self.tray.set_state("listening")

            # 在用户说话期间后台静默读取上下文，几乎零额外延迟
            ctx_future = self.context_reader.capture_async(self._capture_target)
            with self._state_lock:
                self._pending_ctx_future = ctx_future

            def _on_ctx_ready(fut: concurrent.futures.Future[ContextSnapshot]) -> None:
                try:
                    snap = fut.result()
                    if (self._pending_ctx_future is fut and self.recorder.is_recording
                            and not snap.blocked_by_privacy and self.context_reader.enabled):
                        if snap.dialog_text or snap.draft_text or snap.recent_history:
                            self.capsule.update_sub_text("上下文")
                except Exception:
                    pass

            ctx_future.add_done_callback(_on_ctx_ready)

    def _handle_hotkey_release(self, number: int | None = None) -> None:
        with self._capture_lock:
            if number is not None and number != self._capture_number:
                return
            self._finish_capture()

    def _finish_capture(self) -> None:
        if self._shutting_down or not self.recorder.is_recording:
            return

        min_dur = float(self.config.data.get("min_duration_seconds", 0.4))
        try:
            result = self.recorder.stop(output_path=self.recordings.new_path(), min_duration_seconds=min_dur)
        except Exception:
            self.recorder.abort()
            self._pending_ctx_future = None
            self.tray.set_state("idle")
            self.capsule.show_error("录音保存失败")
            logger.exception("结束录音失败")
            return

        with self._state_lock:
            ctx_future = self._pending_ctx_future
            self._pending_ctx_future = None

        if not result.saved or result.audio_path is None:
            if ctx_future is not None:
                ctx_future.cancel()
            self.capsule.hide()
            self.tray.set_state("idle")
            if result.reason == "error" and result.error:
                self.sound.play_error()
                self.tray.notify(f"保存录音失败：{result.error}")
            return

        self.sound.play_stop()
        # 取出刚才后台采集好的上下文（通常早已完成，最多宽限 0.15s）
        snapshot: ContextSnapshot | None = None
        context_text = ""
        if ctx_future is not None and self.context_reader.enabled:
            try:
                snapshot = ctx_future.result(timeout=0.15)
                max_chars = int(self.config.context_config.get("max_chars", 600))
                context_text = snapshot.format_for_prompt(max_chars=max_chars)
            except Exception:
                snapshot = None
                context_text = ""

        with self._state_lock:
            self._last_revision = self._capture_revision
            if self._last_revision != self._destination_revision:
                snapshot, context_text = None, ""
            self._last_context_snapshot = snapshot
            self._last_context_text = context_text
            self._last_target = self._capture_target
            self._last_focus = self._capture_focus
            self._last_wav_id = self._wav_id(result.audio_path)

        self._start_transcription_task(result.audio_path, context_text, snapshot, self._capture_target,
                                       self._capture_focus, self._capture_revision)

    @staticmethod
    def _wav_id(path: Path) -> tuple[Path, int, int] | None:
        try:
            stat = path.stat()
            return path, stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def _retry_last_transcription(self) -> None:
        with self._capture_lock:
            self._retry_cached()

    def _retry_cached(self) -> None:
        audio_path = self.recordings.latest()
        if not audio_path:
            self.tray.notify("暂无可重试的录音缓存。")
            return
        if self.recorder.is_recording or self._busy_transcribing:
            self.tray.notify("当前正在录音或转写中，请稍后再试。")
            return
        logger.info("手动触发重试上次转写: %s", audio_path)
        with self._state_lock:
            revision = self._destination_revision
            same_wav = (revision == self._last_revision and self._last_wav_id is not None
                        and self._wav_id(audio_path) == self._last_wav_id)
            snap = self._last_context_snapshot if same_wav and self.context_reader.enabled else None
            ctx_text = self._last_context_text if snap is not None else ""
            target = self._last_target if same_wav else 0
            focus = self._last_focus if same_wav else 0
        self._start_transcription_task(audio_path, ctx_text, snap, target, focus, revision)

    def _start_transcription_task(
        self,
        audio_path: Path,
        context_text: str = "",
        snapshot: ContextSnapshot | None = None,
        target_hwnd: int = 0,
        target_focus: int = 0,
        revision: int | None = None,
        history_only: bool = False,
    ) -> None:
        with self._state_lock:
            if self._busy_transcribing or self._shutting_down:
                return
            self._busy_transcribing = True

        sub_hint = "上下文" if context_text else ""
        self.capsule.show_transcribing("正在转写", sub_text=sub_hint)
        self.tray.set_state("transcribing")

        worker = threading.Thread(
            target=self._transcription_worker,
            args=(audio_path, context_text, snapshot, target_hwnd, target_focus, revision, history_only),
            name="TranscribeWorker",
            daemon=True,
        )
        try:
            worker.start()
        except RuntimeError:
            with self._state_lock:
                self._busy_transcribing = False
            self.capsule.show_error("无法开始转写")
            self.tray.set_state("idle")

    def _transcription_worker(
        self,
        audio_path: Path,
        context_text: str,
        snapshot: ContextSnapshot | None,
        target_hwnd: int = 0,
        target_focus: int = 0,
        revision: int | None = None,
        history_only: bool = False,
    ) -> None:
        def store(state: str, message: str = "", text: str = "") -> bool:
            try:
                self.recordings.update(audio_path, state, text=text, message=message)
                self._refresh_history()
                return True
            except OSError as error:
                logger.warning("录音历史状态写入失败 (%s)", type(error).__name__)
                return False

        def progress(index: int, total: int) -> None:
            if self._shutting_down or (revision is not None and revision != self._destination_revision):
                raise TranscriptionError("供应商已更改，分段上传已停止。请确认后重新转写。")
            self.capsule.show_transcribing("正在转写", sub_text=f"{index}/{total}")

        completed = False
        prompt_clip = None
        try:
            if self._shutting_down:
                return
            if not store("pending"):
                raise TranscriptionError("无法写入录音记录，请检查可用空间后重试。")
            with self._state_lock:
                if revision is not None and revision != self._destination_revision:
                    raise TranscriptionError("录音期间更换了供应商或账号，尚未上传录音。请确认托盘中的当前供应商。")
                transcriber = self._transcriber or create_transcriber(self.config)

            ctx_cfg = self.config.context_config
            req = TranscriptionRequest(
                audio_path=audio_path,
                progress=progress,
                mode=self.config.mode,
                system_prompt=str(self.config.data.get("system_prompt", "")),
                verbatim_prompt=str(self.config.data.get("verbatim_prompt", "")),
                custom_vocabulary=self.config.custom_vocabulary,
                context_text=context_text if ctx_cfg.get("enabled", True) else "",
                always_polish_with_context=bool(ctx_cfg.get("always_polish_with_context", True)),
            )
            text = transcriber.transcribe(req)
            if self._shutting_down:
                return

            if not text or not text.strip():
                logger.info("转写结果为空（可能是纯静音片段）")
                store("empty", "未识别出文字，请试听录音并检查麦克风。")
                self.capsule.show_error("未识别出文字")
                self.tray.notify("未识别出文字，已保留原音。可从录音历史试听或重试。")
                return

            completed = True
            saved = store("pending" if history_only else "success", text=text)
            if not saved:
                self.tray.notify("历史记录未能写入，请检查可用空间。可从托盘复制本次转写。")
                with self._state_lock:
                    self._pending_text = text
            logger.info("转写成功 (%d 字符, ctx=%d字)", len(text), len(req.context_text))
            if history_only:
                try:
                    set_clipboard_text(text, bool(self.config.data.get("exclude_from_clipboard_history", True)))
                except Exception:
                    store("pending", "转写已完成，复制失败。请点「复制文字」。", text)
                    with self._state_lock:
                        self._pending_text = text
                    self.capsule.show_error("剪贴板不可用")
                    self.tray.notify("转写已完成，复制失败。请从录音历史或托盘复制，原音已保留。")
                    return
                if store("success", text=text):
                    prompt_clip = self.recordings.get(audio_path)
                self.capsule.show_success("已复制")
                return
            try:
                same_field = self.context_reader.matches_capture(target_hwnd, snapshot)
            except Exception as exc:
                # 目标检查失败时禁止按键，但仍尊重用户明确开启的本机历史记录。
                logger.warning("无法确认原输入框 (%s)", type(exc).__name__)
                same_field = False
            restore_delay = float(self.config.data.get("clipboard_restore_delay", 0.3))
            exclude_hist = bool(self.config.data.get("exclude_from_clipboard_history", True))
            history_requested = False
            try:
                pasted = (same_field or not exclude_hist) and paste_text_safely(
                    text=text, restore_delay=restore_delay, exclude_from_history=exclude_hist,
                    target_hwnd=target_hwnd if same_field else 0, target_focus=target_focus if same_field else 0,
                    cancelled=lambda: self._shutting_down,
                )
                history_requested = not exclude_hist
            except Exception as exc:
                logger.warning("自动粘贴未完成 (%s)", type(exc).__name__)
                pasted = False
            if self._shutting_down:
                return
            if not pasted:
                with self._state_lock:
                    self._pending_text = text
                if history_requested:
                    self.capsule.show_error("按 Win + V 取回")
                    self.tray.notify("转写完成，未自动粘贴。请按 Win + V 查找，或从托盘选择“复制未上屏的转写”。")
                else:
                    self.capsule.show_error("请从托盘复制")
                    self.tray.notify("转写已完成，未能安全粘贴。请在托盘菜单选择“复制未上屏的转写”。")
                return
            # 写入短期滚动记忆，供下一句上下文纠偏使用
            with self._state_lock:
                if revision is None or revision == self._destination_revision:
                    self.context_reader.record_transcription(snapshot, text)
            self.capsule.show_success("已上屏", auto_hide_ms=650)

        except TranscriptionError as exc:
            if not completed:
                store("failed", str(exc))
            if self._shutting_down:
                return
            logger.error("语音转写失败: %s", exc)
            self.sound.play_error()
            reason = next((hint for hint in ("余额不足", "密钥无效", "访问被拒绝", "请求超时", "上传超时",
                                                "服务繁忙", "请求过于频繁", "服务处理超时") if hint in str(exc)),
                          "转写失败")
            self.capsule.show_error(reason)
            self.tray.notify(f"{exc}\n原音已保留，请从托盘的“录音历史”重试。")
        except Exception as exc:
            if not completed:
                store("failed", "处理异常，请检查网络、供应商设置和磁盘空间。")
            if self._shutting_down:
                return
            logger.error("转写或自动粘贴阶段发生未预期异常 (%s)", type(exc).__name__)
            self.sound.play_error()
            self.capsule.show_error("转写异常")
            self.tray.notify("处理异常，音频已保留。请检查配置，或在托盘菜单中重试。")
        finally:
            with self._state_lock:
                self._busy_transcribing = False
            if not self._shutting_down:
                self.tray.set_state("idle")
                self._refresh_history()
                if prompt_clip and prompt_clip.state == "success" and self._history_window:
                    self.capsule.run_on_main_thread(lambda: self._history_window.ask_delete(prompt_clip))

    # ---- 启动与优雅退出 ----

    def run(self) -> None:
        self.tray.start_background()
        self.hotkey_listener.start()

        def _startup_hint() -> None:
            if self._shutting_down:
                return
            prov_label = self.config.provider_labels().get(self.config.provider, "请重新选择供应商")
            hotkey = self.config.data.get("hotkey", "alt_r")
            if self.config.load_error:
                self.tray.notify(self.config.load_error)
            elif not self.config.get_api_key():
                self.tray.notify(
                    f"未检测到 {prov_label} API Key，已为你打开设置窗口，请填入密钥并点击保存。"
                )
                self._open_settings_window()
            else:
                logger.info("VoiceType 启动完成，按住 %s 开始说话", hotkey)

        threading.Timer(1.0, _startup_hint).start()
        self.capsule.run()

    def shutdown(self) -> None:
        with self._state_lock:
            if self._shutting_down:
                return
            self._shutting_down = True
            self._pending_text = ""

        logger.info("正在退出 VoiceType...")
        for action in (
            self.hotkey_listener.stop,
            self.recorder.abort,
            self.context_reader.stop,
            self.sound.stop,
            self.tray.stop,
        ):
            try:
                action()
            except Exception:
                pass
        self.capsule.stop()


def _installation_check() -> int:
    """离线核对单文件包的运行依赖，不读用户设置、不启动监听、托盘、录音或网络。"""
    import tkinter
    import certifi
    import sounddevice
    from config import get_bundle_dir
    from hotkey import parse_hotkey_spec

    if not (get_bundle_dir() / "config.example.yaml").is_file() or not Path(certifi.where()).is_file():
        return 2
    if not tkinter.Tcl().eval("info patchlevel") or not sounddevice.get_portaudio_version()[0]:
        return 3
    if not parse_hotkey_spec("alt_r") or create_tray_icon_image("idle").size != (64, 64):
        return 4
    return 0


def main() -> int:
    if sys.argv[1:] == ["--self-test"]:
        try:
            return _installation_check()
        except Exception:
            return 1
    enable_dpi_awareness()
    setup_logging()

    instance_lock = SingleInstanceLock()
    if not instance_lock.acquire():
        logger.warning("检测到 VoiceType 已在运行，取消重复启动")
        try:
            ctypes.WinDLL("user32").MessageBoxW(
                None,
                "VoiceType 已在右下角系统托盘中运行，无需重复启动。",
                "VoiceType",
                0x40,
            )
        except Exception:
            pass
        return 0

    app = VoiceTypeApp()

    def _on_signal(_signum, _frame) -> None:
        app.shutdown()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    try:
        app.run()
    finally:
        app.shutdown()
        instance_lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
