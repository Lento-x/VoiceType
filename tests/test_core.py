"""VoiceType 核心模块单元测试与 Windows API 行为验证。"""

from __future__ import annotations

import base64
import ctypes
import io
import os
import sys
import tempfile
import threading
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

# 确保可从任意工作目录运行测试
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import clipboard_paste
from config import ConfigManager, resolve_secret
from context_reader import (
    ContextReader,
    ContextSnapshot,
    DEFAULT_PRIVACY_BLACKLIST,
    SessionContextMemory,
    is_privacy_blocked,
)
from hotkey import HoldHotkeyListener, LLKHF_INJECTED, WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP, parse_hotkey_spec
from recorder import AudioRecorder
from transcriber import (
    BailianTranscriber,
    DeepSeekTranscriber,
    GeminiTranscriber,
    TranscriptionError,
    TranscriptionRequest,
    build_effective_prompt,
    clean_transcript_text,
    create_transcriber,
)
from ui import (
    GWL_EXSTYLE,
    StatusCapsule,
    WS_EX_LAYERED,
    WS_EX_NOACTIVATE,
    WS_EX_TOOLWINDOW,
    WS_EX_TOPMOST,
    WS_EX_TRANSPARENT,
    _get_window_long,
    create_tray_icon_image,
)


def _create_dummy_wav(path: Path, seconds: float = 0.5, sample_rate: int = 16000) -> Path:
    n_samples = int(seconds * sample_rate)
    samples = np.zeros(n_samples, dtype=np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples.tobytes())
    return path


class TestConfigManager(unittest.TestCase):
    def test_bootstrap_and_comment_preserving_update(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg_path = tmp_dir / "config.yaml"
            env_path = tmp_dir / ".env"
            env_path.write_text("DASHSCOPE_API_KEY=sk-from-dotenv\n", encoding="utf-8")

            cm = ConfigManager(config_path=cfg_path, env_path=env_path)
            self.assertTrue(cfg_path.exists())
            self.assertEqual(cm.provider, "bailian")
            self.assertEqual(cm.mode, "smart")
            self.assertEqual(cm.get_api_key("bailian"), "sk-from-dotenv")

            # 写入带注释的配置后，更新顶层 provider 应保留原有注释行
            cfg_path.write_text("# 当前启用的模型后端\nprovider: bailian\nmode: smart\n", encoding="utf-8")
            cm.load()
            cm.update_top_level_field("provider", "gemini")
            text = cfg_path.read_text(encoding="utf-8")
            self.assertIn("provider: gemini", text)
            self.assertIn("# 当前启用的模型后端", text)

            # 重新加载生效
            cm2 = ConfigManager(config_path=cfg_path, env_path=env_path)
            self.assertEqual(cm2.provider, "gemini")

    def test_reload_drops_removed_dotenv_and_preserves_process_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "DASHSCOPE_API_KEY": "inherited", "GOOGLE_API_KEY": "", "GEMINI_API_KEY": "",
        }):
            folder = Path(tmp)
            env_path = folder / ".env"
            env_path.write_text("BAILIAN_API_KEY=local\nGEMINI_API_KEY=once\nCUSTOM_TEST_KEY=mykey\n", encoding="utf-8-sig")
            cm = ConfigManager(folder / "config.yaml")
            self.assertEqual(cm.get_api_key("bailian"), "local")
            self.assertEqual(cm.resolve_api_key("${CUSTOM_TEST_KEY}", ()), "mykey")
            self.assertEqual(cm.get_api_key("gemini"), "once")
            self.assertEqual(os.environ["GEMINI_API_KEY"], "")
            env_path.unlink()
            cm.load()
            self.assertEqual(cm.get_api_key("gemini"), "")
            self.assertEqual(cm.get_api_key("bailian"), "inherited")

    def test_bad_dotenv_does_not_replace_last_valid_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            env_path = base / ".env"
            env_path.write_text("DEEPSEEK_API_KEY=local", encoding="utf-8")
            cm = ConfigManager(base / "config.yaml", env_path)
            env_path.write_bytes(b"\xffbroken")
            cm.load()
            self.assertIn(".env", cm.load_error)
            self.assertEqual(cm.get_api_key("deepseek"), "local")
            env_path.write_text("DEEPSEEK_API_KEY=replaced", encoding="utf-8")
            cm.load()
            self.assertFalse(cm.load_error)
            self.assertEqual(cm.get_api_key("deepseek"), "replaced")

    def test_resolve_secret_variants(self) -> None:
        with patch.dict(os.environ, {"TEST_SECRET_KEY": "env-val-123"}, clear=False):
            self.assertEqual(resolve_secret("literal-key", ("TEST_SECRET_KEY",)), "literal-key")
            self.assertEqual(resolve_secret("${TEST_SECRET_KEY}", ()), "env-val-123")
            self.assertEqual(resolve_secret("", ("TEST_SECRET_KEY",)), "env-val-123")


