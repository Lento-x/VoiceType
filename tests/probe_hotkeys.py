"""Offline check of the Windows filter in a specific EXE. No hooks or SendInput."""
import argparse
import ctypes
from pathlib import Path
import types
import sys

from PyInstaller.archive.readers import CArchiveReader
from pynput import keyboard
from pynput._util.win32 import SystemHook


def load_module(pyz, name):
    module = types.ModuleType(name)
    sys.modules[name] = module
    exec(pyz.extract(name), module.__dict__)
    return module


def replay(hotkey, injected):
    listener = hotkey.HoldHotkeyListener("f8", lambda: None, lambda: None)
    backend = keyboard.Listener(win32_event_filter=listener._win32_event_filter)
    listener._listener = backend
    suppressed = 0
    for msg in (hotkey.WM_KEYDOWN, hotkey.WM_KEYDOWN, hotkey.WM_KEYUP):
        data = backend._KBDLLHOOKSTRUCT()
        data.vkCode = 0x77
        data.flags = (0x10 if injected else 0) | (0x80 if msg == hotkey.WM_KEYUP else 0)
        data.dwExtraInfo = 0x1234 if injected else 0
        try:
            backend._convert(0, msg, ctypes.addressof(data))
        except SystemHook.SuppressException:
            suppressed += 1
    return list(listener._event_queue.queue), suppressed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path)
    parser.add_argument("--legacy", action="store_true", help="Verify the original v2.0.2 filter")
    args = parser.parse_args()
    pyz = CArchiveReader(str(args.exe)).open_embedded_archive("PYZ.pyz")
    if not args.legacy:
        load_module(pyz, "input_origin")
        load_module(pyz, "hotkey_keys")
    hotkey = load_module(pyz, "hotkey")
    expected = (["press", "release"], 3)
    for injected in (False, True):
        result = replay(hotkey, injected)
        print(f"Simulated F8, injected={injected}, events={result[0]}, suppressed={result[1]}")
        assert result == (([], 0) if args.legacy and injected else expected)
