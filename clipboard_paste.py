"""Windows 剪贴板安全备份/恢复与 SendInput 无感 Ctrl+V 自动上屏模块。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import os
from collections.abc import Callable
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
class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("flags", wt.DWORD),
        ("hwndActive", wt.HWND), ("hwndFocus", wt.HWND), ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND), ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND),
        ("rcCaret", wt.RECT),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetGUIThreadInfo.argtypes = [wt.DWORD, ctypes.POINTER(GUITHREADINFO)]
user32.GetGUIThreadInfo.restype = wt.BOOL
user32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyWindow.restype = wt.BOOL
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


# Win + V 和跨设备同步是两个独立的选项。Monitor 标记只要存在就会屏蔽两者。
_CF_HISTORY = _register_format("CanIncludeInClipboardHistory")
_CF_CLOUD = _register_format("CanUploadToCloudClipboard")
_CF_EXCLUDE_MONITOR = _register_format("ExcludeClipboardContentFromMonitorProcessing")
_CF_TRANSIENT = _register_format("VoiceType.TemporaryPaste")
_SAFE_REGISTERED_FORMATS = {_register_format(name) for name in _SAFE_REGISTERED_FORMAT_NAMES}
_POLICY_FORMATS = {_CF_HISTORY, _CF_CLOUD, _CF_EXCLUDE_MONITOR}
# 剪贴板服务在 CloseClipboard 之后异步读取。即使未发按键或恢复延迟设为零，
# 也给系统留出读取时间。此等待只发生在写入之后，不推迟自动粘贴。
_HISTORY_READ_WINDOW = 0.35


class _ClipboardContext:
    """带重试机制的 Win32 OpenClipboard 上下文管理器，避免其他软件瞬时占用导致失败。"""

    def __init__(self, retries: int = 12, delay: float = 0.02) -> None:
        self.retries = retries
        self.delay = delay
        self._opened = False

    def __enter__(self) -> "_ClipboardContext":
        # EmptyClipboard 后需要有效的所有者。仅消息窗口没有 Z 序、永不显示，不改变输入焦点。
        self._owner = user32.CreateWindowExW(0, "STATIC", "VoiceType", 0, 0, 0, 0, 0, -3, None, None, None)
        if not self._owner:
            raise ctypes.WinError(ctypes.get_last_error())
        for _ in range(self.retries):
            if user32.OpenClipboard(self._owner):
                self._opened = True
                return self
            time.sleep(self.delay)
        err = ctypes.get_last_error()
        user32.DestroyWindow(self._owner)
        raise OSError(f"无法打开 Windows 剪贴板（可能被其他程序锁定），Win32 错误码={err}")

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._opened:
            user32.CloseClipboard()
            self._opened = False
            user32.DestroyWindow(self._owner)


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


def _backup_open_clipboard(strict: bool = False) -> dict[int, bytes]:
    snapshot: dict[int, bytes] = {}
    allowed = _SAFE_STANDARD_FORMATS | _SAFE_REGISTERED_FORMATS | _POLICY_FORMATS
    fmt = 0
    has_contents = False
    while True:
        ctypes.set_last_error(0)
        fmt = int(user32.EnumClipboardFormats(fmt))
        if fmt == 0:
            if strict and ctypes.get_last_error():
                raise OSError("无法枚举剪贴板格式")
            break
        has_contents = True
        if fmt not in allowed:
            continue
        handle = user32.GetClipboardData(fmt)
        size = int(kernel32.GlobalSize(handle)) if handle else 0
        if not 0 < size <= 32 * 1024 * 1024:
            if strict and (size > 0 or fmt in (CF_UNICODETEXT, CF_HDROP)):
                raise OSError("现有剪贴板内容无法安全备份")
            continue
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            if strict:
                raise OSError("现有剪贴板内容无法读取")
            continue
        try:
            snapshot[fmt] = ctypes.string_at(ptr, size)
        finally:
            kernel32.GlobalUnlock(handle)
    if strict and has_contents and not snapshot.keys() - _POLICY_FORMATS:
        raise OSError("剪贴板只有不支持还原的格式")
    return snapshot


def backup_clipboard() -> dict[int, bytes]:
    """备份可安全还原的文本、富文本、图片及文件列表。"""
    with _ClipboardContext():
        return _backup_open_clipboard()


def _clear_open_clipboard() -> None:
    if not user32.EmptyClipboard():
        raise ctypes.WinError(ctypes.get_last_error())


def _restore_open_clipboard(snapshot: dict[int, bytes], *, skip_history: bool = False) -> None:
    _clear_open_clipboard()
    if skip_history and snapshot and _CF_EXCLUDE_MONITOR and _CF_EXCLUDE_MONITOR not in snapshot:
        # 恢复旧内容不应把它再推到转写记录前面，也不应触发跨设备上传。
        snapshot = {_CF_EXCLUDE_MONITOR: bytes(4), **snapshot}
    for fmt, raw in snapshot.items():
        try:
            if not _set_format_bytes(fmt, raw):
                logger.warning("无法恢复剪贴板格式 %d", fmt)
        except Exception:
            logger.warning("恢复剪贴板格式 %d 失败", fmt)


def restore_clipboard(snapshot: dict[int, bytes]) -> None:
    with _ClipboardContext():
        _restore_open_clipboard(snapshot)


def _write_open_clipboard(text: str, exclude_from_history: bool, token: bytes | None = None) -> None:
    utf16 = text.encode("utf-16-le") + b"\x00\x00"
    _clear_open_clipboard()
    # 先声明隐私和历史策略，避免标记失败时仍把转写暴露给剪贴板服务。
    if exclude_from_history:
        policy = ((_CF_HISTORY, 0), (_CF_EXCLUDE_MONITOR, 0))
    else:
        policy = ((_CF_HISTORY, 1), (_CF_CLOUD, 0))
    for fmt, value in policy:
        if not fmt or not _set_format_bytes(fmt, struct.pack("<I", value)):
            raise OSError("无法设置剪贴板历史选项")
    if token and (not _CF_TRANSIENT or not _set_format_bytes(_CF_TRANSIENT, token)):
        raise OSError("无法标记临时剪贴板内容")
    if not _set_format_bytes(CF_UNICODETEXT, utf16):
        raise OSError(f"无法写入剪贴板，错误码={ctypes.get_last_error()}")


def _owns_open_clipboard(token: bytes) -> bool:
    handle = user32.GetClipboardData(_CF_TRANSIENT)
    if not handle or kernel32.GlobalSize(handle) < len(token):
        return False
    ptr = kernel32.GlobalLock(handle)
    if not ptr:
        return False
    try:
        return ctypes.string_at(ptr, len(token)) == token
    finally:
        kernel32.GlobalUnlock(handle)


def set_clipboard_text(text: str, exclude_from_history: bool = True) -> int:
    """用户主动复制转写结果时使用。"""
    with _ClipboardContext():
        _write_open_clipboard(text, exclude_from_history)
    return int(user32.GetClipboardSequenceNumber())


def foreground_window() -> int:
    """不读取窗口内容。排除本程序自己的设置窗，避免采集或改写密钥。"""
    hwnd = int(user32.GetForegroundWindow() or 0)
    pid = wt.DWORD()
    if not hwnd or not user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)):
        return 0
    return 0 if pid.value == os.getpid() else hwnd


def focused_control(target: int) -> int:
    """仅取前台线程的原生焦点句柄，不查询控件文本，也不向前台进程发消息。"""
    if not target:
        return 0
    info = GUITHREADINFO()
    info.cbSize = ctypes.sizeof(info)
    if user32.GetGUIThreadInfo(0, ctypes.byref(info)) and info.hwndActive == target:
        return int(info.hwndFocus or 0)
    return 0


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


def _modifiers_released(timeout: float = 0.25) -> bool:
    """不合成用户的物理抬键事件，以免打断正在进行的其他快捷键。"""
    deadline = time.monotonic() + timeout
    while True:
        if not any(user32.GetAsyncKeyState(vk) & 0x8000
                   for vk in (VK_CONTROL, VK_MENU, VK_SHIFT, VK_LWIN, VK_RWIN)):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.015)


def send_ctrl_v() -> None:
    """仅在焦点、修饰键和临时剪贴板均已检查后调用。"""
    events = [
        _make_key_input(VK_CONTROL),
        _make_key_input(VK_V),
        _make_key_input(VK_V, key_up=True),
        _make_key_input(VK_CONTROL, key_up=True),
    ]
    sent = _send_inputs(events)
    if sent != len(events):
        err = ctypes.get_last_error()
        # 部分注入时只释放本次模拟操作已经按下的键。
        if sent:
            _send_inputs(events[2 if sent == 2 else 3:])
        raise OSError(f"SendInput 模拟 Ctrl+V 失败 (sent={sent}/{len(events)}, err={err})")


def paste_text_safely(
    text: str,
    restore_delay: float = 0.3,
    exclude_from_history: bool = True,
    *,
    target_hwnd: int | None = None,
    target_focus: int = 0,
    cancelled: Callable[[], bool] = lambda: False,
) -> bool:
    """返回是否发出粘贴。允许历史时，即使失去原目标也单独提交一次转写。"""
    if not text or cancelled():
        return False
    target = foreground_window() if target_hwnd is None else target_hwnd

    def can_paste() -> bool:
        return (bool(target) and not cancelled() and foreground_window() == target
                and (not target_focus or focused_control(target) == target_focus))

    # 一旦丢失目标，本次只允许写历史，即使随后切回原窗口也不补发按键。
    should_paste = can_paste() and _modifiers_released() and can_paste()
    if not should_paste and exclude_from_history:
        return False

    token = os.urandom(16)
    retries = 12 if exclude_from_history else 40
    with _ClipboardContext(retries=retries):
        snapshot = _backup_open_clipboard(strict=True)
        should_paste = should_paste and can_paste()
        if cancelled() or (not should_paste and exclude_from_history):
            return False
        try:
            _write_open_clipboard(text, exclude_from_history, token)
        except Exception:
            _restore_open_clipboard(snapshot, skip_history=not exclude_from_history)
            raise

    # 有些应用会在 CloseClipboard 后才公布合成格式。先记序号，再核对本次唯一标记。
    sequence = int(user32.GetClipboardSequenceNumber())
    published_at = time.monotonic()

    def unchanged() -> bool:
        return user32.GetClipboardSequenceNumber() == sequence and _owns_open_clipboard(token)

    try:
        if not should_paste:
            return False
        time.sleep(0.035)
        with _ClipboardContext():
            if not unchanged():
                return False
        if not _modifiers_released(0) or not can_paste() or user32.GetClipboardSequenceNumber() != sequence:
            return False
        send_ctrl_v()
        if restore_delay > 0:
            time.sleep(restore_delay)
        return True
    except OSError as exc:
        if exclude_from_history:
            raise
        # 剪贴板已经提交。粘贴按键被拒绝时也要提示 Win + V，不要重复写入。
        logger.warning("已请求加入剪贴板历史，自动粘贴失败 (%s)", type(exc).__name__)
        return False
    finally:
        try:
            if not exclude_from_history and user32.GetClipboardSequenceNumber() == sequence:
                remaining = _HISTORY_READ_WINDOW - (time.monotonic() - published_at)
                if remaining > 0:
                    time.sleep(remaining)
            # 在同一次 OpenClipboard 内完成检查和恢复，避免覆盖用户刚复制的新内容。
            with _ClipboardContext(retries=retries):
                if unchanged():
                    _restore_open_clipboard(snapshot, skip_history=not exclude_from_history)
        except Exception as exc:
            logger.warning("无法恢复原剪贴板内容: %s", exc)