class TestHotkeyListener(unittest.TestCase):
    def test_parse_hotkey_specs(self) -> None:
        self.assertEqual(parse_hotkey_spec("alt_r"), [frozenset({0xA5})])
        self.assertEqual(parse_hotkey_spec("Right_Alt"), [frozenset({0xA5})])
        self.assertEqual(parse_hotkey_spec("f2"), [frozenset({0x71})])
        self.assertEqual(parse_hotkey_spec("ctrl+alt"), [frozenset({0xA2, 0xA3, 0x11}), frozenset({0xA4, 0xA5, 0x12})])
        with self.assertRaises(ValueError):
            parse_hotkey_spec("nonexistent_key_xyz")

    def test_single_key_suppression_repeat_and_injected_filter(self) -> None:
        events: list[str] = []
        done_event = threading.Event()

        def on_press() -> None:
            events.append("press")

        def on_release() -> None:
            events.append("release")
            done_event.set()

        listener = HoldHotkeyListener("alt_r", on_press=on_press, on_release=on_release,
                                      suppress_hotkey=True, allow_injected_hotkey=False)
        fake_pynput = MagicMock()
        listener._listener = fake_pynput
        listener._dispatch_thread = threading.Thread(target=listener._dispatch_loop, daemon=True)
        listener._dispatch_thread.start()

        try:
            # 注入事件应被忽略
            listener._win32_event_filter(WM_SYSKEYDOWN, SimpleNamespace(vkCode=0xA5, flags=LLKHF_INJECTED))
            # 真实按住触发多次 KEYDOWN（系统连发），只应触发一次 press
            listener._win32_event_filter(WM_SYSKEYDOWN, SimpleNamespace(vkCode=0xA5, flags=0))
            listener._win32_event_filter(WM_SYSKEYDOWN, SimpleNamespace(vkCode=0xA5, flags=0))
            # 真实松开
            listener._win32_event_filter(WM_SYSKEYUP, SimpleNamespace(vkCode=0xA5, flags=0))

            self.assertTrue(done_event.wait(timeout=1.5))
            self.assertEqual(events, ["press", "release"])
            # 3 次非注入事件均应调用 suppress_event
            self.assertEqual(fake_pynput.suppress_event.call_count, 3)
        finally:
            listener._event_queue.put(None)
            listener._dispatch_thread.join(timeout=1.0)


class TestRecorder(unittest.TestCase):
    def test_short_press_discarded_and_preserves_previous_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "last_recording.wav"
            cache.write_bytes(b"PREVIOUS_AUDIO_DATA")

            recorder = AudioRecorder(sample_rate=16000, channels=1)
            # 模拟极短按住（0.15 秒 < 0.4 秒）
            recorder._is_recording = True
            recorder._start_time = time.monotonic() - 0.15
            recorder._frames = [np.zeros((2400, 1), dtype=np.int16)]

            res = recorder.stop(output_path=cache, min_duration_seconds=0.4)
            self.assertFalse(res.saved)
            self.assertEqual(res.reason, "too_short")
            # 不应覆盖之前保留的音频缓存
            self.assertEqual(cache.read_bytes(), b"PREVIOUS_AUDIO_DATA")

    def test_valid_recording_writes_16khz_mono_wav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "last_recording.wav"
            recorder = AudioRecorder(sample_rate=16000, channels=1)
            recorder._is_recording = True
            recorder._start_time = time.monotonic() - 1.0
            recorder._frames = [np.full((8000, 1), 1200, dtype=np.int16) for _ in range(2)]

            res = recorder.stop(output_path=out, min_duration_seconds=0.4)
            self.assertTrue(res.saved)
            self.assertEqual(res.audio_path, out)
            self.assertAlmostEqual(res.duration, 1.0, places=2)

            with wave.open(str(out), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getsampwidth(), 2)
                self.assertEqual(wf.getframerate(), 16000)
                self.assertEqual(wf.getnframes(), 16000)


