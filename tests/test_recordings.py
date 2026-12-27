"""Synthetic WAVs only. Never use the desktop microphone, user settings or real services."""
from __future__ import annotations

import io
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch
import wave

import numpy as np

from config import ConfigManager
from main import VoiceTypeApp
from recording_window import RecordingWindow
from recordings import Recordings
from transcriber import DeepSeekTranscriber, TranscriptionError, TranscriptionRequest
from transcriber.base import provider_error
from transcriber.segments import join_results, transcribe_in_parts


def make_audio(path: Path, seconds=1, rate=16000, channels=1):
    path.parent.mkdir(exist_ok=True, parents=True)
    pcm = np.arange(round(seconds * rate) * channels, dtype="<i2")
    pcm[104 * rate * channels:105 * rate * channels] = 0
    with wave.open(str(path), "wb") as stream:
        stream.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(pcm.tobytes())
    return pcm.tobytes()


class AudioCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.audio = self.base / "test.wav"
        self.library = Recordings(self.base / "recordings", self.base / "last_recording.wav")


class Segments(AudioCase):
    def test_128_82_seconds_two_wav_parts_then_one_polish(self):
        pcm = make_audio(self.audio, 128.82)
        original = self.audio.read_bytes()
        ds = DeepSeekTranscriber("test", polish_min_chars=0)
        pieces = []
        progress = []

        def asr(url, **kwargs):
            item = kwargs["files"]["file"]
            self.assertEqual(item[0], "recording.wav")
            with wave.open(io.BytesIO(item[1].read())) as reader:
                self.assertEqual(reader.getframerate(), 16000)
                self.assertLessEqual(reader.getnframes(), 110 * 16000)
                pieces.append(reader.readframes(reader.getnframes()))
            result = Mock(status_code=200)
            result.json.return_value = {"text": ("前半段，", "后半段。")[len(pieces)-1]}
            return result

        ds._session = Mock()
        ds._session.post.side_effect = asr
        req = TranscriptionRequest(self.audio, progress=lambda i, n: progress.append((i, n)))
        with patch.object(ds, "_polish_with_chat", return_value="完整文本") as polish:
            self.assertEqual(ds.transcribe(req), "完整文本")
            polish.assert_called_once_with("前半段，后半段。", req)
        self.assertEqual(progress, [(1, 2), (2, 2)])
        self.assertTrue(104 < len(pieces[0])/32000 < 105)
        self.assertEqual(b"".join(pieces), pcm)
        self.assertEqual(self.audio.read_bytes(), original)

    def test_just_over_limit_120_and_ten_minutes_are_sample_exact(self):
        for seconds, rate, channels in ((110, 16000, 1), (110.0000625, 16000, 1), (120, 16000, 1),
                                       (600, 16000, 1), (115, 48000, 2)):
            pcm = make_audio(self.audio, seconds, rate, channels)
            parts = []

            def capture(req):
                self.assertLessEqual(req.audio_path.stat().st_size, 8*1024*1024)
                with wave.open(str(req.audio_path)) as f:
                    self.assertEqual((rate, channels), (f.getframerate(), f.getnchannels()))
                    self.assertTrue(0 < f.getnframes() <= 110 * rate)
                    parts.append(f.readframes(f.getnframes()))
                return "word"

            output = transcribe_in_parts(TranscriptionRequest(self.audio), capture)
            self.assertEqual(output, " ".join(["word"] * len(parts)))
            self.assertEqual(b"".join(parts), pcm)
            self.assertEqual(len(parts) == 1, seconds == 110)

    def test_part_failure_and_cancellation_never_polish_or_emit_a_partial_result(self):
        make_audio(self.audio, 128.82)
        ds = DeepSeekTranscriber("test", polish_min_chars=0)
        for error in (TranscriptionError("HTTP 402"), ""):
            with patch.object(ds, "_call_asr", side_effect=["第一段", error]) as calls, \
                    patch.object(ds, "_polish_with_chat") as polish:
                with self.assertRaisesRegex(TranscriptionError, "2/2"):
                    ds.transcribe(TranscriptionRequest(self.audio))
                polish.assert_not_called()
                self.assertFalse(calls.call_args.args[0].audio_path.exists())
                self.assertTrue(self.audio.exists())
        self.assertEqual(join_results(["重复", "", "重复", "word", "end."]), "重复重复word end.")

    def test_silent_part_allowed_and_status_specific_errors(self):
        make_audio(self.audio, 120)
        with self.audio.open("r+b") as out:
            out.seek(44 + 104 * 32000)
            out.write(bytes(16 * 32000))
        self.assertEqual("内容", transcribe_in_parts(TranscriptionRequest(self.audio), Mock(side_effect=["内容", ""])))
        for status, hint in [(400, "时长"), (401, "密钥"), (402, "余额"), (403, "权限"),
                             (408, "超时"), (413, "大小"), (429, "额度"), (503, "繁忙"), (504, "超时")]:
            error = RuntimeError("private")
            error.status_code = status
            message = str(provider_error("service", error))
            self.assertIn(hint, message)
            self.assertNotIn("private", message)
        self.assertIn("超时", str(provider_error("ASR", TimeoutError("secret"))))


