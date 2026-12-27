"""Windows regression tests using synthetic audio, clipboard, keyboard and network."""
from __future__ import annotations

import ctypes
import os
import queue
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import requests

import clipboard_paste as cb
from config import ConfigManager
from context_reader import ContextReader, ContextSnapshot
from hotkey import HoldHotkeyListener, WM_KEYDOWN, WM_KEYUP, parse_hotkey_spec
from main import VoiceTypeApp
from recorder import AudioRecorder
from transcriber import BailianTranscriber, DeepSeekTranscriber, GeminiTranscriber, TranscriptionError, TranscriptionRequest


class ClipboardTest(unittest.TestCase):
    """No OS clipboard is opened and no key is ever sent to a real application."""

    def setUp(self):
        self.api = self.enterContext(patch.object(cb, "user32"))
        kernel = self.enterContext(patch.object(cb, "kernel32"))
        self.sleep = self.enterContext(patch.object(cb.time, "sleep"))
        self.api.GetForegroundWindow.return_value = 17
        self.api.GetWindowThreadProcessId.return_value = 2
        self.api.GetAsyncKeyState.return_value = 0
        self.api.MapVirtualKeyW.return_value = 0
        self.api.SendInput.return_value = 4
        self.api.CreateWindowExW.return_value = 9876
        self.api.OpenClipboard.return_value = True
        self.memory = {}
        self.items = {}
        self.sequence = 0

        def allocate(_, size):
            buf = ctypes.create_string_buffer(size)
            addr = ctypes.addressof(buf)
            self.memory[addr] = buf
            return addr
        kernel.GlobalAlloc.side_effect = allocate
        kernel.GlobalSize.side_effect = lambda addr: ctypes.sizeof(self.memory[addr])
        kernel.GlobalLock.side_effect = lambda addr: addr

        def empty():
            self.sequence += 1
            self.items.clear()
            return True

        def write(fmt, handle):
            self.sequence += 1
            self.items[fmt] = handle
            return handle

        def formats(fmt):
            keys = list(self.items)
            idx = 0 if fmt == 0 else keys.index(fmt) + 1
            return keys[idx] if idx < len(keys) else 0

        self.api.SetClipboardData.side_effect = write
        self.api.EmptyClipboard.side_effect = empty
        self.api.GetClipboardSequenceNumber.side_effect = lambda: self.sequence
        self.api.EnumClipboardFormats.side_effect = formats
        self.api.GetClipboardData.side_effect = self.items.get
        cb.set_clipboard_text("原剪贴板", False)
        self.api.OpenClipboard.assert_called_once_with(9876)
        self.api.DestroyWindow.assert_called_once_with(9876)
        # 模拟仅在写入端关闭时观察剪贴板的 Windows 历史服务。
        self.history = []
        self.policies = []
        last_write = self.sequence

        def monitor():
            nonlocal last_write
            if last_write == self.sequence:
                return True
            last_write = self.sequence
            if cb.CF_UNICODETEXT not in self.items:
                return True
            if cb._CF_EXCLUDE_MONITOR in self.items:
                return True
            def flag(fmt):
                return int.from_bytes(self.memory[self.items[fmt]].raw[:4], "little") if fmt in self.items else None
            include, upload = flag(cb._CF_HISTORY), flag(cb._CF_CLOUD)
            if include != 0:
                self.history.append(ctypes.wstring_at(self.items[cb.CF_UNICODETEXT]))
                self.policies.append((include, upload))
            return True
        self.api.CloseClipboard.side_effect = monitor

    def test_history_even_after_switch_and_on_empty_retry_target(self):
        cb._set_format_bytes(cb.CF_DIB, b"pixels")
        for target in (29, 0):
            with self.subTest(target=target):
                text = f"切走了 {target}，仍可取回 🎙️"
                self.assertFalse(cb.paste_text_safely(text, 0, False, target_hwnd=target))
                self.assertEqual(self.history[-1], text)
                self.assertEqual(self.policies[-1], (1, 0))
                self.assertEqual(cb.get_clipboard_text(), "原剪贴板")
                self.assertEqual(cb.backup_clipboard()[cb.CF_DIB], b"pixels")
                self.assertGreater(self.sleep.call_args.args[0], .2)
        self.assertEqual(len(self.history), 2)
        self.api.SendInput.assert_not_called()

    def test_history_once_on_success_and_even_if_paste_key_is_rejected(self):
        self.assertTrue(cb.paste_text_safely("正常转写", 0, False, target_hwnd=17))
        self.api.SendInput.assert_called_once()
        self.assertEqual(self.history, ["正常转写"])
        self.assertGreater(self.sleep.call_args.args[0], .2)
        self.api.SendInput.return_value = 0
        self.assertFalse(cb.paste_text_safely("按键失败", 0, False, target_hwnd=17))
        self.assertEqual(self.history, ["正常转写", "按键失败"])
        self.assertEqual(self.policies, [(1, 0), (1, 0)])
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_history_keeps_user_copy_and_never_sends_to_changed_focus(self):
        with patch.object(cb, "focused_control", side_effect=[7, 7, 7, 8]):
            self.assertFalse(cb.paste_text_safely("换到别的输入框", 0, False, target_hwnd=17, target_focus=7))
        self.sleep.side_effect = lambda _: cb.set_clipboard_text("用户新复制的内容", False)
        self.assertFalse(cb.paste_text_safely("只进历史", 0, False, target_hwnd=0))
        self.api.SendInput.assert_not_called()
        self.assertEqual(cb.get_clipboard_text(), "用户新复制的内容")
        self.assertEqual(self.history, ["换到别的输入框", "只进历史", "用户新复制的内容"])

    def test_history_when_keys_held_or_focus_changes_in_backup(self):
        with patch.object(cb, "_modifiers_released", return_value=False):
            self.assertFalse(cb.paste_text_safely("组合键占用", exclude_from_history=False, target_hwnd=17))
        self.api.GetForegroundWindow.side_effect = [17, 17, 18]
        self.assertFalse(cb.paste_text_safely("刚切窗口", exclude_from_history=False, target_hwnd=17))
        self.assertEqual(self.history, ["组合键占用", "刚切窗口"])
        self.api.SendInput.assert_not_called()

    def test_history_opt_out_and_cancellation(self):
        self.assertTrue(cb.paste_text_safely("排除历史", target_hwnd=17))
        self.api.SendInput.assert_called_once()
        self.api.OpenClipboard.reset_mock()
        self.assertFalse(cb.paste_text_safely("排除并已切换", target_hwnd=0))
        self.assertFalse(cb.paste_text_safely("", exclude_from_history=False, target_hwnd=17))
        self.assertFalse(cb.paste_text_safely("退出时取消", exclude_from_history=False, cancelled=lambda: True))
        self.api.OpenClipboard.assert_not_called()
        self.assertNotIn("排除历史", self.history)
        self.assertNotIn("排除并已切换", self.history)

    def test_history_retries_brief_contention_without_overwriting_unsupported_clipboard(self):
        self.api.OpenClipboard.side_effect = [False] * 15 + [True, True, True]
        self.assertFalse(cb.paste_text_safely("稍后可用", exclude_from_history=False, target_hwnd=0))
        self.assertEqual(self.history, ["稍后可用"])
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")
        self.api.OpenClipboard.side_effect = None
        self.items.clear()
        self.items[4444] = 999
        with self.assertRaises(OSError):
            cb.paste_text_safely("不能安全备份", exclude_from_history=False, target_hwnd=0)
        self.assertEqual(self.items, {4444: 999})
        self.api.SendInput.assert_not_called()

    def test_history_flag_failure_rolls_back_and_does_not_publish_private_text(self):
        write = self.api.SetClipboardData.side_effect
        for exclude in (False, True):
            failed = False

            def fail_once(fmt, handle):
                nonlocal failed
                if not failed and fmt == cb._CF_HISTORY:
                    failed = True
                    return 0
                return write(fmt, handle)

            self.api.SetClipboardData.side_effect = fail_once
            with self.assertRaises(OSError):
                cb.paste_text_safely("不可公开", exclude_from_history=exclude, target_hwnd=17)
            self.assertEqual(cb.get_clipboard_text(), "原剪贴板")
            self.assertEqual(cb.backup_clipboard()[cb._CF_CLOUD], bytes(4))
        self.assertNotIn("不可公开", self.history)
        self.api.SendInput.assert_not_called()

    def test_restore_text_and_rich_data(self):
        cb._set_format_bytes(cb.CF_DIB, b"test-pixels")
        before = cb.backup_clipboard()
        self.assertTrue(cb.paste_text_safely("插入此处", target_hwnd=17))
        self.api.SendInput.assert_called_once()
        self.assertEqual(cb.backup_clipboard(), before)
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_same_window_different_control_and_unknown_focus(self):
        handle = 31

        def read_thread(thread_id, buffer):
            info = buffer._obj
            self.assertEqual(info.cbSize, ctypes.sizeof(cb.GUITHREADINFO))
            self.assertEqual(thread_id, 0)
            info.hwndActive = 17
            info.hwndFocus = handle
            return True

        self.api.GetGUIThreadInfo.side_effect = read_thread
        self.assertEqual(cb.focused_control(17), 31)
        self.assertEqual(cb.focused_control(44), 0)
        self.assertTrue(cb.paste_text_safely("允许", target_hwnd=17, target_focus=31))
        self.api.SendInput.reset_mock()
        handle = 32
        self.assertFalse(cb.paste_text_safely("第二栏", target_hwnd=17, target_focus=31))
        handle = 0
        self.assertFalse(cb.paste_text_safely("失焦", target_hwnd=17, target_focus=31))
        self.api.SendInput.assert_not_called()
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_focus_changes_during_paste_delay(self):
        with patch.object(cb, "focused_control", side_effect=[12, 12, 12, 23]):
            self.assertFalse(cb.paste_text_safely("切换控件", target_hwnd=17, target_focus=12))
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")
        self.api.SendInput.assert_not_called()

    def test_switch_during_clipboard_delay(self):
        self.sleep.side_effect = lambda _: setattr(self.api.GetForegroundWindow, "return_value", 19)
        self.assertFalse(cb.paste_text_safely("不可误贴", target_hwnd=17))
        self.api.SendInput.assert_not_called()
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_user_copies_before_paste(self):
        self.sleep.side_effect = lambda _: cb.set_clipboard_text("用户复制")
        self.assertFalse(cb.paste_text_safely("识别结果", target_hwnd=17))
        self.api.SendInput.assert_not_called()
        self.assertEqual(cb.get_clipboard_text(), "用户复制")

    def test_user_copies_while_target_is_pasting(self):
        self.sleep.side_effect = lambda seconds: cb.set_clipboard_text("新的内容") if seconds > 0.1 else None
        self.assertTrue(cb.paste_text_safely("转写文本", target_hwnd=17))
        self.assertEqual(cb.get_clipboard_text(), "新的内容")

    def test_failed_sendinput_still_restores(self):
        self.api.SendInput.return_value = 0
        with self.assertRaises(OSError):
            cb.paste_text_safely("转写文本", target_hwnd=17)
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_partial_input_releases_only_injected_keys(self):
        for accepted, release in ((1, [cb.VK_CONTROL]), (2, [cb.VK_V, cb.VK_CONTROL]), (3, [cb.VK_CONTROL])):
            with self.subTest(accepted=accepted):
                self.api.SendInput.reset_mock()
                self.api.SendInput.side_effect = [accepted, len(release)]
                with self.assertRaises(OSError):
                    cb.paste_text_safely("键盘输入中断", target_hwnd=17)
                calls = self.api.SendInput.call_args_list
                self.assertEqual(len(calls), 2)
                count, events, size = calls[1].args
                self.assertEqual((count, size), (len(release), ctypes.sizeof(cb.INPUT)))
                self.assertEqual([e.union.ki.wVk for e in events], release)
                self.assertTrue(all(e.union.ki.dwFlags == cb.KEYEVENTF_KEYUP for e in events))
                self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_modifier_pressed_just_before_paste(self):
        # The user starts a shortcut while the temporary text is on the fake clipboard.
        self.sleep.side_effect = lambda _: setattr(self.api.GetAsyncKeyState, "return_value", 0x8000)
        self.assertFalse(cb.paste_text_safely("暂缓粘贴", target_hwnd=17))
        self.api.SendInput.assert_not_called()
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_failed_temporary_marker_rolls_back_before_sending_keys(self):
        write = self.api.SetClipboardData.side_effect
        self.api.SetClipboardData.side_effect = lambda fmt, h: 0 if fmt == cb._CF_TRANSIENT else write(fmt, h)
        with self.assertRaises(OSError):
            cb.paste_text_safely("标记不可写", target_hwnd=17)
        self.api.SendInput.assert_not_called()
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")

    def test_unknown_format_preserved(self):
        self.items = {4444: 999}
        with self.assertRaises(OSError):
            cb.paste_text_safely("转写文本", target_hwnd=17)
        self.assertEqual(self.items, {4444: 999})
        self.api.SendInput.assert_not_called()

    def test_shutdown_and_missing_window(self):
        self.assertFalse(cb.paste_text_safely("隐私", target_hwnd=0))
        self.assertFalse(cb.paste_text_safely("隐私", target_hwnd=17, cancelled=lambda: True))
        self.assertEqual(cb.get_clipboard_text(), "原剪贴板")
        self.api.SendInput.assert_not_called()


