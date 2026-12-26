"""Offline input, hotkey and cue regressions. Never open a real device or play audio."""
from __future__ import annotations

import io
from pathlib import Path
import tempfile
import threading
import unittest
import wave
from unittest.mock import Mock, patch

import numpy as np

from config import ConfigManager, DEFAULT_CUE_VOLUME
from hotkey import HoldHotkeyListener, WM_SYSKEYDOWN, WM_SYSKEYUP
from recorder import AudioRecorder
from ui import SoundFeedback, _cue_wav


class StandbyTest(unittest.TestCase):
    def setUp(self):
        self.streams = []
        self.driver = self.enterContext(patch("recorder.sd.InputStream", side_effect=self.open_stream))
        self.apis = self.enterContext(patch("recorder.sd.query_hostapis", return_value=[
            {"name": "MME", "default_input_device": 1},
            {"name": "Windows WASAPI", "default_input_device": 52},
        ]))
        self.device = self.enterContext(patch("recorder.sd.query_devices", return_value={"hostapi": 1}))
        self.wasapi = self.enterContext(patch("recorder.sd.WasapiSettings"))
        self.levels = []
        self.rec = AudioRecorder(on_level=self.levels.append)
        self.addCleanup(self.rec.abort)
        self.wav = Path(self.enterContext(tempfile.TemporaryDirectory())) / "last.wav"

    def open_stream(self, **kwargs):
        handle = Mock()
        handle.args = kwargs
        self.streams.append(handle)
        return handle

    @staticmethod
    def send(stream, value, frames=160):
        data = np.full((frames, 1), value, dtype=np.int16)
        stream.args["callback"](data, frames, None, None)
        data[:] = -99  # The driver's buffer can be reused immediately.

    def test_warm_input_is_silent_until_press_and_keeps_first_sample(self):
        self.rec.prepare()
        self.rec.prepare()
        handle, = self.streams
        self.assertFalse(self.rec.is_recording)
        handle.start.assert_not_called()
        self.assertEqual(handle.args["device"], 52)
        self.assertEqual(handle.args["latency"], "low")
        self.assertEqual(handle.args["blocksize"], 0)
        self.wasapi.assert_called_once_with(exclusive=False, auto_convert=True)
        self.send(handle, 77)
        self.assertFalse(self.rec._frames)
        self.assertFalse(self.levels)
        handle.start.side_effect = lambda: self.send(handle, 333)
        self.assertTrue(self.rec.start())
        self.assertFalse(self.rec.start())
        self.rec.prepare()
        self.assertEqual(self.driver.call_count, 1)
        self.assertEqual(self.apis.call_count, 1)
        self.assertIsNotNone(self.rec._first_frame_time)
        self.assertEqual(len(self.levels), 1)
        self.send(handle, 555, 159)
        self.assertTrue(self.rec.stop(self.wav, min_duration_seconds=0).saved)
        self.send(handle, 666)
        with wave.open(str(self.wav)) as f:
            self.assertEqual(f.getnframes(), 319)
            self.assertEqual(np.frombuffer(f.readframes(319), dtype="<i2").tolist(), [333] * 160 + [555] * 159)
        handle.stop.assert_called_once()
        handle.close.assert_called_once()
        self.rec.prepare()
        self.rec.start()
        self.send(handle, 111)
        self.assertFalse(self.rec._frames)
        self.send(self.streams[1], 222)
        self.assertEqual(len(self.rec._frames), 1)

    def test_first_frame_does_not_wait_for_logging_or_timer_setup(self):
        self.rec.prepare()
        stream, = self.streams
        def receive_during_bookkeeping(*args):
            self.assertFalse(self.rec._lock.locked())
            self.send(stream, 900)
        with patch("recorder.logger.info", side_effect=receive_during_bookkeeping), \
                patch("recorder.threading.Timer") as timer:
            timer.return_value.start.side_effect = receive_during_bookkeeping
            self.assertTrue(self.rec.start(on_max_duration=Mock()))
        self.assertEqual(2, len(self.rec._frames))

    def test_failed_standby_start_retries_once_and_rejects_late_frames(self):
        self.rec.prepare()
        old, = self.streams
        def disconnected():
            self.send(old, 12)
            raise OSError("headset disconnected")
        old.start.side_effect = disconnected
        self.assertTrue(self.rec.start())
        self.assertEqual(self.driver.call_count, 2)
        old.close.assert_called_once()
        self.send(old, 22)
        self.assertFalse(self.rec._frames)
        new = self.streams[-1]
        self.assertIsNone(new.args["device"])
        self.send(new, 32)
        self.assertEqual(self.rec._frames[0][0, 0], 32)

    def test_no_background_retry_loop_or_sound_on_unsupported_host(self):
        self.apis.return_value = [{"name": "MME", "default_input_device": 1}]
        self.rec.prepare()
        self.driver.assert_not_called()
        self.assertTrue(self.rec.start())
        self.assertEqual(self.driver.call_count, 1)
        self.assertIsNone(self.streams[0].args["device"])

    def test_setting_change_disposes_old_stream_and_preserves_explicit_device(self):
        self.rec.prepare()
        old, = self.streams
        self.apis.return_value = {"name": "MME"}
        self.rec.update_settings(device=8)
        self.rec.prepare()
        old.close.assert_called_once()
        old.start.assert_not_called()
        old.stop.assert_not_called()
        new = self.streams[-1]
        self.assertEqual(8, new.args["device"])
        self.rec.update_settings(device=9, fast_start=False)
        self.rec.prepare()
        new.close.assert_called_once()
        self.assertEqual(2, self.driver.call_count)
        self.rec.start()
        self.assertEqual(9, self.streams[-1].args["device"])
        self.assertTrue(self.rec.is_recording)

    def test_exclusive_backend_is_never_opened_until_press(self):
        self.apis.return_value = {"name": "Windows WDM-KS"}
        self.rec.update_settings(device=7)
        self.rec.prepare()
        self.driver.assert_not_called()
        self.rec.start()
        self.assertEqual(7, self.streams[0].args["device"])

    def test_shutdown_during_open_disposes_late_handle(self):
        opening, release = threading.Event(), threading.Event()
        def delayed(**kwargs):
            opening.set()
            release.wait(2)
            return self.open_stream(**kwargs)
        self.driver.side_effect = delayed
        worker = threading.Thread(target=self.rec.prepare)
        worker.start()
        self.assertTrue(opening.wait(2))
        self.rec.abort()
        release.set()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertIsNone(self.rec._prepared)
        self.streams[0].start.assert_not_called()
        self.streams[0].close.assert_called_once()

    def test_abort_closes_idle_device(self):
        self.rec.prepare()
        self.rec.abort()
        self.rec.abort()
        self.streams[0].close.assert_called_once()
        self.streams[0].start.assert_not_called()
        self.assertFalse(self.rec.is_recording)

    def test_release_during_cold_open_never_late_starts_a_microphone(self):
        entered, ready = threading.Event(), threading.Event()
        pressed = threading.Event()
        pressed.set()
        def delayed(**kwargs):
            entered.set()
            ready.wait(2)
            return self.open_stream(**kwargs)
        self.driver.side_effect = delayed
        result = []
        worker = threading.Thread(target=lambda: result.append(self.rec.start(still_requested=pressed.is_set)))
        worker.start()
        self.assertTrue(entered.wait(2))
        pressed.clear()
        ready.set()
        worker.join(2)
        self.assertEqual([False], result)
        self.assertFalse(self.rec.is_recording)
        self.streams[0].start.assert_not_called()
        self.streams[0].close.assert_called_once()
        pressed.set()
        self.assertTrue(self.rec.start(still_requested=pressed.is_set))
        self.streams[1].start.assert_called_once()

    @patch("hotkey.keyboard.Listener")
    def test_old_press_queued_during_prepare_cannot_consume_next_hold(self, _):
        entered, ready, dispatched = threading.Event(), threading.Event(), threading.Event()
        held = []
        def prepare():
            entered.set()
            ready.wait(2)
        def press():
            held.append(key.current_press_held())
            if len(held) == 2:
                dispatched.set()
        key = HoldHotkeyListener("alt_r", press, lambda: None, on_prepare=prepare)
        key.start()
        self.addCleanup(key.stop)
        self.addCleanup(ready.set)
        self.assertTrue(entered.wait(2))
        for msg in (WM_SYSKEYDOWN, WM_SYSKEYUP, WM_SYSKEYDOWN):
            key._win32_event_filter(msg, Mock(vkCode=0xA5, flags=0))
        ready.set()
        self.assertTrue(dispatched.wait(2))
        self.assertEqual([False, True], held)
        key._win32_event_filter(WM_SYSKEYUP, Mock(vkCode=0xA5, flags=0))
        self.assertFalse(key.current_press_held())

    @patch("hotkey.keyboard.Listener")
    def test_dispatcher_prepares_before_first_press_and_again_after_release(self, _):
        log = []
        prepared, done = threading.Event(), threading.Event()
        def prepare():
            log.append(("prepare", threading.get_ident()))
            (prepared if len(log) == 1 else done).set()
        key = HoldHotkeyListener("alt_r", lambda: log.append(("start", threading.get_ident())),
                                 lambda: log.append(("stop", threading.get_ident())), on_prepare=prepare)
        key.start()
        self.addCleanup(key.stop)
        self.assertTrue(prepared.wait(2))
        key._win32_event_filter(WM_SYSKEYDOWN, Mock(vkCode=0xA5, flags=0))
        key._win32_event_filter(WM_SYSKEYUP, Mock(vkCode=0xA5, flags=0))
        self.assertTrue(done.wait(2))
        self.assertEqual([name for name, _ in log], ["prepare", "start", "stop", "prepare"])
        self.assertEqual({thread for _, thread in log}, {key._dispatch_thread.ident})
        self.assertNotEqual(log[0][1], threading.get_ident())


