"""Deterministic Windows filter tests, no desktop input or microphone."""
from __future__ import annotations

import ctypes
from itertools import permutations
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import clipboard_paste as paste
import hotkey as hk
from input_origin import VOICE_TYPE_INPUT
from hotkey_keys import KEY_VK_MAP, display_hotkey, normalize_hotkey, shortcut_warning


F8, F9 = 0x77, 0x78
CTRL, SHIFT, ALT = 0xA2, 0xA0, 0xA4


def key(listener, vk, down, injected=False, tag=0, flags=0):
    data = SimpleNamespace(vkCode=vk, flags=flags | (0x10 if injected else 0), dwExtraInfo=tag)
    listener._win32_event_filter(hk.WM_KEYDOWN if down else hk.WM_KEYUP, data)


def events(listener):
    return list(listener._event_queue.queue)


def make(spec="f8", **kw):
    listener = hk.HoldHotkeyListener(spec, Mock(), Mock(), **kw)
    listener._listener = Mock()
    return listener


class CaptureTest(unittest.TestCase):
    def test_roundtrip_display_names_and_legacy_aliases(self):
        for name in KEY_VK_MAP:
            self.assertEqual(normalize_hotkey(display_hotkey(name)), name)
        self.assertEqual(normalize_hotkey("F24 + 右 Alt + Ctrl"), "ctrl+alt_r+f24")
        self.assertEqual(normalize_hotkey("left_shift+right_ctrl+Numpad0"), "ctrl_r+shift_l+num0")
        self.assertEqual(normalize_hotkey("ralt"), "alt_r")
        self.assertEqual(normalize_hotkey("cmd"), "win")
        self.assertIn("保留", shortcut_warning("ctrl+alt+delete"))
        self.assertIn("常用", shortcut_warning("v"))
        self.assertFalse(shortcut_warning("F8"))
        for invalid in ("f25", "num10", "ctrl+right_ctrl", "leftclick", "ctrl + +"):
            with self.assertRaises(ValueError):
                normalize_hotkey(invalid)

    def test_one_chord_recorded_without_triggering_or_sticking(self):
        listener = make()
        listener.begin_capture(lambda: True)
        for vk in (CTRL, SHIFT, F8, F8):
            key(listener, vk, True)
        self.assertEqual(listener.capture_preview(), ("ctrl+shift+f8", False, ""))
        for vk in (SHIFT, F8, CTRL):
            key(listener, vk, False)
        self.assertEqual(listener.capture_preview(True), ("ctrl_l+shift_l+f8", True, ""))
        self.assertEqual(listener.capture_preview(), ("ctrl+shift+f8", True, ""))
        self.assertFalse(events(listener))
        listener.end_capture()
        for down in (True, False):
            key(listener, F8, down)
        self.assertEqual(events(listener), ["press", "release"])

    def test_side_and_keypad_capture(self):
        for vk, flags, expected in [(0xA5, 0, "alt_r"), (0x0D, 1, "num_enter"),
                                    (0x0D, 0, "enter"), (0x87, 0, "f24"), (0x69, 0, "num9")]:
            listener = make(expected)
            listener.begin_capture(lambda: True)
            for down in (True, False):
                key(listener, vk, down, True, flags=flags)
            self.assertEqual(listener.capture_preview(), (expected, True, ""))
            listener.end_capture()
            for down in (True, False):
                key(listener, vk, down, True, flags=flags)
            self.assertEqual(events(listener), ["press", "release"])

    def test_cancel_while_held_or_focus_lost(self):
        listener = make()
        listener.begin_capture(lambda: True)
        key(listener, F8, True)
        listener.end_capture()
        key(listener, F8, True)
        key(listener, F8, False)
        self.assertFalse(events(listener))
        self.assertFalse(listener._retired)
        listener.begin_capture(lambda: False)
        key(listener, F8, True)
        self.assertIsNone(listener.capture_preview())
        self.assertFalse(listener._retired)
        listener.begin_capture(lambda: True)
        key(listener, 0x1B, True)
        key(listener, 0x1B, False)
        self.assertIsNone(listener.capture_preview())
        listener.end_capture()
        key(listener, F8, True)
        with self.assertRaises(RuntimeError):
            listener.begin_capture(lambda: True)
        key(listener, F8, False)
        self.assertEqual(events(listener), ["press", "release"])