@unittest.skipUnless(os.getenv("VT_TEST_DESKTOP") == "private", "Use tests/run_isolated.py")
class NativeClipboardMemoryTest(unittest.TestCase):
    def test_native_message_window_and_movable_memory(self):
        """Use actual Win32 message windows and HGLOBAL, never the OS clipboard or keyboard."""
        slots = {}
        owners = []

        def release():
            for handle in slots.values():
                self.assertFalse(cb.kernel32.GlobalFree(handle))
            slots.clear()
            return True

        def formats(previous):
            keys = list(slots)
            index = keys.index(previous) + 1 if previous else 0
            return keys[index] if index < len(keys) else 0

        def on_open(owner):
            self.assertTrue(owner)
            owners.append(owner)
            return True

        def on_destroy(owner):
            self.assertEqual(owners.pop(), owner)
            self.assertTrue(native.DestroyWindow(owner))

        self.addCleanup(release)
        native = cb.user32
        # Explicit allowlist. No real OpenClipboard, SetClipboardData or SendInput
        # can be reached via this object, even if the code under test changes.
        local = SimpleNamespace(
            CreateWindowExW=native.CreateWindowExW, DestroyWindow=on_destroy,
            OpenClipboard=on_open, CloseClipboard=lambda: True, EmptyClipboard=release,
            SetClipboardData=slots.setdefault, GetClipboardData=slots.get,
            EnumClipboardFormats=formats, GetClipboardSequenceNumber=lambda: 1,
        )
        with patch.object(cb, "user32", local):
            sentinel = "中文与扩展字符 𠮷 🎙️\r\n第二行"
            cb.set_clipboard_text(sentinel)
            before = cb.backup_clipboard()
            self.assertIn(cb._CF_HISTORY, before)
            self.assertIn(cb._CF_EXCLUDE_MONITOR, before)
            self.assertTrue(before[cb.CF_UNICODETEXT].startswith(sentinel.encode("utf-16-le") + bytes(2)))
            token = bytes(range(16))
            with cb._ClipboardContext():
                cb._write_open_clipboard("临时内容", True, token)
                self.assertTrue(cb._owns_open_clipboard(token))
                self.assertFalse(cb._owns_open_clipboard(token[::-1]))
            self.assertEqual(cb.get_clipboard_text(), "临时内容")
            cb.restore_clipboard(before)
            self.assertEqual(cb.get_clipboard_text(), sentinel)
            self.assertNotIn(cb._CF_TRANSIENT, slots)
            cb.set_clipboard_text("本机历史 🎙", exclude_from_history=False)
            opted_in = cb.backup_clipboard()
            self.assertEqual(opted_in[cb._CF_HISTORY][:4], b"\x01\x00\x00\x00")
            self.assertEqual(opted_in[cb._CF_CLOUD][:4], bytes(4))
            self.assertNotIn(cb._CF_EXCLUDE_MONITOR, slots)
            self.assertEqual(cb.get_clipboard_text(), "本机历史 🎙")
            self.assertFalse(owners)


