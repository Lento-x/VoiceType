"""Validate our one-file build and run the inert startup check on a separate desktop."""
from __future__ import annotations

import argparse
import ctypes as c
from ctypes import wintypes as wt
import marshal
from pathlib import Path
import re

from run_isolated import private_desktop

ROOT = Path(__file__).resolve().parents[1]


def verify_version(binary: Path):
    import pefile

    version = re.search(r'^APP_VERSION = "(\d+\.\d+\.\d+)"', (ROOT / "config.py").read_text("utf-8"), re.M)
    if not version:
        raise RuntimeError("Missing desktop application version")
    expected = version.group(1)
    android = (ROOT / "android/app/build.gradle.kts").read_text("utf-8")
    if not re.search(r'^\s*versionName\s*=\s*"' + re.escape(expected) + r'"', android, re.M):
        raise RuntimeError("Android and Windows versions differ")
    with pefile.PE(str(binary), fast_load=True) as pe:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]])
        info = pe.VS_FIXEDFILEINFO[0]
        numeric = (*map(int, expected.split(".")), 0)
        for name in ("FileVersion", "ProductVersion"):
            high = getattr(info, name + "MS")
            low = getattr(info, name + "LS")
            if (high >> 16, high & 65535, low >> 16, low & 65535) != numeric:
                raise RuntimeError(f"Incorrect {name} in executable")
        entries = [table.entries for group in pe.FileInfo for item in group
                   for table in getattr(item, "StringTable", [])]
        if not entries or any(e.get(field) != expected.encode() for e in entries
                              for field in (b"FileVersion", b"ProductVersion")):
            raise RuntimeError("Incorrect Windows version strings")
    print(f"Windows file, product and application versions match Android {expected}")


def verify_contents(binary: Path):
    from PyInstaller.archive.readers import CArchiveReader

    verify_version(binary)
    archive = CArchiveReader(str(binary))
    if b"--self-test" not in archive.extract("main"):
        raise RuntimeError("No self-test entry point. Refusing to launch a normal instance.")
    names = {n.casefold().replace("\\", "/") for n in archive.toc}
    forbidden = [n for n in names if n.endswith((".wav", ".env", ".key", ".log", "/config.yaml"))
                 or n == "config.yaml"]
    if forbidden:
        raise RuntimeError("User data in archive")
    for part in ("config.example.yaml", "certifi/cacert.pem", "portaudio64bit.dll", "_tkinter.pyd"):
        if not any(part in n for n in names):
            raise RuntimeError("Missing " + part)
    pyz = archive.open_embedded_archive("PYZ.pyz")
    required = {
        "config", "settings_ui", "settings_widgets", "context_reader", "hotkey", "clipboard_paste",
        "recorder", "ui", "comtypes", "pystray._win32", "pynput.keyboard._win32", "sounddevice",
        "transcriber.bailian", "transcriber.deepseek", "transcriber.gemini", "google.genai", "openai",
        "provider_catalog", "settings_providers", "settings_model_picker", "transcriber.compatible",
    }
    missing = required - pyz.toc.keys()
    if missing:
        raise RuntimeError(f"Missing modules {sorted(missing)}")
    if archive.extract("config.example.yaml") != (ROOT / "config.example.yaml").read_bytes():
        raise RuntimeError("Stale example configuration in executable")
    # Compare only this project's own modules, never third-party sources. Recompile
    # with the build interpreter so a stale incremental PyInstaller build fails.
    sources = [ROOT / f"{name}.py" for name in (
        "clipboard_paste", "config", "context_reader", "hotkey", "main", "provider_catalog",
        "recorder", "settings_model_picker", "settings_providers", "settings_ui", "settings_widgets",
        "startup", "ui", "input_origin", "hotkey_keys", "settings_hotkeys", "recordings", "recording_window",
    )]
    sources.extend(sorted((ROOT / "transcriber").glob("*.py")))
    for path in sources:
        module = ".".join(path.relative_to(ROOT).with_suffix("").parts).removesuffix(".__init__")
        actual = marshal.loads(archive.extract("main")) if module == "main" else pyz.extract(module)
        if not actual or compile(path.read_bytes(), actual.co_filename, "exec",
                                 dont_inherit=True, optimize=0) != actual:
            raise RuntimeError(f"Stale or missing code for {module}. Rebuild with the same Python version.")
    print(f"Archive verified, {len(required)} application modules and dependencies found")
    print(f"Bundled bytecode matches {len(sources)} local sources and the configuration template")