class CueTest(unittest.TestCase):
    def samples(self, blob):
        with wave.open(io.BytesIO(blob)) as f:
            self.assertEqual((1, 2, 48000), (f.getnchannels(), f.getsampwidth(), f.getframerate()))
            return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")

    def test_quiet_levels_edges_and_frequency(self):
        for freq in (880, 660):
            samples = self.samples(_cue_wav((freq,), 45, DEFAULT_CUE_VOLUME))
            self.assertEqual(2160, len(samples))
            self.assertEqual((0, 0), (samples[0], samples[-1]))
            self.assertLess(np.abs(samples[:40]).max(), 600)
            self.assertLess(np.abs(samples[-40:]).max(), 100)
            self.assertAlmostEqual(np.abs(samples).max() / 32767, DEFAULT_CUE_VOLUME, places=3)
            self.assertAlmostEqual(int(np.abs(np.fft.rfft(samples, n=48000)).argmax()), freq, delta=1)
            quiet = self.samples(_cue_wav((freq,), 45, DEFAULT_CUE_VOLUME / 2))
            self.assertLess(np.abs(quiet).max(), np.abs(samples).max() * .51)

    @patch("ui.winsound")
    def test_background_player_respects_mute_and_only_plays_memory_audio(self, sound):
        item = SoundFeedback()
        item.play_start()
        item.play_stop()
        item.update(enabled=True, volume=0)
        item.play_start()
        item.play_stop()
        item.update(enabled=False)
        item.play_start()
        item.play_stop()
        item.play_error()
        item.preview(.12)
        item.stop()
        item._worker.join(2)
        self.assertFalse(item._worker.is_alive())
        self.assertEqual(3, sound.PlaySound.call_count)
        sound.Beep.assert_not_called()
        first, last, preview = [self.samples(c.args[0]) for c in sound.PlaySound.call_args_list]
        self.assertFalse(np.array_equal(first, last))
        self.assertTrue(np.all(preview[2160:-2160] == 0))
        self.assertEqual(len(preview), len(first) + len(last) + 12000)

    def test_old_config_acquires_defaults_without_rewriting_it(self):
        cfg = Path(self.enterContext(tempfile.TemporaryDirectory())) / "config.yaml"
        old = "audio:\n  device: null\nsound_feedback:\n  enabled: true\n"
        cfg.write_text(old, encoding="utf-8")
        cm = ConfigManager(cfg)
        self.assertTrue(cm.data["audio"]["fast_start"])
        self.assertEqual(DEFAULT_CUE_VOLUME, cm.data["sound_feedback"]["volume"])
        self.assertEqual(old, cfg.read_text("utf-8"))
        cfg.write_text("sound_feedback:\n  volume: 230\n", encoding="utf-8")
        self.assertEqual(1, cm.load()["sound_feedback"]["volume"])