class LocalHistory(AudioCase):
    def test_failed_or_incomplete_and_old_cache_survive_rotation_and_restart(self):
        lib = self.library
        protected = [lib.legacy] + [lib.new_path() for _ in range(4)]
        for path in protected:
            make_audio(path, .25)
        lib.update(protected[1], "failed", message="失败")
        lib.update(protected[2], "empty")
        protected[3].with_suffix(".json").write_text('{"state":"success"}')
        for i in range(54):
            path = lib.new_path()
            make_audio(path, .2)
            lib.update(path, "success", text=str(i))
        items = Recordings(lib.directory, lib.legacy).list()
        self.assertEqual(len(items), 55)
        self.assertEqual({c.text for c in items if c.state == "success"}, {str(i) for i in range(4,54)})
        for path in protected:
            self.assertTrue(path.exists())
        # Retrying an older failure must not instantly delete it as the oldest file.
        lib.update(protected[1], "success", text="重试完成")
        self.assertEqual(lib.get(protected[1]).text, "重试完成")
        self.assertEqual(sum(c.state == "success" for c in lib.list()), 50)

    def test_delete_cannot_target_a_different_clip_or_metadata(self):
        path = self.library.new_path()
        second = self.library.new_path()
        make_audio(path)
        make_audio(second)
        clip = self.library.get(path)
        self.library.update(path, "success", text="内容")
        with self.assertRaises(OSError):
            self.library.delete(clip)
        self.assertTrue(path.exists())
        self.library.delete(self.library.get(path))
        self.assertFalse(path.exists())
        self.assertFalse(path.with_suffix(".json").exists())
        self.assertTrue(second.exists())

    def test_duration_upgrade_preserves_custom_limits_and_allows_explicit_120(self):
        path = self.base / "config.yaml"
        for value, expected in [(120, 600), (180, 180), (777, 777)]:
            path.write_text(f"max_duration_seconds: {value}.0\n", encoding="utf-8")
            cfg = ConfigManager(path)
            self.assertEqual(cfg.data["max_duration_seconds"], expected)
        cfg.data["max_duration_seconds"] = 120
        cfg.save()
        self.assertEqual(ConfigManager(path).data["max_duration_seconds"], 120)

    def app(self):
        app = VoiceTypeApp.__new__(VoiceTypeApp)
        app._state_lock, app._capture_lock = threading.Lock(), threading.RLock()
        app._shutting_down = False
        app._busy_transcribing = True
        app._last_wav_id = None
        app._pending_text = ""
        app._destination_revision = 1
        app._transcriber = Mock()
        app._transcriber.transcribe.return_value = "转写结果"
        app.config = ConfigManager(self.base / "config.yaml")
        app.config.data["temp_dir"] = str(self.base)
        app.capsule, app.tray, app.sound = MagicMock(), Mock(), Mock()
        app.recorder = Mock(is_recording=False)
        app._history_window = Mock()
        app.capsule.run_on_main_thread.side_effect = lambda fn: fn()
        return app

    @patch("main.paste_text_safely")
    @patch("main.set_clipboard_text")
    def test_selected_recording_copied_before_exact_delete_prompt(self, copy, paste):
        for exclude in (True, False):
            app = self.app()
            app.config.data["exclude_from_clipboard_history"] = exclude
            path = app.recordings.new_path()
            make_audio(path)
            app.recordings.update(path, "failed")
            other = app.recordings.new_path()
            make_audio(other)
            events = []
            copy.side_effect = lambda *_: events.append("copy")
            app._history_window.ask_delete.side_effect = lambda clip: events.append(clip.path)
            app._transcription_worker(path, "", None, revision=1, history_only=True)
            copy.assert_called_once_with("转写结果", exclude)
            copy.reset_mock()
            self.assertEqual(events, ["copy", path])
            self.assertEqual(app.recordings.get(path).state, "success")
            self.assertTrue(other.exists())
            self.assertEqual(app._transcriber.transcribe.call_args.args[0].context_text, "")
            paste.assert_not_called()

    @patch("main.set_clipboard_text", side_effect=OSError("busy"))
    def test_no_prompt_when_clipboard_fails_no_text_wrong_account_or_api_error(self, copy):
        app = self.app()
        for answer in ("转写结果", "", TranscriptionError("HTTP 402"), "changed"):
            path = app.recordings.new_path()
            make_audio(path)
            app._transcriber.transcribe.side_effect = [answer]
            app._transcription_worker(path, "", None, revision=2 if answer == "changed" else 1, history_only=True)
            self.assertTrue(path.exists())
            self.assertNotEqual(app.recordings.get(path).state, "success")
            app._history_window.ask_delete.assert_not_called()
        copy.assert_called_once()
        self.assertEqual(app._pending_text, "转写结果")

    @unittest.skipUnless(os.getenv("VT_TEST_DESKTOP") == "private", "Use tests/run_isolated.py")
    @patch("recording_window.messagebox.askyesno")
    def test_history_window_uses_captured_row_and_defaults_to_keep(self, ask):
        import tkinter as tk
        app = self.app()
        app._busy_transcribing = False
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        window = app._history_window = RecordingWindow(root, app)
        self.addCleanup(window.close)
        for _ in range(2):
            path = app.recordings.new_path()
            make_audio(path)
            app.recordings.update(path, "success", text="测试")
        window.open()
        root.update()
        self.assertEqual(len(window.tree.get_children()), 2)
        selected = window.selected
        other = next(c for c in window.clips.values() if c != selected)
        ask.return_value = False
        window.ask_delete(other)
        self.assertEqual(ask.call_args.kwargs["default"], "no")
        self.assertTrue(other.path.is_file())
        ask.return_value = True
        window.ask_delete(other)
        self.assertFalse(other.path.exists())
        self.assertTrue(selected.path.exists())
        self.assertEqual(len(window.tree.get_children()), 1)