class KeyboardInputTest(unittest.TestCase):
    def test_held_repeat_and_unrelated_events(self):
        for injected in (False, True):
            listener = make()
            key(listener, F9, True, injected)
            for _ in range(12):
                key(listener, F8, True, injected)
            key(listener, F9, False, injected)
            self.assertEqual(events(listener), ["press"])
            key(listener, F8, False, injected)
            self.assertEqual(events(listener), ["press", "release"])
            self.assertEqual(listener._listener.suppress_event.call_count, 13)
            self.assertFalse(listener._keys)

    def test_physical_and_injected_same_vk_have_independent_releases(self):
        for source in (False, True):
            listener = make()
            key(listener, F8, True)
            key(listener, F8, True, True)
            key(listener, F8, False, source)
            self.assertEqual(events(listener), ["press"])
            key(listener, F8, False, not source)
            self.assertEqual(events(listener), ["press", "release"])

    def test_injection_switch_and_hot_update(self):
        listener = make()
        key(listener, F8, True, True)
        listener.update_hotkey("f9")
        key(listener, F8, False, True)
        key(listener, F8, True, True)
        key(listener, F8, False, True)
        key(listener, F9, True, True)
        listener.update_hotkey("f9", allow_injected_hotkey=False)
        key(listener, F9, False, True)
        key(listener, F9, True, True)
        key(listener, F9, False, True)
        self.assertEqual(events(listener), ["press", "release"] * 2)
        self.assertEqual(listener._listener.suppress_event.call_count, 4)
        self.assertFalse(listener._retired)

    def test_mixed_combos_and_key_orders(self):
        for keys in ((CTRL, SHIFT, F8), (0xA3, 0xA1, F8)):
            for downs in permutations(keys):
                for ups in permutations(keys):
                    listener = make("ctrl+shift+f8")
                    for down, order in ((True, downs), (False, ups)):
                        for vk in order:
                            key(listener, vk, down, vk != SHIFT)
                    self.assertEqual(events(listener), ["press", "release"])
                    listener._listener.suppress_event.assert_not_called()

    def test_real_ctrl_v_builder_and_partial_cleanup_have_own_tag(self):
        self.assertEqual(ctypes.sizeof(paste.ULONG_PTR), ctypes.sizeof(ctypes.c_void_p))
        self.assertEqual(ctypes.sizeof(paste.INPUT), 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28)
        for spec in ("ctrl", "v", "ctrl+v"):
            for count in range(5):
                listener = make(spec)
                sent = []

                def replay(inputs):
                    size = count if len(inputs) == 4 else len(inputs)
                    for item in inputs:
                        k = item.union.ki
                        self.assertEqual(k.dwExtraInfo, VOICE_TYPE_INPUT)
                        down = not (k.dwFlags & paste.KEYEVENTF_KEYUP)
                        key(listener, k.wVk, down, True, k.dwExtraInfo)
                        sent.append((k.wVk, down))
                    return size

                with patch.object(paste, "_send_inputs", replay):
                    if count == 4:
                        paste.send_ctrl_v()
                    else:
                        with self.assertRaises(OSError):
                            paste.send_ctrl_v()
                self.assertEqual(len(sent), [4, 5, 6, 5, 4][count])
                self.assertEqual(events(listener), [])
                self.assertFalse(listener._keys)
                listener._listener.suppress_event.assert_not_called()
                for down in (True, False):
                    for vk in (CTRL, 0x56):
                        key(listener, vk, down, True)
                self.assertEqual(events(listener), ["press", "release"])

    def test_own_release_does_not_disturb_real_press(self):
        listener = make("v")
        key(listener, 0x56, True)
        key(listener, 0x56, False, True, VOICE_TYPE_INPUT)
        self.assertTrue(listener._is_active)
        key(listener, 0x56, False)
        self.assertEqual(events(listener), ["press", "release"])