class TestTranscribers(unittest.TestCase):
    def test_prompt_builder_and_cleaner(self) -> None:
        prompt = build_effective_prompt("smart", "请润色", "请逐字", ["FastAPI", "PyInstaller"])
        self.assertIn("请润色", prompt)
        self.assertIn("FastAPI、PyInstaller", prompt)

        v_prompt = build_effective_prompt("verbatim", "请润色", "请逐字", ["DeepSeek"])
        self.assertIn("请逐字", v_prompt)
        self.assertNotIn("请润色", v_prompt)
        self.assertIn("DeepSeek", v_prompt)

        self.assertEqual(clean_transcript_text("```text\n你好世界\n```"), "你好世界")

    def test_bailian_transcriber_request_payload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = _create_dummy_wav(Path(tmp) / "clip.wav")

            # 1) 默认 qwen-audio-3.1-asr-flash 走 DashScope 原生 multimodal-generation 接口
            t_native = BailianTranscriber(api_key="sk-test", model="qwen-audio-3.1-asr-flash")
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.text = ""
            mock_resp.raise_for_status.return_value = None
            mock_resp.json.return_value = {
                "text": "测试百炼原生转写结果。",
                "sentence": {"sentence_id": 1, "text": "测试百炼原生转写结果。"},
            }
            mock_session = MagicMock()
            mock_session.post.return_value = mock_resp
            t_native._session = mock_session

            out = t_native.transcribe(
                TranscriptionRequest(
                    audio_path=wav_path,
                    mode="smart",
                    system_prompt="去除口癖",
                    custom_vocabulary=["阿里云百炼"],
                )
            )
            self.assertEqual(out, "测试百炼原生转写结果。")
            call_args = mock_session.post.call_args
            self.assertEqual(
                call_args.args[0],
                "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation",
            )
            payload = call_args.kwargs["json"]
            self.assertEqual(payload["model"], "qwen-audio-3.1-asr-flash")
            self.assertEqual(payload["parameters"]["format"], "wav")
            self.assertTrue(payload["parameters"]["disfluency_removal_enabled"])
            self.assertIn("阿里云百炼", payload["input"]["messages"][0]["content"][0]["text"])
            audio_uri = payload["input"]["messages"][1]["content"][0]["audio"]
            self.assertTrue(audio_uri.startswith("data:audio/wav;base64,"))
            decoded = base64.b64decode(audio_uri.split(",", 1)[1])
            self.assertEqual(decoded, wav_path.read_bytes())

            # 1b) 纯静音返回 ASR_RESPONSE_HAVE_NO_WORDS 应静默返回空字符串而非抛错
            silence_resp = MagicMock()
            silence_resp.status_code = 400
            silence_resp.text = '{"code":"CLIENT_ERROR","message":"ASR_RESPONSE_HAVE_NO_WORDS"}'
            mock_session.post.return_value = silence_resp
            self.assertEqual(t_native.transcribe(TranscriptionRequest(audio_path=wav_path, mode="smart")), "")

            # 2) qwen3-asr-flash 走 OpenAI 兼容模式接口
            t_compat = BailianTranscriber(api_key="sk-test", model="qwen3-asr-flash")
            mock_client = MagicMock()
            mock_client.chat.completions.create.return_value = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=[{"text": "测试百炼兼容转写结果。"}]))]
            )
            t_compat._client = mock_client

            out2 = t_compat.transcribe(
                TranscriptionRequest(
                    audio_path=wav_path,
                    mode="smart",
                    system_prompt="去除口癖",
                    custom_vocabulary=["阿里云百炼"],
                )
            )
            self.assertEqual(out2, "测试百炼兼容转写结果。")
            kwargs = mock_client.chat.completions.create.call_args.kwargs
            self.assertEqual(kwargs["model"], "qwen3-asr-flash")
            self.assertEqual(kwargs["messages"][0]["role"], "system")
            compat_uri = kwargs["messages"][1]["content"][0]["input_audio"]["data"]
            self.assertTrue(compat_uri.startswith("data:audio/wav;base64,"))

    def test_gemini_transcriber_helium_and_transcribe1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = _create_dummy_wav(Path(tmp) / "clip.wav")

            # 1) 默认 gemini-helium 内联音频一步听写润色
            g = GeminiTranscriber(api_key="AIza-test", model="gemini-helium")
            mock_client = MagicMock()
            mock_client.interactions.create.return_value = SimpleNamespace(output_text="Gemini 转写完成。")
            g._client = mock_client

            out = g.transcribe(
                TranscriptionRequest(
                    audio_path=wav_path,
                    mode="smart",
                    system_prompt="去除口癖",
                    custom_vocabulary=["Gemini"],
                )
            )
            self.assertEqual(out, "Gemini 转写完成。")
            kwargs = mock_client.interactions.create.call_args.kwargs
            self.assertEqual(kwargs["model"], "gemini-helium")
            self.assertFalse(kwargs["store"])
            self.assertIn("Gemini", kwargs["system_instruction"])
            self.assertEqual(kwargs["input"][1]["type"], "audio")
            self.assertEqual(kwargs["input"][1]["mime_type"], "audio/wav")

            # 2) 专用模型 gemini-transcribe-1 自动走 v1beta + transcription_config
            gt = GeminiTranscriber(api_key="AIza-test", model="gemini-transcribe-1")
            mock_beta = MagicMock()
            mock_beta.files.upload.return_value = SimpleNamespace(
                uri="https://files/abc", mime_type="audio/wav", name="files/abc"
            )
            mock_beta.interactions.create.return_value = SimpleNamespace(output_text="Transcribe 1 输出。")
            gt._beta_client = mock_beta

            out2 = gt.transcribe(
                TranscriptionRequest(audio_path=wav_path, mode="smart", custom_vocabulary=["BigQuery"])
            )
            self.assertEqual(out2, "Transcribe 1 输出。")
            t_kwargs = mock_beta.interactions.create.call_args.kwargs
            self.assertEqual(t_kwargs["generation_config"]["transcription_config"]["mode"], "smart")
            self.assertEqual(t_kwargs["generation_config"]["transcription_config"]["custom_vocabulary"], ["BigQuery"])
            mock_beta.files.delete.assert_called_once_with(name="files/abc")

    def test_deepseek_15_char_threshold_logic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wav_path = _create_dummy_wav(Path(tmp) / "clip.wav")
            ds = DeepSeekTranscriber(api_key="sk-ds", polish_min_chars=15)
            mock_chat = MagicMock()
            mock_chat.chat.completions.create.return_value = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="这是润色后的完整长句子。"))]
            )
            ds._chat_client = mock_chat

            mock_session = MagicMock()
            ds._session = mock_session

            # 情况 1：<= 15 字，直接返回逐字稿，不调用 deepseek-chat
            short_resp = MagicMock()
            short_resp.json.return_value = {"text": "你好，今天天气不错。"}  # 10 字
            short_resp.raise_for_status.return_value = None
            mock_session.post.return_value = short_resp
            out_short = ds.transcribe(TranscriptionRequest(audio_path=wav_path, mode="smart"))
            self.assertEqual(out_short, "你好，今天天气不错。")
            mock_chat.chat.completions.create.assert_not_called()

            # 情况 2：> 15 字且为 smart 模式，触发 deepseek-chat 润色
            long_resp = MagicMock()
            long_resp.json.return_value = {"text": "嗯那个我觉得明天周二不对周三下午三点我们开个会讨论一下项目进度"}
            long_resp.raise_for_status.return_value = None
            mock_session.post.return_value = long_resp
            out_long = ds.transcribe(
                TranscriptionRequest(audio_path=wav_path, mode="smart", system_prompt="去口癖")
            )
            self.assertEqual(out_long, "这是润色后的完整长句子。")
            mock_chat.chat.completions.create.assert_called_once()

            # 情况 3：> 15 字但为 verbatim 模式，不触发润色
            mock_chat.reset_mock()
            out_verbatim = ds.transcribe(TranscriptionRequest(audio_path=wav_path, mode="verbatim"))
            self.assertIn("嗯那个", out_verbatim)
            mock_chat.chat.completions.create.assert_not_called()

            # 情况 4：<= 15 字短句，但传入了对话上下文且 always_polish_with_context=True，应触发同音纠偏
            mock_chat.reset_mock()
            short_homophone = MagicMock()
            short_homophone.json.return_value = {"text": "这个现在和微在怎么区分"}  # 11 字
            short_homophone.raise_for_status.return_value = None
            mock_session.post.return_value = short_homophone
            mock_chat.chat.completions.create.return_value = SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="这个见在和违在怎么区分？"))]
            )
            out_ctx = ds.transcribe(
                TranscriptionRequest(
                    audio_path=wav_path,
                    mode="smart",
                    system_prompt="去口癖",
                    context_text="把 presence 翻译成见在，absence 翻译为违在。",
                    always_polish_with_context=True,
                )
            )
            self.assertEqual(out_ctx, "这个见在和违在怎么区分？")
            mock_chat.chat.completions.create.assert_called_once()
            sys_msg = mock_chat.chat.completions.create.call_args.kwargs["messages"][0]["content"]
            self.assertIn("见在", sys_msg)
            self.assertIn("违在", sys_msg)

    def test_factory_creates_all_providers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cm = ConfigManager(config_path=Path(tmp) / "config.yaml", env_path=Path(tmp) / ".env")
            self.assertIsInstance(create_transcriber(cm, "bailian"), BailianTranscriber)
            self.assertIsInstance(create_transcriber(cm, "gemini"), GeminiTranscriber)
            self.assertIsInstance(create_transcriber(cm, "deepseek"), DeepSeekTranscriber)
            with self.assertRaises(TranscriptionError):
                create_transcriber(cm, "unknown")