class StartupInfo(c.Structure):
    _fields_ = [
        ("cb", wt.DWORD), ("reserved", wt.LPWSTR), ("desktop", wt.LPWSTR), ("title", wt.LPWSTR),
        ("x", wt.DWORD), ("y", wt.DWORD), ("cx", wt.DWORD), ("cy", wt.DWORD),
        ("cols", wt.DWORD), ("rows", wt.DWORD), ("fill", wt.DWORD),
        ("flags", wt.DWORD), ("show", wt.WORD), ("reserved_size", wt.WORD), ("data", wt.LPVOID),
        ("input", wt.HANDLE), ("output", wt.HANDLE), ("error", wt.HANDLE),
    ]


class ProcessInfo(c.Structure):
    _fields_ = [("process", wt.HANDLE), ("thread", wt.HANDLE), ("pid", wt.DWORD), ("tid", wt.DWORD)]


def offline_check(binary: Path, desktop: int):
    user = c.WinDLL("user32", use_last_error=True)
    user.GetUserObjectInformationW.argtypes = (wt.HANDLE, c.c_int, wt.LPVOID, wt.DWORD, c.POINTER(wt.DWORD))
    name = c.create_unicode_buffer(256)
    if not user.GetUserObjectInformationW(desktop, 2, name, c.sizeof(name), None):
        raise c.WinError(c.get_last_error())
    if not name.value.startswith("VoiceType_"):
        raise RuntimeError("No private desktop")
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateProcessW.argtypes = (wt.LPCWSTR, wt.LPWSTR, wt.LPVOID, wt.LPVOID, wt.BOOL, wt.DWORD,
                                      wt.LPVOID, wt.LPCWSTR, c.POINTER(StartupInfo), c.POINTER(ProcessInfo))
    kernel.WaitForSingleObject.argtypes = (wt.HANDLE, wt.DWORD)
    kernel.GetExitCodeProcess.argtypes = (wt.HANDLE, c.POINTER(wt.DWORD))
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    startup = StartupInfo(cb=c.sizeof(StartupInfo), desktop=name.value, flags=1, show=0)
    proc = ProcessInfo()
    cmd = c.create_unicode_buffer(f'"{binary}" --self-test')
    if not kernel.CreateProcessW(str(binary), cmd, None, None, False, 0x08004000, None,
                                 str(binary.parent), c.byref(startup), c.byref(proc)):
        raise c.WinError(c.get_last_error())
    try:
        if kernel.WaitForSingleObject(proc.process, 60000) != 0:
            raise RuntimeError(f"Self-test timed out, private test PID {proc.pid}")
        code = wt.DWORD()
        if not kernel.GetExitCodeProcess(proc.process, c.byref(code)):
            raise c.WinError(c.get_last_error())
        if code.value:
            raise RuntimeError(f"Self-test failed ({code.value})")
        print("Isolated executable --self-test passed")
    finally:
        kernel.CloseHandle(proc.thread)
        kernel.CloseHandle(proc.process)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", type=Path, nargs="?", default=ROOT / "release" / "VoiceType.exe")
    parser.add_argument("--archive-only", action="store_true", help="Check the binary without starting it")
    args = parser.parse_args()
    exe = args.exe.resolve()
    verify_contents(exe)
    if not args.archive_only:
        handles = private_desktop()
        offline_check(exe, handles[1])
