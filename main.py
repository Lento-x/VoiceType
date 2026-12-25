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

from clipboard_paste import paste_text_safely
from config import ConfigManager, get_app_dir
from context_reader import ContextReader, ContextSnapshot
from hotkey import HoldHotkeyListener
from recorder import AudioRecorder
from settings_ui import SettingsWindow
from startup import is_autostart_enabled, set_autostart
from transcriber import Transcriber, TranscriptionError, TranscriptionRequest, create_transcriber
from ui import (
    MODE_LABELS,
    PROVIDER_LABELS,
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
            max_duration_seconds=float(self.config.data.get("max_duration_seconds", 120)),
            on_level=self.capsule.update_level,
            on_max_duration=self._handle_hotkey_release,
        )

        self.hotkey_listener = HoldHotkeyListener(
            hotkey=str(self.config.data.get("hotkey", "alt_r")),
            on_press=self._handle_hotkey_press,
            on_release=self._handle_hotkey_release,
            suppress_hotkey=bool(self.config.data.get("suppress_hotkey", True)),
        )

        self.settings_window = SettingsWindow(
            root=self.capsule.root,
            config_manager=self.config,
            on_saved=self._reload_config,
            on_preview_capsule=self.capsule.preview_demo,
            icon_image_factory=create_tray_icon_image,
        )

        self.tray = TrayManager(
            get_provider=lambda: self.config.provider,
            get_mode=lambda: self.config.mode,
            get_hotkey=lambda: str(self.config.data.get("hotkey", "alt_r")),
            has_cached_audio=self._has_cached_audio,
            on_open_settings=self._open_settings_window,
            on_switch_provider=self._switch_provider,
            on_switch_mode=self._switch_mode,
            on_retry_last=self._retry_last_transcription,
            on_open_config=self._open_config_file,
            on_reload_config=self._reload_config,
            on_exit=self.shutdown,
            get_autostart=is_autostart_enabled,
            on_toggle_autostart=self._toggle_autostart,
            get_context_enabled=lambda: bool(self.config.context_config.get("enabled", True)),
            on_toggle_context=self._toggle_context,
        )

        self._rebuild_transcriber()

    # ---- 后端与配置管理 ----

    def _rebuild_transcriber(self) -> None:
        with self._state_lock:
            self._transcriber = create_transcriber(self.config)
            logger.info(
                "已就绪转写后端: provider=%s, mode=%s, hotkey=%s, context=%s",
                self.config.provider,
                self.config.mode,
                self.config.data.get("hotkey"),
                bool(self.config.context_config.get("enabled", True)),
            )

    def _has_cached_audio(self) -> bool:
        path = self.config.last_recording_path
        return path.exists() and path.stat().st_size > 44

    def _switch_provider(self, provider_name: str) -> None:
        if provider_name == self.config.provider:
            return
        self.config.update_top_level_field("provider", provider_name)
        self._rebuild_transcriber()
        self.tray.refresh_menu()
        label = PROVIDER_LABELS.get(provider_name, provider_name)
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
        self.config.save()
        self._apply_context_settings()
        self.tray.refresh_menu()
        self.tray.notify("已开启上下文同音纠偏" if new_val else "已关闭上下文同音纠偏")

    def _apply_context_settings(self) -> None:
        ctx_cfg = self.config.context_config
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
            self._rebuild_transcriber()
            self._apply_context_settings()

            audio_cfg = self.config.data.get("audio", {})
            self.recorder.update_settings(
                sample_rate=int(audio_cfg.get("sample_rate", 16000)),
                channels=int(audio_cfg.get("channels", 1)),
                device=audio_cfg.get("device"),
                max_duration_seconds=float(self.config.data.get("max_duration_seconds", 120)),
            )

            sound_cfg = self.config.data.get("sound_feedback", {})
            self.sound.update(
                enabled=bool(sound_cfg.get("enabled", True)),
                start_freq=int(sound_cfg.get("start_freq", 880)),
                stop_freq=int(sound_cfg.get("stop_freq", 660)),
                error_freq=int(sound_cfg.get("error_freq", 400)),
                duration_ms=int(sound_cfg.get("duration_ms", 45)),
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
                hotkey=str(self.config.data.get("hotkey", "alt_r")),
                suppress_hotkey=bool(self.config.data.get("suppress_hotkey", True)),
            )
            self.tray.refresh_menu()
            self.tray.notify(
                f"设置已生效：{PROVIDER_LABELS.get(self.config.provider, self.config.provider)} · "
                f"{MODE_LABELS.get(self.config.mode, self.config.mode)} | 快捷键 {self.config.data.get('hotkey')}"
            )
        except Exception as exc:
            logger.exception("重新加载配置失败")
            self.tray.notify(f"重新加载配置失败：{exc}")

    # ---- 核心交互流程：按住录音 + 后台抓上下文 -> 批处理转写 -> 自动上屏 ----

    def _handle_hotkey_press(self) -> None:
        with self._state_lock:
            if self._shutting_down or self._busy_transcribing or self.recorder.is_recording:
                return

        try:
            started = self.recorder.start()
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
            ctx_future = self.context_reader.capture_async()
            with self._state_lock:
                self._pending_ctx_future = ctx_future

            def _on_ctx_ready(fut: concurrent.futures.Future[ContextSnapshot]) -> None:
                try:
                    snap = fut.result()
                    if self.recorder.is_recording and not snap.blocked_by_privacy:
                        if snap.dialog_text or snap.draft_text or snap.recent_history:
                            self.capsule.update_sub_text("上下文")
                except Exception:
                    pass

            ctx_future.add_done_callback(_on_ctx_ready)

    def _handle_hotkey_release(self) -> None:
        if not self.recorder.is_recording:
            return

        min_dur = float(self.config.data.get("min_duration_seconds", 0.4))
        output_path = self.config.last_recording_path
        result = self.recorder.stop(output_path=output_path, min_duration_seconds=min_dur)

        with self._state_lock:
            ctx_future = self._pending_ctx_future
            self._pending_ctx_future = None

        if not result.saved or result.audio_path is None:
            self.capsule.hide()
            self.tray.set_state("idle")
            if result.reason == "error" and result.error:
                self.sound.play_error()
                self.tray.notify(f"保存录音失败：{result.error}")
            return

        # 取出刚才后台采集好的上下文（通常早已完成，最多宽限 0.15s）
        snapshot: ContextSnapshot | None = None
        context_text = ""
        if ctx_future is not None:
            try:
                snapshot = ctx_future.result(timeout=0.15)
                max_chars = int(self.config.context_config.get("max_chars", 600))
                context_text = snapshot.format_for_prompt(max_chars=max_chars)
            except Exception:
                snapshot = None
                context_text = ""

        with self._state_lock:
            self._last_context_snapshot = snapshot
            self._last_context_text = context_text

        self.sound.play_stop()
        self._start_transcription_task(result.audio_path, context_text=context_text, snapshot=snapshot)

    def _retry_last_transcription(self) -> None:
        audio_path = self.config.last_recording_path
        if not self._has_cached_audio():
            self.tray.notify("暂无可重试的录音缓存。")
            return
        if self.recorder.is_recording or self._busy_transcribing:
            self.tray.notify("当前正在录音或转写中，请稍后再试。")
            return
        logger.info("手动触发重试上次转写: %s", audio_path)
        with self._state_lock:
            ctx_text = self._last_context_text
            snap = self._last_context_snapshot
        self._start_transcription_task(audio_path, context_text=ctx_text, snapshot=snap)

    def _start_transcription_task(
        self,
        audio_path: Path,
        context_text: str = "",
        snapshot: ContextSnapshot | None = None,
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
            args=(audio_path, context_text, snapshot),
            name="TranscribeWorker",
            daemon=True,
        )
        worker.start()

    def _transcription_worker(
        self,
        audio_path: Path,
        context_text: str,
        snapshot: ContextSnapshot | None,
    ) -> None:
        try:
            with self._state_lock:
                transcriber = self._transcriber or create_transcriber(self.config)

            ctx_cfg = self.config.context_config
            req = TranscriptionRequest(
                audio_path=audio_path,
                mode=self.config.mode,
                system_prompt=str(self.config.data.get("system_prompt", "")),
                verbatim_prompt=str(self.config.data.get("verbatim_prompt", "")),
                custom_vocabulary=self.config.custom_vocabulary,
                context_text=context_text if ctx_cfg.get("enabled", True) else "",
                always_polish_with_context=bool(ctx_cfg.get("always_polish_with_context", True)),
            )
            text = transcriber.transcribe(req)

            if not text:
                logger.info("转写结果为空（可能是纯静音片段）")
                self.capsule.hide()
                return

            logger.info("转写成功 (%d 字符, ctx=%d字): %s", len(text), len(context_text), text[:80])
            restore_delay = float(self.config.data.get("clipboard_restore_delay", 0.3))
            exclude_hist = bool(self.config.data.get("exclude_from_clipboard_history", True))
            paste_text_safely(
                text=text,
                restore_delay=restore_delay,
                exclude_from_history=exclude_hist,
            )
            # 写入短期滚动记忆，供下一句上下文纠偏使用
            self.context_reader.record_transcription(snapshot, text)
            self.capsule.show_success("已上屏", auto_hide_ms=650)

        except TranscriptionError as exc:
            logger.error("语音转写失败: %s", exc)
            self.sound.play_error()
            self.capsule.show_error("转写失败")
            self.tray.notify(f"转写失败（音频已保留，可在托盘菜单重试）：\n{exc}")
        except Exception as exc:
            logger.exception("转写或自动粘贴阶段发生未预期异常")
            self.sound.play_error()
            self.capsule.show_error("转写异常")
            self.tray.notify(f"处理异常（音频已保留，可在托盘菜单重试）：\n{exc}")
        finally:
            with self._state_lock:
                self._busy_transcribing = False
            self.tray.set_state("idle")

    # ---- 启动与优雅退出 ----

    def run(self) -> None:
        self.tray.start_background()
        self.hotkey_listener.start()

        def _startup_hint() -> None:
            prov_label = PROVIDER_LABELS.get(self.config.provider, self.config.provider)
            hotkey = self.config.data.get("hotkey", "alt_r")
            if not self.config.get_api_key():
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


def main() -> int:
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