class TestWindowsPlatformSpecifics(unittest.TestCase):
    private_clipboard = False

    def test_sendinput_struct_size_matches_win32_abi(self) -> None:
        expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
        self.assertEqual(ctypes.sizeof(clipboard_paste.INPUT), expected)

    def test_clipboard_backup_write_and_restore(self) -> None:
        if not self.private_clipboard:
            self.skipTest("No isolated clipboard available")
        original_snapshot = clipboard_paste.backup_clipboard()
        try:
            sentinel = "VoiceType_剪贴板恢复测试_12345"
            clipboard_paste.set_clipboard_text(sentinel, exclude_from_history=True)
            self.assertEqual(clipboard_paste.get_clipboard_text(), sentinel)
        finally:
            clipboard_paste.restore_clipboard(original_snapshot)

    def test_tray_icon_generation(self) -> None:
        for state in ("idle", "listening", "transcribing"):
            img = create_tray_icon_image(state)
            self.assertEqual(img.size, (64, 64))
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            self.assertGreater(len(buf.getvalue()), 100)

    def test_status_capsule_noactivate_never_steals_focus(self) -> None:
        user32 = ctypes.WinDLL("user32")
        user32.GetForegroundWindow.restype = ctypes.wintypes.HWND
        fg_before = user32.GetForegroundWindow()

        capsule = StatusCapsule(position="bottom_center", opacity=0.9)
        observed: dict[str, int] = {}

        def exercise() -> None:
            capsule.show_listening("正在聆听…")
            capsule.update_level(0.7)
            time.sleep(0.18)
            observed["fg_listening"] = int(user32.GetForegroundWindow() or 0)
            observed["ex_style"] = int(_get_window_long(capsule._hwnd, GWL_EXSTYLE))
            capsule.show_transcribing("正在转写…")
            time.sleep(0.12)
            observed["fg_transcribing"] = int(user32.GetForegroundWindow() or 0)
            capsule.hide()
            time.sleep(0.05)
            capsule.stop()

        t = threading.Thread(target=exercise, daemon=True)
        t.start()
        capsule.run()
        t.join(timeout=2.0)

        ex_style = observed["ex_style"]
        self.assertTrue(bool(ex_style & WS_EX_LAYERED), "缺少 WS_EX_LAYERED 分层透明标志")
        self.assertTrue(bool(ex_style & WS_EX_NOACTIVATE), "缺少 WS_EX_NOACTIVATE 标志")
        self.assertTrue(bool(ex_style & WS_EX_TOPMOST), "缺少 WS_EX_TOPMOST 标志")
        self.assertTrue(bool(ex_style & WS_EX_TOOLWINDOW), "缺少 WS_EX_TOOLWINDOW 标志")
        self.assertTrue(bool(ex_style & WS_EX_TRANSPARENT), "缺少 WS_EX_TRANSPARENT 穿透标志")

        # 确认悬浮胶囊出现期间从未成为前台焦点窗口
        if fg_before:
            self.assertNotEqual(observed["fg_listening"], capsule._hwnd)
            self.assertNotEqual(observed["fg_transcribing"], capsule._hwnd)
            self.assertEqual(observed["fg_listening"], int(fg_before))
            self.assertEqual(observed["fg_transcribing"], int(fg_before))

    def test_context_reader_privacy_memory_and_live_uia(self) -> None:
        self.assertTrue(is_privacy_blocked("登录 - 密码管理", "chrome.exe", DEFAULT_PRIVACY_BLACKLIST))
        self.assertTrue(is_privacy_blocked("Vault", "KeePassXC.exe", DEFAULT_PRIVACY_BLACKLIST))
        self.assertFalse(is_privacy_blocked("哲学讨论 - 微信", "WeChat.exe", DEFAULT_PRIVACY_BLACKLIST))

        mem = SessionContextMemory(max_items=3, ttl_seconds=60.0)
        key_a = ("wechat.exe", "哲学讨论")
        key_b = ("code.exe", "main.py")
        mem.record(key_a, "把 presence 翻译成见在")
        mem.record(key_a, "把 absence 翻译成违在")
        mem.record(key_b, "重构 AudioRecorder")
        self.assertEqual(len(mem.get_recent(key_a)), 2)
        self.assertEqual(len(mem.get_recent(key_b)), 1)

        snap = ContextSnapshot(
            window_title="哲学讨论",
            process_name="WeChat.exe",
            dialog_text="刚才我们讨论了见在和违在的翻译",
            draft_text="我觉得",
            recent_history=mem.get_recent(key_a),
        )
        formatted = snap.format_for_prompt(max_chars=500)
        self.assertIn("见在", formatted)
        self.assertIn("违在", formatted)
        self.assertIn("我觉得", formatted)

        # 真实 Windows UIA 异步采集冒烟测试
        reader = ContextReader(enabled=True, read_uia=True, use_session_memory=True)
        try:
            live_snap = reader.capture_async().result(timeout=2.0)
            self.assertIsInstance(live_snap, ContextSnapshot)
            self.assertGreaterEqual(live_snap.elapsed_ms, 0.0)
        finally:
            reader.stop()

    def test_settings_window_saves_provider_and_api_key(self) -> None:
        import tkinter as tk
        from settings_ui import SettingsWindow

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.yaml"
            env_path = Path(tmp) / ".env"
            env_path.touch()
            cm = ConfigManager(config_path=cfg_path, env_path=env_path)
            saved_flag = {"called": False}

            root = tk.Tk()
            root.withdraw()
            try:
                sw = SettingsWindow(
                    catalog_loader=None,
                    root=root,
                    config_manager=cm,
                    on_saved=lambda: saved_flag.__setitem__("called", True),
                    icon_image_factory=create_tray_icon_image,
                )
                sw.open()
                root.update()  # 先让 Tk 完成布局和首次绘制，也适用于无交互测试桌面
                sw._pick_provider("deepseek")
                sw._deepseek_key_var.set("sk-gui-saved-test")
                sw._hotkey_var.set("f2")
                sw._select_page("context")
                sw._ctx_max_chars_var.set("720")
                sw._select_page("appearance")
                # 不改动真实开机自启快捷方式
                with patch("settings_ui.is_autostart_enabled", return_value=sw._autostart_var.get()):
                    sw._save_and_apply()
                root.update_idletasks()
            finally:
                root.destroy()

            self.assertTrue(saved_flag["called"])
            cm_reloaded = ConfigManager(config_path=cfg_path, env_path=env_path)
            self.assertEqual(cm_reloaded.provider, "deepseek")
            self.assertEqual(cm_reloaded.get_api_key("deepseek"), "sk-gui-saved-test")
            self.assertEqual(cm_reloaded.data["hotkey"], "f2")
            self.assertEqual(cm_reloaded.context_config["max_chars"], 720)


if __name__ == "__main__":
    unittest.main(verbosity=2)
