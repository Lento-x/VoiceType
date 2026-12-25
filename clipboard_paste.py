"""Windows 剪贴板安全备份/恢复与 SendInput 无感 Ctrl+V 自动上屏模块。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import struct
import time

logger = logging.getLogger(__name__)

# Windows 剪贴板标准格式常量
CF_TEXT = 1
CF_OEMTEXT = 7
CF_DIB = 8
CF_UNICODETEXT = 13
CF_HDROP = 15
CF_DIBV5 = 17

# 仅备份可安全通过 GlobalLock 读取的 HGLOBAL 内存格式，跳过 GDI 句柄格式（如 CF_BITMAP）
_SAFE_STANDARD_FORMATS = {
    CF_TEXT,
    CF_OEMTEXT,
    CF_UNICODETEXT,
    CF_HDROP,
    CF_DIB,
    CF_DIBV5,
}
_SAFE_REGISTERED_FORMAT_NAMES = (
    "HTML Format",
    "Rich Text Format",
    "Preferred DropEffect",
    "UniformResourceLocatorW",
)

GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040
GHND = GMEM_MOVEABLE | GMEM_ZEROINIT

# SendInput 键盘事件常量
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
MAPVK_VK_TO_VSC = 0

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_V = 0x56

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUTUnion(ctypes.Union):
    # 必须包含全部三个成员，保证 64 位 Windows 上 sizeof(INPUT) == 40 字节
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wt.DWORD),
        ("union", _INPUTUnion),
    ]


# 初始化 Win32 API 函数签名（64 位指针安全）
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wt.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wt.BOOL
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.EnumClipboardFormats.argtypes = [wt.UINT]
user32.EnumClipboardFormats.restype = wt.UINT
user32.GetClipboardSequenceNumber.argtypes = []
user32.GetClipboardSequenceNumber.restype = wt.DWORD
user32.RegisterClipboardFormatW.argtypes = [wt.LPCWSTR]
user32.RegisterClipboardFormatW.restype = wt.UINT
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT
user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT

kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = wt.LPVOID
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalSize.argtypes = [wt.HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t


def _register_format(name: str) -> int:
    return int(user32.RegisterClipboardFormatW(name))


# Windows 11 剪贴板历史屏蔽标记格式
_CF_EXCLUDE_HISTORY = _register_format("CanIncludeInClipboardHistory")
_CF_EXCLUDE_MONITOR = _register_format("ExcludeClipboardContentFromMonitorProcessing")
_SAFE_REGISTERED_FORMATS = {_register_format(name) for name in _SAFE_REGISTERED_FORMAT_NAMES}


class _ClipboardContext:
    """带重试机制的 Win32 OpenClipboard 上下文管理器，避免其他软件瞬时占用导致失败。"""

    def __init__(self, retries: int = 12, delay: float = 0.02) -> None:
        self.retries = retries
        self.delay = delay
        self._opened = False

    def __enter__(self) -> "_ClipboardContext":
        for _ in range(self.retries):
            if user32.OpenClipboard(None):
                self._opened = True
                return self
            time.sleep(self.delay)
        err = ctypes.get_last_error()
        raise OSError(f"无法打开 Windows 剪贴板（可能被其他程序锁定），Win32 错误码={err}")

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._opened:
            user32.CloseClipboard()
            self._opened = False


def _alloc_and_copy(data: bytes) -> int:
    """分配 GMEM_MOVEABLE 全局内存并写入字节内容。"""
    hmem = kernel32.GlobalAlloc(GHND, len(data))
    if not hmem:
        raise MemoryError("GlobalAlloc 分配剪贴板内存失败")
    ptr = kernel32.GlobalLock(hmem)
    if not ptr:
        kernel32.GlobalFree(hmem)
        raise OSError("GlobalLock 锁定剪贴板内存失败")
    try:
        ctypes.memmove(ptr, data, len(data))
    finally:
        kernel32.GlobalUnlock(hmem)
    return hmem


def _set_format_bytes(fmt: int, data: bytes) -> bool:
    hmem = _alloc_and_copy(data)
    if not user32.SetClipboardData(fmt, hmem):
        kernel32.GlobalFree(hmem)
        return False
    # 成功交由系统接管后切勿释放 hmem
    return True


def backup_clipboard() -> dict[int, bytes]:
    """备份当前剪贴板中常见的文本、HTML、图片(DIB)及文件路径(HDROP)内容。"""
    snapshot: dict[int, bytes] = {}
    allowed_formats = _SAFE_STANDARD_FORMATS | _SAFE_REGISTERED_FORMATS
    with _ClipboardContext():
        fmt = 0
        while True:
            fmt = int(user32.EnumClipboardFormats(fmt))
            if fmt == 0:
                break
            if fmt not in allowed_formats:
                continue
            handle = user32.GetClipboardData(fmt)
            if not handle:
                continue
            size = int(kernel32.GlobalSize(handle))
            if size <= 0 or size > 32 * 1024 * 1024:
                # 跳过超大数据块（>32MB）以免阻塞语音输入体验
                continue
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                continue
            try:
                snapshot[fmt] = ctypes.string_at(ptr, size)
            finally:
                kernel32.GlobalUnlock(handle)
    return snapshot


def restore_clipboard(snapshot: dict[int, bytes]) -> None:
    """将之前备份的剪贴板内容完整写回。"""
    with _ClipboardContext():
        user32.EmptyClipboard()
        for fmt, raw in snapshot.items():
            try:
                _set_format_bytes(fmt, raw)
            except Exception as exc:
                logger.debug("恢复剪贴板格式 %d 失败: %s", fmt, exc)


def set_clipboard_text(text: str, exclude_from_history: bool = True) -> int:
    """将 UTF-16 Unicode 文本写入 Windows 剪贴板，并返回写入后的剪贴板序列号。"""
    utf16_bytes = text.encode("utf-16-le") + b"\x00\x00"
    with _ClipboardContext():
        user32.EmptyClipboard()
        if not _set_format_bytes(CF_UNICODETEXT, utf16_bytes):
            raise OSError(f"SetClipboardData(CF_UNICODETEXT) 失败，错误码={ctypes.get_last_error()}")
        if exclude_from_history:
            zero_dword = struct.pack("<I", 0)
            if _CF_EXCLUDE_HISTORY:
                _set_format_bytes(_CF_EXCLUDE_HISTORY, zero_dword)
            if _CF_EXCLUDE_MONITOR:
                _set_format_bytes(_CF_EXCLUDE_MONITOR, zero_dword)
    return int(user32.GetClipboardSequenceNumber())


def get_clipboard_text() -> str:
    """读取当前剪贴板中的纯文本（主要用于测试与诊断）。"""
    with _ClipboardContext():
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return ""
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)


def _make_key_input(vk: int, key_up: bool = False, extended: bool = False) -> INPUT:
    scan = int(user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC))
    flags = 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if key_up:
        flags |= KEYEVENTF_KEYUP
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.union.ki = KEYBDINPUT(
        wVk=vk,
        wScan=scan,
        dwFlags=flags,
        time=0,
        dwExtraInfo=0,
    )
    return inp


def _send_inputs(inputs: list[INPUT]) -> int:
    arr_type = INPUT * len(inputs)
    arr = arr_type(*inputs)
    return int(user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT)))


def _ensure_interfering_modifiers_released(timeout: float = 0.15) -> None:
    """确保 Alt / Shift / Win 修饰键已抬起，避免 Ctrl+V 变成 Ctrl+Alt+V。"""
    modifiers = (
        (VK_RMENU, True),
        (VK_LMENU, False),
        (VK_SHIFT, False),
        (VK_LSHIFT, False),
        (VK_RSHIFT, False),
        (VK_LWIN, True),
        (VK_RWIN, True),
    )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        still_down = [vk for vk, _ in modifiers if user32.GetAsyncKeyState(vk) & 0x8000]
        if not still_down:
            return
        time.sleep(0.015)

    # 若仍有修饰键处于逻辑按下状态，发送一次抬起事件兜底
    release_events = [
        _make_key_input(vk, key_up=True, extended=ext)
        for vk, ext in modifiers
        if user32.GetAsyncKeyState(vk) & 0x8000
    ]
    if release_events:
        _send_inputs(release_events)
        time.sleep(0.02)


def send_ctrl_v() -> None:
    """通过 Windows 原生 SendInput 模拟 Ctrl+V，在中文输入法开启时仍稳定粘贴不吞字。"""
    _ensure_interfering_modifiers_released()
    events = [
        _make_key_input(VK_CONTROL, key_up=False),
        _make_key_input(VK_V, key_up=False),
        _make_key_input(VK_V, key_up=True),
        _make_key_input(VK_CONTROL, key_up=True),
    ]
    sent = _send_inputs(events)
    if sent != len(events):
        err = ctypes.get_last_error()
        raise OSError(f"SendInput 模拟 Ctrl+V 失败 (sent={sent}/{len(events)}, err={err})")


def paste_text_safely(
    text: str,
    restore_delay: float = 0.3,
    exclude_from_history: bool = True,
) -> None:
    """备份剪贴板 -> 写入文本 -> 模拟 Ctrl+V -> 延迟恢复原剪贴板内容。"""
    if not text:
        return

    snapshot: dict[int, bytes] | None = None
    try:
        snapshot = backup_clipboard()
    except Exception as exc:
        logger.warning("备份原剪贴板失败（仍将继续粘贴文本）: %s", exc)

    seq_after_write = set_clipboard_text(text, exclude_from_history=exclude_from_history)
    # 留出极短间隔让剪贴板内容在目标进程中可见
    time.sleep(0.035)
    send_ctrl_v()

    if restore_delay > 0:
        time.sleep(restore_delay)

    if snapshot is not None:
        # 仅当用户在这 0.3 秒内没有手动执行新复制时才恢复原剪贴板
        current_seq = int(user32.GetClipboardSequenceNumber())
        if current_seq == seq_after_write:
            try:
                restore_clipboard(snapshot)
            except Exception as exc:
                logger.warning("恢复原剪贴板内容失败: %s", exc)
        else:
            logger.debug("检测到剪贴板在粘贴期间已被用户更新，跳过自动恢复")
