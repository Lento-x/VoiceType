"""Run native Windows tests on a private, non-interactive desktop.

Use python tests/run_isolated.py from the repository. Neither Tk windows nor
clipboard probes should touch the desktop where the developer is working.
If the OS disallows a separate window station, skip the live clipboard test.
If desktop isolation fails, stop before even importing the application.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
from pathlib import Path
import sys


def private_desktop() -> tuple[int, int]:
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.CreateWindowStationW.argtypes = (wt.LPCWSTR, wt.DWORD, wt.DWORD, wt.LPVOID)
    user.CreateWindowStationW.restype = wt.HANDLE
    user.SetProcessWindowStation.argtypes = (wt.HANDLE,)
    user.SetProcessWindowStation.restype = wt.BOOL
    user.CreateDesktopW.argtypes = (wt.LPCWSTR, wt.LPCWSTR, wt.LPVOID, wt.DWORD, wt.DWORD, wt.LPVOID)
    user.CreateDesktopW.restype = wt.HANDLE
    user.SetThreadDesktop.argtypes = (wt.HANDLE,)
    user.SetThreadDesktop.restype = wt.BOOL
    user.GetProcessWindowStation.restype = wt.HANDLE
    initial = user.GetProcessWindowStation()
    # CWF_CREATE_ONLY prevents reuse of an existing station and its clipboard.
    station = user.CreateWindowStationW(f"VoiceTypeTests_{os.getpid()}", 1, 0x02000000, None)
    if not station:
        station = user.CreateWindowStationW(None, 1, 0x02000000, None)
    if station:
        user.GetUserObjectInformationW.argtypes = (wt.HANDLE, ctypes.c_int, wt.LPVOID,
                                                   wt.DWORD, ctypes.POINTER(wt.DWORD))
        flags = (wt.DWORD * 3)()
        if not user.GetUserObjectInformationW(station, 1, ctypes.byref(flags), ctypes.sizeof(flags), None) or flags[2] & 1:
            raise RuntimeError("Cannot verify non-interactive window station")
    if station and not user.SetProcessWindowStation(station):
        raise ctypes.WinError(ctypes.get_last_error(), "SetProcessWindowStation failed")
    if station and user.GetProcessWindowStation() == initial:
        raise RuntimeError("Window station has not changed")
    desktop = user.CreateDesktopW(f"VoiceType_{os.getpid()}", None, None, 0, 0x000F01FF, None)
    if not desktop or not user.SetThreadDesktop(desktop):
        raise ctypes.WinError(ctypes.get_last_error())
    os.environ["VT_TEST_DESKTOP"] = "private"
    # Handles stay open for the whole short-lived process.
    return station or 0, desktop


if __name__ == "__main__":
    handles = private_desktop()
    import gc
    import threading
    import unittest

    # Child threads normally bind to the process desktop on first use. Explicitly
    # attach to the test desktop before the UIA or animation probes run.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SetThreadDesktop.argtypes = (wt.HANDLE,)
    user32.SetThreadDesktop.restype = wt.BOOL
    thread_run = threading.Thread.run

    def isolated_run(self):
        if not user32.SetThreadDesktop(handles[1]):
            raise ctypes.WinError(ctypes.get_last_error())
        return thread_run(self)

    threading.Thread.run = isolated_run
    here = Path(__file__).resolve().parent
    sys.path.insert(0, str(here.parent))
    if handles[0]:
        import test_core
        test_core.TestWindowsPlatformSpecifics.private_clipboard = True
    tests = unittest.defaultTestLoader.discover(str(here))

    def cases(suite):
        for case in suite:
            if isinstance(case, unittest.TestSuite):
                yield from cases(case)
            else:
                yield case

    # Close all Tk windows before the COM/UIA probe initializes on this desktop.
    tests = unittest.TestSuite(sorted(cases(tests), key=lambda t: "live_uia" in t.id()))
    class DesktopResult(unittest.TextTestResult):
        def stopTest(self, test):
            super().stopTest(test)
            # Collect Tk interpreter cycles on the desktop thread before starting
            # any audio, network, COM or UIA threads in the next test.
            gc.collect()

    result = unittest.TextTestRunner(verbosity=2, resultclass=DesktopResult).run(tests)
    sys.exit(not result.wasSuccessful())