class TemporaryProject(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cfg = self.directory / "config.yaml"
        self.env = self.directory / ".env"
        self.env.touch()
        self.cm = ConfigManager(self.cfg, self.env)
        self.cm.data["temp_dir"] = str(self.directory)
        self.wav = self.directory / "last_recording.wav"
        self.wav.write_bytes(b"RIFF" + b"_" * 48)


class StorageTest(TemporaryProject):
    def test_old_profile_hotkey_defaults_preserve_unrelated_settings(self):
        original = ("hotkey: F8\nsuppress_hotkey: false\nmax_duration_seconds: 240\n"
                    "provider: deepseek\nproviders:\n  deepseek:\n    api_key: test-only\n"
                    "    chat_model: model-test\nx-extra: keep\n")
        self.cfg.write_text(original, encoding="utf-8")
        data = self.cm.load()
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), original)
        self.assertEqual(data["hotkey"], "f8")
        self.assertTrue(data["allow_injected_hotkey"])
        self.assertFalse(data["suppress_hotkey"])
        self.assertTrue(data["suppress_mouse_hotkey"])
        self.assertEqual(data["mouse_hotkey"], "")
        data.update(mouse_hotkey="XBUTTON1", allow_injected_hotkey=False, hotkey="Ctrl + F24")
        self.cm.save()
        data = ConfigManager(self.cfg, self.env).data
        self.assertEqual(data["hotkey"], "ctrl+f24")
        self.assertEqual(data["mouse_hotkey"], "xbutton1")
        self.assertFalse(data["allow_injected_hotkey"])
        self.assertEqual(data["max_duration_seconds"], 240)
        self.assertEqual(data["providers"]["deepseek"]["api_key"], "test-only")
        self.assertEqual(data["providers"]["deepseek"]["chat_model"], "model-test")
        self.assertEqual(data["x-extra"], "keep")
        self.cfg.write_text(original + "mouse_hotkey: left\n", encoding="utf-8")
        self.assertEqual(self.cm.load()["mouse_hotkey"], "")

    @patch("main.setup_logging")
    @patch("main.VoiceTypeApp")
    @patch("main.SingleInstanceLock")
    def test_installation_check_skips_all_desktop_side_effects(self, mutex, app, logging):
        import main
        with patch.object(main.sys, "argv", ["VoiceType.exe", "--self-test"]):
            self.assertEqual(0, main.main())
        logging.assert_not_called()
        app.assert_not_called()
        mutex.assert_not_called()

    def test_bad_yaml_keeps_last_working_configuration(self):
        self.cm.data["provider"] = "gemini"
        self.cfg.write_text("providers: [broken", encoding="utf-8")
        self.cm.load()
        self.assertEqual(self.cm.provider, "gemini")
        self.assertTrue(self.cm.load_error)
        with self.assertRaises(ValueError):
            self.cm.save()
        self.assertEqual(self.cfg.read_text(), "providers: [broken")

    def test_malformed_values_do_not_break_startup(self):
        self.cfg.write_text("audio: null\nui: {opacity: .nan}\ncontext: invalid\n"
                            "hotkey: ctrl+ctrl\nproviders: {bailian: null}\n", encoding="utf-8")
        self.cm.load()
        self.assertEqual(self.cm.data["hotkey"], "alt_r")
        self.assertEqual(self.cm.data["audio"]["sample_rate"], 16000)
        self.assertEqual(self.cm.data["ui"]["opacity"], 0.92)
        self.assertEqual(self.cm.context_config["max_chars"], 600)
        self.assertIsInstance(self.cm.get_provider_config(), dict)

    def test_external_edit_and_inline_comment(self):
        self.cfg.write_text("mode: smart  # keep\nprovider: bailian\n", encoding="utf-8")
        self.cm.load()
        self.cm.update_top_level_field("mode", "verbatim")
        self.assertIn("mode: verbatim  # keep", self.cfg.read_text(encoding="utf-8"))
        self.cfg.write_text("mode: smart\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.cm.update_top_level_field("provider", "deepseek")
        self.assertEqual(self.cm.provider, "bailian")
        self.assertEqual(self.cfg.read_text(), "mode: smart\n")
        self.assertFalse(list(self.directory.glob(".voicetype-*")))


class AudioAndShortcutTest(TemporaryProject):
    def test_changed_spec_ends_active_press_once(self):
        listener = HoldHotkeyListener("f2", lambda: None, lambda: None)
        key = SimpleNamespace(vkCode=0x71, flags=0)
        listener._win32_event_filter(WM_KEYDOWN, key)
        listener.update_hotkey("F2")
        listener._win32_event_filter(WM_KEYDOWN, key)
        listener.update_hotkey("alt_r")
        listener._win32_event_filter(WM_KEYUP, key)
        self.assertEqual(listener._event_queue.get_nowait(), "press")
        self.assertEqual(listener._event_queue.get_nowait(), "release")
        with self.assertRaises(queue.Empty):
            listener._event_queue.get_nowait()

    def test_reject_malformed_and_overlapping_combinations(self):
        for spec in ("ctrl+ctrl", "ctrl+ctrl_r", "+a", "ctrl++alt", "alt+"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                parse_hotkey_spec(spec)
        self.assertEqual(len(parse_hotkey_spec("ctrl_l+ctrl_r")), 2)

    @patch("recorder.sd.InputStream")
    def test_recorder_locks_format_and_closes_even_on_stop_error(self, stream):
        rec = AudioRecorder()
        self.assertTrue(rec.start())
        callback = stream.call_args.kwargs["callback"]
        stream.return_value.stop.side_effect = OSError()
        callback(np.ones((16000, 1), dtype=np.int16), 16000, None, None)
        rec.update_settings(48000, 2)
        rec._start_time -= 1
        previous = self.wav.read_bytes()
        target = self.directory / "next.wav"
        result = rec.stop(target)
        stream.return_value.close.assert_called_once()
        self.assertTrue(result.saved)
        self.assertEqual(self.wav.read_bytes(), previous)
        with wave.open(str(target)) as f:
            self.assertEqual((f.getframerate(), f.getnchannels(), f.getnframes()), (16000, 1, 16000))
        self.assertTrue(rec.start())
        callback(np.ones((16000, 1), dtype=np.int16), 16000, None, None)
        self.assertEqual(len(rec._frames), 0)
        rec.abort()

    @patch("recorder.sd.InputStream")
    def test_failed_start_releases_stream(self, stream):
        stream.return_value.start.side_effect = OSError()
        rec = AudioRecorder()
        with self.assertRaises(RuntimeError):
            rec.start()
        stream.return_value.close.assert_called_once()
        self.assertFalse(rec.is_recording)

    def test_wav_failure_retains_cache_and_deletes_partial_file(self):
        original = self.wav.read_bytes()
        with self.assertRaises(FileExistsError):
            AudioRecorder._write_wav_atomic(self.wav, np.zeros((16000, 1)), 16000, 1)
        target = self.directory / "next.wav"
        with patch("recorder.os.rename", side_effect=OSError()), self.assertRaises(OSError):
            AudioRecorder._write_wav_atomic(target, np.zeros((16000, 1)), 16000, 1)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_suffix(".wav.tmp").exists())
        self.assertEqual(self.wav.read_bytes(), original)
        self.assertFalse(self.wav.with_suffix(".wav.tmp").exists())


class ProvidersTest(TemporaryProject):
    def test_bailian_malformed_fields_are_not_silence_or_literal_values(self):
        from transcriber.bailian import _extract_native_asr_text
        for data in ({"text": None}, {"output": {}}, {"output": {"transcripts": [{"text": None}]}},
                     {"output": {"choices": [{"message": None}]}}, {"text": 3}):
            with self.assertRaises(TranscriptionError):
                _extract_native_asr_text(data)
        self.assertEqual(_extract_native_asr_text({"text": ""}), "")
        self.assertEqual(_extract_native_asr_text({"output": {"transcripts": [
            {"text": "第一段"}, {"text": "第二段"}]}}), "第一段第二段")

    def test_invalid_bailian_host_is_not_silently_replaced(self):
        client = BailianTranscriber("test", base_url="no-scheme", model="qwen-audio-3.1-asr-flash")
        with patch.object(client, "_get_http_session") as session, self.assertRaises(TranscriptionError):
            client.transcribe(TranscriptionRequest(self.wav))
        session.assert_not_called()

    def test_deepseek_v1_not_duplicated_and_invalid_response(self):
        client = DeepSeekTranscriber("test", base_url="https://example.invalid/v1/")
        client._session = MagicMock()
        post = client._session.post
        post.return_value.json.return_value = {"text": "第一段"}
        self.assertEqual(client.transcribe(TranscriptionRequest(self.wav)), "第一段")
        self.assertEqual(post.call_args.args[0], "https://example.invalid/v1/tools/asr")
        for body in ({}, {"text": None}, []):
            post.return_value.json.return_value = body
            with self.assertRaises(TranscriptionError):
                client.transcribe(TranscriptionRequest(self.wav))

    def test_second_stage_startup_or_parse_failure_returns_original(self):
        client = DeepSeekTranscriber("test", polish_min_chars=0)
        with patch.object(client, "_call_asr", return_value="文字"), patch.object(client, "_get_chat_client") as chat:
            chat.return_value.chat.completions.create.return_value = SimpleNamespace(choices=[object()])
            self.assertEqual(client.transcribe(TranscriptionRequest(self.wav)), "文字")
            chat.side_effect = RuntimeError("private")
            self.assertEqual(client.transcribe(TranscriptionRequest(self.wav)), "文字")
        bailian = BailianTranscriber("test", model="qwen-audio-3.1-asr-flash", polish_model="polish")
        with patch.object(bailian, "_transcribe_native", return_value="原始文本"), \
                patch.object(bailian, "_get_openai_client", side_effect=OSError()):
            self.assertEqual(bailian.transcribe(TranscriptionRequest(self.wav)), "原始文本")

    def test_compatible_silence_and_other_errors(self):
        client = BailianTranscriber("test", model="qwen3-asr-flash")
        with patch.object(client, "_get_openai_client") as get:
            create = get.return_value.chat.completions.create
            create.side_effect = ValueError("ASR_RESPONSE_HAVE_NO_WORDS")
            self.assertEqual(client.transcribe(TranscriptionRequest(self.wav)), "")
            create.side_effect = ValueError("Sensitive content")
            with self.assertRaises(TranscriptionError) as result:
                client.transcribe(TranscriptionRequest(self.wav))
            self.assertNotIn("Sensitive content", str(result.exception))

    def test_http_errors_do_not_leak_response_or_credentials(self):
        client = DeepSeekTranscriber("test")
        client._session = MagicMock()
        response = requests.Response()
        response.status_code = 401
        response._content = b"private response"
        client._session.post.side_effect = requests.HTTPError("secret url", response=response)
        with self.assertRaises(TranscriptionError) as raised:
            client.transcribe(TranscriptionRequest(self.wav))
        text = str(raised.exception)
        self.assertIn("401", text)
        self.assertNotIn("secret", text)
        self.assertNotIn("private", text)

    def test_gemini_missing_output_and_file_cleanup(self):
        client = GeminiTranscriber("test", model="gemini-transcribe-1")
        with patch.object(client, "_get_client") as get:
            get.return_value.files.upload.return_value = SimpleNamespace(name="demo", uri="demo://test")
            get.return_value.interactions.create.return_value = SimpleNamespace()
            with self.assertRaises(TranscriptionError):
                client.transcribe(TranscriptionRequest(self.wav))
            get.return_value.files.delete.assert_called_once_with(name="demo")


class ContextAndDeliveryTest(TemporaryProject):
    def test_live_reload_applies_saved_keyboard_mouse_and_injection_policy(self):
        from hotkey import WM_XBUTTONDOWN, WM_XBUTTONUP
        app = self.app()
        app.recorder = MagicMock()
        app._rebuild_transcriber = MagicMock()
        app._apply_context_settings = MagicMock()
        listener = app.hotkey_listener = HoldHotkeyListener("f8", MagicMock(), MagicMock())
        self.cm.data.update(hotkey="f9", mouse_hotkey="xbutton1", allow_injected_hotkey=False,
                            suppress_mouse_hotkey=False)
        self.cm.save()
        app._reload_config()
        self.assertEqual(listener.hotkey, "f9")
        for vk, flags in [(0x77, 0), (0x78, 16), (0x78, 0)]:
            for msg in (WM_KEYDOWN, WM_KEYUP):
                listener._win32_event_filter(msg, SimpleNamespace(vkCode=vk, flags=flags))
        for msg in (WM_XBUTTONDOWN, WM_XBUTTONUP):
            listener._mouse_filter(msg, SimpleNamespace(mouseData=1 << 16, flags=0))
        self.assertEqual(list(listener._event_queue.queue), ["press", "release"] * 2)
        self.assertEqual(app._shortcut_label(), "F9 / 鼠标 4")
        self.assertFalse(listener._suppress_mouse)

    def test_short_and_long_holds_through_dispatch_and_audio(self):
        # Exercise the real app callbacks and WAV policy, using synthetic samples
        # and a controlled clock. No desktop input, device, service or clipboard.
        from hotkey import WM_XBUTTONDOWN, WM_XBUTTONUP
        for module in ("hotkey.mouse.Listener", "hotkey.keyboard.Listener",
                       "main.focused_control", "main.foreground_window"):
            self.enterContext(patch(module))
        driver = self.enterContext(patch("recorder.sd.InputStream"))
        clock = self.enterContext(patch("recorder.time"))
        app = self.app()
        app._busy_transcribing = False
        app._capture_number = 0
        app.recorder = AudioRecorder(fast_start=False, max_duration_seconds=0)
        self.addCleanup(app.recorder.abort)
        app.context_reader.enabled = False
        app._start_transcription_task = MagicMock()
        started, finished = threading.Event(), threading.Event()
        app.capsule.show_listening.side_effect = lambda _: started.set()

        def finish():
            app._handle_hotkey_release()
            finished.set()

        listener = app.hotkey_listener = HoldHotkeyListener("f8", app._handle_hotkey_press, finish)
        listener.start()
        self.addCleanup(listener.stop)
        for device in ("physical", "injected", "xbutton1", "xbutton2"):
            mouse = device.startswith("xbutton")
            listener.update_hotkey("f8", mouse_hotkey=device if mouse else "")

            def emit(down):
                if mouse:
                    listener._mouse_filter(WM_XBUTTONDOWN if down else WM_XBUTTONUP,
                                           SimpleNamespace(mouseData=int(device[-1]) << 16, flags=0))
                else:
                    listener._win32_event_filter(WM_KEYDOWN if down else WM_KEYUP,
                                                 SimpleNamespace(vkCode=0x77, flags=16 if device == "injected" else 0))

            for duration in (0.39, 0.40, 3.0):
                with self.subTest(device=device, duration=duration):
                    app._start_transcription_task.reset_mock()
                    started.clear()
                    finished.clear()
                    before = self.wav.read_bytes()
                    clock.monotonic.return_value = 0.
                    emit(True)
                    self.assertTrue(started.wait(2))
                    count = int(16000 * duration)
                    driver.call_args.kwargs["callback"](np.zeros((count, 1), dtype=np.int16), count, None, None)
                    emit(True)
                    clock.monotonic.return_value = duration
                    emit(False)
                    self.assertTrue(finished.wait(2))
                    self.assertFalse(app.recorder.is_recording)
                    if duration < 0.4:
                        self.assertEqual(self.wav.read_bytes(), before)
                        app._start_transcription_task.assert_not_called()
                    else:
                        app._start_transcription_task.assert_called_once()
                        saved = app._start_transcription_task.call_args.args[0]
                        self.assertNotEqual(self.wav, saved)
                        self.assertEqual(self.wav.read_bytes(), before)
                        with wave.open(str(saved)) as wav:
                            self.assertEqual(wav.getnframes(), count)
        self.assertEqual(12, app._capture_number)

    def test_updated_blocklist_clears_history_and_pending_retry(self):
        reader = ContextReader(enabled=True, read_uia=False, privacy_blacklist=["old"])
        self.addCleanup(reader.stop)
        snap = ContextSnapshot(window_title="文稿", process_name="sample.exe")
        reader.record_transcription(snap, "test")
        self.assertTrue(reader.memory.get_recent(snap.window_key))
        app = self.app()
        app.context_reader = reader
        app._last_context_text = "old text"
        app._last_context_snapshot = snap
        pending = app._pending_ctx_future = MagicMock()
        self.cm.data["context"].update(enabled=True, read_uia=False, privacy_blacklist=["sample.exe"])
        app._apply_context_settings()
        pending.cancel.assert_called_once()
        self.assertIsNone(app._last_context_snapshot)
        self.assertFalse(app._last_context_text)
        reader.record_transcription(snap, "late response")
        self.assertFalse(reader.memory.get_recent(snap.window_key))

    @patch("main.paste_text_safely")
    def test_unexpected_provider_error_does_not_leak_in_logs_or_toast(self, paste):
        app = self.app()
        app._transcriber.transcribe.side_effect = ValueError("private-response")
        with self.assertLogs("voicetype", level="ERROR") as logs:
            app._transcription_worker(self.wav, "", None, 17)
        self.assertNotIn("private-response", str(logs.output))
        self.assertNotIn("private-response", str(app.tray.notify.call_args))
        paste.assert_not_called()

    def test_no_stale_window_text_or_unknown_password_status(self):
        reader = ContextReader(enabled=True, read_uia=False)
        self.addCleanup(reader.stop)
        with patch("context_reader.get_foreground_window_info", return_value=(42, "other", "test.exe")):
            snap = reader.capture_async(43).result()
            self.assertTrue(snap.blocked_by_privacy)
            reader.read_uia = True
            focused = MagicMock()
            del focused.CurrentIsPassword
            uia = MagicMock()
            uia.GetFocusedElement.return_value = focused
            with patch.object(reader, "_read_element_text") as read:
                snap = reader._perform_capture(uia, MagicMock(), 42)
                self.assertTrue(snap.blocked_by_privacy)
                read.assert_not_called()

    def test_browser_fields_sharing_the_same_hwnd_use_uia_id_once_available(self):
        reader = ContextReader(read_uia=False, privacy_blacklist=[])
        self.addCleanup(reader.stop)
        element = MagicMock(CurrentIsPassword=False)
        element.GetRuntimeId.return_value = (700001, 987654321)
        uia = MagicMock()
        uia.GetFocusedElement.return_value = element
        with (patch("comtypes.client.GetModule"), patch("comtypes.client.CreateObject", return_value=uia),
              patch("context_reader.user32.GetForegroundWindow", return_value=42),
              patch("context_reader.get_foreground_window_info", return_value=(42, "模拟网页", "test.exe")),
              patch.object(reader, "_read_element_text", return_value="草稿") as read,
              patch.object(reader, "_read_nearby_dialog_text", return_value="") as nearby):
            reader.read_uia = True
            snap = reader.capture_async(42).result(timeout=3)
            self.assertEqual((700001, 987654321), snap.focus_id)
            self.assertNotIn("987654321", snap.format_for_prompt() + repr(snap))
            self.assertTrue(reader.matches_capture(42, snap))
            self.assertFalse(reader.matches_capture(43, snap))
            element.GetRuntimeId.return_value = (700001, 23)
            self.assertFalse(reader.matches_capture(42, snap))
            element.GetRuntimeId.side_effect = OSError("expired")
            self.assertFalse(reader.matches_capture(42, snap))
            element.CurrentIsPassword = True
            self.assertFalse(reader.matches_capture(42, snap))
            password = reader.capture_async(42).result(timeout=3)
            self.assertTrue(password.password_field)
            self.assertTrue(password.blocked_by_privacy)
            self.assertFalse(reader.matches_capture(42, password))
            read.assert_called_once()
            nearby.assert_called_once()
            reader.stop()

    def test_focus_check_timeout_and_disabled_context_are_non_destructive(self):
        reader = ContextReader(read_uia=False)
        snap = ContextSnapshot(focus_id=(1, 2, 3))
        self.assertFalse(reader.matches_capture(5, snap))
        self.assertTrue(reader.matches_capture(5, None))
        self.assertTrue(reader.matches_capture(5, ContextSnapshot()))
        reader.read_uia = True
        reader._worker = MagicMock()
        self.assertFalse(reader.matches_capture(5, snap, timeout=0.001))
        self.assertTrue(reader._task_queue.get_nowait().result.cancelled())
        reader.stop()

    @patch("main.paste_text_safely")
    def test_uia_focus_mismatch_sends_result_to_tray_without_touching_clipboard(self, paste):
        app = self.app()
        app.context_reader.matches_capture.return_value = False
        snap = ContextSnapshot(focus_id=(9, 14))
        app._transcription_worker(self.wav, "", snap, 111, 222)
        app.context_reader.matches_capture.assert_called_once_with(111, snap)
        paste.assert_not_called()
        app.context_reader.record_transcription.assert_not_called()
        self.assertEqual("敏感文字", app._pending_text)

    def test_memory_resize_and_disabled_clear(self):
        reader = ContextReader(read_uia=False)
        self.addCleanup(reader.stop)
        key = ("doc", "标题")
        for item in ["a", "b", "c"]:
            reader.memory.record(key, item)
        reader.memory.update_limits(2, 60)
        self.assertEqual(reader.memory.get_recent(key), ["b", "c"])
        reader.update_settings(False, False, False, 500)
        self.assertEqual(reader.memory.get_recent(key), [])
        snap = ContextSnapshot(window_title="很长" * 200, draft_text="文本" * 200)
        self.assertLessEqual(len(snap.format_for_prompt(100)), 100)

    def app(self):
        app = VoiceTypeApp.__new__(VoiceTypeApp)
        app.config = self.cm
        app._state_lock = threading.Lock()
        app._capture_lock = threading.RLock()
        app._destination_revision = app._last_revision = 0
        app._selected_provider = self.cm.provider
        app._pending_text = ""
        app._busy_transcribing = True
        app._shutting_down = False
        app._transcriber = MagicMock()
        app._transcriber.transcribe.return_value = "敏感文字"
        app.capsule = MagicMock()
        app.context_reader = MagicMock()
        app.sound = MagicMock()
        app.tray = MagicMock()
        return app

    @patch("main.paste_text_safely", return_value=False)
    @patch("main.set_clipboard_text")
    def test_switched_window_result_available_in_tray(self, copy_text, paste):
        app = self.app()
        with self.assertLogs("voicetype", level="INFO") as logs:
            app._transcription_worker(self.wav, "用于上下文的文本", None, 123)
        self.assertNotIn("敏感文字", str(logs.output))
        self.assertNotIn("用于上下文的文本", str(logs.output))
        self.assertEqual(paste.call_args.kwargs["target_hwnd"], 123)
        copy_text.assert_not_called()
        self.assertFalse(app._busy_transcribing)
        self.assertEqual(app._pending_text, "敏感文字")
        app._copy_pending()
        copy_text.assert_called_once_with("敏感文字", True)
        self.assertFalse(app._pending_text)

    @patch("main.set_clipboard_text")
    @patch("main.paste_text_safely", return_value=False)
    def test_history_reaches_delivery_when_uia_rejects_target_or_raises(self, paste, copy_text):
        for error in (None, OSError("控件已销毁")):
            app = self.app()
            app.config.data["exclude_from_clipboard_history"] = False
            app.context_reader.matches_capture.return_value = False
            app.context_reader.matches_capture.side_effect = error
            app._transcription_worker(self.wav, "", ContextSnapshot(focus_id=(9,)), 111, 222)
            paste.assert_called_once()
            kwargs = paste.call_args.kwargs
            self.assertEqual((kwargs["target_hwnd"], kwargs["target_focus"]), (0, 0))
            self.assertFalse(kwargs["exclude_from_history"])
            self.assertEqual(kwargs["text"], "敏感文字")
            self.assertEqual(app._pending_text, "敏感文字")
            self.assertIn("Win + V", app.tray.notify.call_args.args[0])
            app.context_reader.record_transcription.assert_not_called()
            copy_text.assert_not_called()
            paste.reset_mock()

    @patch("main.paste_text_safely", return_value=True)
    def test_history_in_normal_transcription_and_no_empty_or_failed_result(self, paste):
        app = self.app()
        app.config.data["exclude_from_clipboard_history"] = False
        app.context_reader.matches_capture.return_value = True
        app._transcriber.transcribe.side_effect = ["成功", "", TranscriptionError("离线")]
        for _ in range(3):
            app._transcription_worker(self.wav, "", None, 111, 222)
        paste.assert_called_once()
        self.assertEqual(paste.call_args.kwargs["target_hwnd"], 111)
        self.assertEqual(paste.call_args.kwargs["target_focus"], 222)
        self.assertFalse(paste.call_args.kwargs["exclude_from_history"])
        self.assertEqual(paste.call_args.kwargs["text"], "成功")
        app.context_reader.record_transcription.assert_called_once_with(None, "成功")
        self.assertFalse(app._pending_text)

    @patch("main.set_clipboard_text")
    @patch("main.paste_text_safely", side_effect=OSError("锁定"))
    def test_history_clipboard_error_keeps_manual_recovery(self, paste, copy_text):
        app = self.app()
        app.config.data["exclude_from_clipboard_history"] = False
        app.context_reader.matches_capture.return_value = False
        app._transcription_worker(self.wav, "", None, 0)
        self.assertEqual(app._pending_text, "敏感文字")
        self.assertNotIn("Win + V", app.tray.notify.call_args.args[0])
        self.assertIn("复制未上屏的转写", app.tray.notify.call_args.args[0])
        app._copy_pending()
        copy_text.assert_called_once_with("敏感文字", False)
        self.assertFalse(app._pending_text)

    @patch("main.paste_text_safely")
    def test_cancelled_delivery_never_pastes(self, paste):
        app = self.app()
        app._shutting_down = True
        app._transcription_worker(self.wav, "", None, 17)
        paste.assert_not_called()

    @patch("main.foreground_window", return_value=888)
    @patch("main.focused_control", return_value=889)
    def test_recording_precedes_sound_ui_and_context(self, focus, foreground):
        app = self.app()
        app._busy_transcribing = False
        app._capture_number = 0
        app.hotkey_listener = MagicMock()
        app.hotkey_listener.current_press_held.return_value = True
        app.recorder = MagicMock()
        app.recorder.is_recording = False
        log = []
        app.recorder.start.side_effect = lambda **_: log.append("record") or True
        app.sound.play_start.side_effect = lambda: log.append("cue")
        app.capsule.show_listening.side_effect = lambda _: log.append("ui")
        app.context_reader.capture_async.side_effect = lambda _: log.append("context") or MagicMock()
        app._handle_hotkey_press()
        self.assertEqual(["record", "cue", "ui", "context"], log)
        self.assertEqual(888, app._capture_target)
        self.assertEqual(889, app._capture_focus)
        app._pending_ctx_future.result.assert_not_called()

    def test_late_timer_and_second_release_do_not_stop_next_capture(self):
        app = self.app()
        app._capture_number = 2
        app.recorder = MagicMock()
        app.recorder.is_recording = True
        app._handle_hotkey_release(1)
        app.recorder.stop.assert_not_called()
        app.recorder.is_recording = False
        app._handle_hotkey_release()
        app.recorder.stop.assert_not_called()

    def test_retry_after_wav_replaced_does_not_inherit_context_or_target(self):
        app = self.app()
        app._busy_transcribing = False
        app.recorder = MagicMock()
        app.recorder.is_recording = False
        app._last_wav_id = app._wav_id(self.wav)
        app._last_context_snapshot = ContextSnapshot(window_title="旧标题")
        app._last_context_text = "旧上下文"
        app._last_target = 111
        self.wav.write_bytes(b"RIFF" + b"x" * 100)
        with patch.object(app, "_start_transcription_task") as start:
            app._retry_last_transcription()
        start.assert_called_once_with(self.wav, "", None, 0, 0, 0)

    def test_switching_account_during_capture_requires_explicit_retry(self):
        app = self.app()
        app._last_wav_id = app._wav_id(self.wav)
        app.recorder = MagicMock(is_recording=False)
        app._last_context_snapshot = ContextSnapshot(window_title="旧窗口")
        app._last_context_text = "旧上下文"
        app._last_target, app._last_focus = 111, 222
        app._destination_revision += 1
        app._transcription_worker(self.wav, "旧上下文", None, 111, 222, 0)
        app._transcriber.transcribe.assert_not_called()
        self.assertIn("尚未上传", app.tray.notify.call_args.args[0])
        with patch.object(app, "_start_transcription_task") as start:
            app._retry_last_transcription()
        start.assert_called_once_with(self.wav, "", None, 0, 0, 1)
