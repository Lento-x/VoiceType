"""Native hook lifecycle and simulated hook packets, only on a non-input desktop.

Run this standalone. Test packets travel as private WM_APP thread messages,
never as SendInput. There is no live keyboard, mouse, microphone or clipboard I/O.
"""
import argparse
import ctypes as ct
from ctypes import wintypes as wt
from pathlib import Path
import queue
import sys
import threading
import time
from unittest.mock import patch

from run_isolated import private_desktop


def until(predicate):
    for _ in range(400):
        if predicate():
            return
        time.sleep(.005)
    raise TimeoutError("Hook state did not settle")


def run(exe):
    station, desktop = private_desktop()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pynput._util import AbstractListener
    from pynput._util.win32 import SystemHook, MessageLoop
    if exe:
        from probe_hotkeys import CArchiveReader, load_module
        pyz = CArchiveReader(str(exe)).open_embedded_archive("PYZ.pyz")
        for name in ("input_origin", "hotkey_keys", "hotkey", "clipboard_paste"):
            load_module(pyz, name)
    import hotkey as hk
    import clipboard_paste as paste

    user = ct.WinDLL("user32", use_last_error=True)
    user.SetThreadDesktop.argtypes = [wt.HANDLE]
    user.SetThreadDesktop.restype = wt.BOOL
    real_run = AbstractListener.run
    real_loop = MessageLoop.__iter__
    packets, results, events = queue.Queue(), queue.Queue(), queue.Queue()
    test_message = 0x8000 + 23

    # pynput overrides Thread.run, so bind both listener threads explicitly.
    def private_run(listener):
        if not user.SetThreadDesktop(desktop):
            raise ct.WinError(ct.get_last_error())
        real_run(listener)

    def process_packets(loop):
        for message in real_loop(loop):
            if message.message != test_message:
                yield message
                continue
            msg, data = packets.get_nowait()
            result = SystemHook._handler(0, msg, ct.addressof(data))
            results.put(result)

    app = hk.HoldHotkeyListener("f8", lambda: events.put("down"), lambda: events.put("up"))

    def packet(listener, msg, data, block):
        until(lambda: getattr(SystemHook._HOOKS.get(listener.ident), "_hook", None))
        packets.put((msg, data))
        listener._message_loop.post(test_message, 0, 0)
        assert results.get(timeout=3) == int(block), (msg, block)

    def keyboard(vk, down, block=True, tag=0, injected=True):
        item = hk.keyboard.Listener._KBDLLHOOKSTRUCT()
        item.vkCode = vk
        item.flags = (0x10 if injected else 0) | (0 if down else 0x80)
        item.dwExtraInfo = tag
        packet(app._listener, hk.WM_KEYDOWN if down else hk.WM_KEYUP, item, block)

    def side(n, down, block):
        item = hk.mouse.Listener._MSLLHOOKSTRUCT()
        item.mouseData = n << 16
        packet(app._mouse_listener, hk.WM_XBUTTONDOWN if down else hk.WM_XBUTTONUP, item, block)

    def expect(edge):
        assert events.get(timeout=2) == edge

    # Stub only propagation of our synthetic events to the next application.
    with patch.object(AbstractListener, "run", private_run), patch.object(MessageLoop, "__iter__", process_packets), \
            patch.object(SystemHook, "_CallNextHookEx", return_value=0):
        try:
            app.start()
            assert app._mouse_listener is None
            keyboard(0x77, True)
            expect("down")
            for _ in range(10):
                time.sleep(.21)
                keyboard(0x77, True)
                assert app.current_press_held() and events.empty()
            keyboard(0x77, False)
            expect("up")
            print("Injected F8 packets, 2.1 s hold and repeat passed")
            for spec in ("ctrl", "v", "ctrl+v"):
                app.update_hotkey(spec)
                def send(inputs):
                    for item in inputs:
                        k = item.union.ki
                        keyboard(k.wVk, not k.dwFlags & 2, False, k.dwExtraInfo)
                    return len(inputs)
                with patch.object(paste, "_send_inputs", send):
                    paste.send_ctrl_v()
                assert not app._keys and not app._is_active and events.empty()
            print("Own Ctrl+V packets passed through without activation")
            for n in (1, 2):
                for block in (True, False):
                    app.update_hotkey("f9", mouse_hotkey=f"xbutton{n}", suppress_mouse_hotkey=block)
                    for down in (True, False):
                        side(3-n, down, False)
                        keyboard(0x77, down, False)
                    side(n, True, block)
                    expect("down")
                    keyboard(0x78, True, injected=False)
                    side(n, False, block)
                    assert app.current_press_held() and events.empty()
                    keyboard(0x78, False, injected=False)
                    expect("up")
                    app.update_hotkey("f8")
                    assert app._mouse_listener is None
            print("XBUTTON packets, passthrough, suppression and keyboard overlap passed")
            app.update_hotkey("f8", mouse_hotkey="xbutton2")
            side(2, True, True)
            expect("down")
            app.update_hotkey("f8")
            expect("up")
            side(2, False, True)
            until(lambda: app._mouse_listener is None and len(SystemHook._HOOKS) == 1)
            for _ in range(8):
                app.begin_capture(lambda: True, mouse=True)
                side(1, True, True)
                app.end_capture()
                side(1, False, True)
                until(lambda: app._mouse_listener is None and len(SystemHook._HOOKS) == 1)
            assert events.empty()
        finally:
            app.stop()
        assert not SystemHook._HOOKS and not app._dispatch_thread.is_alive()
    print("Real Windows WH_KEYBOARD_LL and WH_MOUSE_LL registration, message queues and teardown passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", nargs="?", type=Path)
    run(parser.parse_args().exe)
