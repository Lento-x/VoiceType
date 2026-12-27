"""Windows 极简黑曜石悬浮状态胶囊（纯原生 Win32 WS_POPUP 分层窗口 + WS_EX_NOACTIVATE 绝不抢焦点）、轻提示音与系统托盘。"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import io
import logging
import math
import os
import queue
import threading
import time
import tkinter as tk
import wave
from pathlib import Path
from typing import Callable

import numpy as np
import pystray
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from config import APP_VERSION, DEFAULT_CUE_VOLUME

try:
    import winsound
except ImportError:  # pragma: no cover
    winsound = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

# Win32 窗口样式与分层窗口常量
GWL_EXSTYLE = -20
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4

HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040

GA_ROOT = 2
SPI_GETWORKAREA = 0x0030

AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
ULW_ALPHA = 0x00000002
BI_RGB = 0
DIB_RGB_COLORS = 0

_LONG_PTR = ctypes.c_ssize_t


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wt.LONG), ("cy", wt.LONG)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", wt.BYTE),
        ("BlendFlags", wt.BYTE),
        ("SourceConstantAlpha", wt.BYTE),
        ("AlphaFormat", wt.BYTE),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wt.DWORD * 3),
    ]


user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

user32.CreateWindowExW.argtypes = [
    wt.DWORD,
    wt.LPCWSTR,
    wt.LPCWSTR,
    wt.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wt.HWND,
    wt.HMENU,
    wt.HINSTANCE,
    wt.LPVOID,
]
user32.CreateWindowExW.restype = wt.HWND
user32.DestroyWindow.argtypes = [wt.HWND]
user32.DestroyWindow.restype = wt.BOOL
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.SetWindowPos.argtypes = [
    wt.HWND,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wt.UINT,
]
user32.SetWindowPos.restype = wt.BOOL
user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_void_p, wt.UINT]
user32.SystemParametersInfoW.restype = wt.BOOL
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.UpdateLayeredWindow.argtypes = [
    wt.HWND,
    wt.HDC,
    ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE),
    wt.HDC,
    ctypes.POINTER(POINT),
    wt.DWORD,
    ctypes.POINTER(BLENDFUNCTION),
    wt.DWORD,
]
user32.UpdateLayeredWindow.restype = wt.BOOL

gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.CreateDIBSection.argtypes = [
    wt.HDC,
    ctypes.POINTER(BITMAPINFO),
    wt.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wt.HANDLE,
    wt.DWORD,
]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL

if ctypes.sizeof(ctypes.c_void_p) == 8:
    _get_window_long = user32.GetWindowLongPtrW
    _set_window_long = user32.SetWindowLongPtrW
else:
    _get_window_long = user32.GetWindowLongW
    _set_window_long = user32.SetWindowLongW

_get_window_long.argtypes = [wt.HWND, ctypes.c_int]
_get_window_long.restype = _LONG_PTR
_set_window_long.argtypes = [wt.HWND, ctypes.c_int, _LONG_PTR]
_set_window_long.restype = _LONG_PTR

PROVIDER_LABELS = {
    "bailian": "阿里云百炼",
    "gemini": "Google Gemini",
    "deepseek": "DeepSeek",
}

MODE_LABELS = {
    "smart": "智能润色",
    "verbatim": "忠实逐字",
}


def enable_dpi_awareness() -> None:
    """启用 Windows Per-Monitor V2 DPI 感知，确保高分屏坐标与文字清晰锐利。"""
    try:
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wt.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        shcore = ctypes.WinDLL("shcore")
        shcore.SetProcessDpiAwareness(1)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def get_system_dpi_scale() -> float:
    """读取主屏 DPI 缩放倍率（1.0 / 1.25 / 1.5 / 2.0），保证高分屏下胶囊视觉尺寸一致。"""
    try:
        user32.GetDpiForSystem.argtypes = []
        user32.GetDpiForSystem.restype = wt.UINT
        dpi = int(user32.GetDpiForSystem())
        if dpi >= 96:
            return max(1.0, min(2.25, dpi / 96.0))
    except Exception:
        pass
    return 1.0


def get_work_area() -> tuple[int, int, int, int]:
    """获取主显示器除去任务栏之外的工作区 (left, top, right, bottom)。"""
    rect = wt.RECT()
    if user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return rect.left, rect.top, rect.right, rect.bottom
    return 0, 0, 1920, 1040


def apply_noactivate_topmost_style(hwnd: int, click_through: bool = True, layered: bool = True) -> int:
    """通过 Windows API 设置 WS_EX_NOACTIVATE、置顶、分层透明与鼠标穿透样式，确保绝不抢走光标焦点。"""
    root_hwnd = int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
    ex_style = int(_get_window_long(root_hwnd, GWL_EXSTYLE))
    new_style = ex_style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
    if click_through:
        new_style |= WS_EX_TRANSPARENT
    if layered:
        new_style |= WS_EX_LAYERED
    _set_window_long(root_hwnd, GWL_EXSTYLE, new_style)
    user32.SetWindowPos(
        root_hwnd,
        HWND_TOPMOST,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )
    return root_hwnd


def _load_windows_font(size_px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """加载 Windows 原生微软雅黑字体，保证 2× 超采样抗锯齿中文渲染效果。"""
    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        ["msyhbd.ttc", "msyh.ttc", "simhei.ttf", "segoeuib.ttf", "segoeui.ttf"]
        if bold
        else ["msyh.ttc", "msyhl.ttc", "simhei.ttf", "segoeui.ttf"]
    )
    for name in candidates:
        fp = windir / name
        if fp.exists():
            try:
                return ImageFont.truetype(str(fp), size=size_px)
            except Exception:
                continue
    return ImageFont.load_default()


def _update_layered_rgba(hwnd: int, img: Image.Image, x: int, y: int, global_alpha: int = 255) -> bool:
    """将 PIL RGBA 图像以预乘 BGRA 方式提交到纯原生 Win32 分层窗口（真每像素透明 + 柔和阴影）。"""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    arr = np.asarray(rgba, dtype=np.uint16)
    alpha = arr[..., 3:4]
    rgb_premul = (arr[..., :3] * alpha + 127) // 255
    bgra = np.concatenate((rgb_premul[..., ::-1], alpha), axis=-1).astype(np.uint8)
    raw_bytes = bgra.tobytes()

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = w
    bmi.bmiHeader.biHeight = -h  # 自顶向下 32-bit DIB
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    screen_dc = user32.GetDC(0)
    if not screen_dc:
        return False
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    if not mem_dc:
        user32.ReleaseDC(0, screen_dc)
        return False

    bits_ptr = ctypes.c_void_p()
    hbitmap = gdi32.CreateDIBSection(
        mem_dc,
        ctypes.byref(bmi),
        DIB_RGB_COLORS,
        ctypes.byref(bits_ptr),
        None,
        0,
    )
    if not hbitmap or not bits_ptr.value:
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(0, screen_dc)
        return False

    old_obj = gdi32.SelectObject(mem_dc, hbitmap)
    try:
        ctypes.memmove(bits_ptr.value, raw_bytes, len(raw_bytes))
        pt_dst = POINT(int(x), int(y))
        pt_src = POINT(0, 0)
        sz = SIZE(w, h)
        blend = BLENDFUNCTION(
            BlendOp=AC_SRC_OVER,
            BlendFlags=0,
            SourceConstantAlpha=max(0, min(255, int(global_alpha))),
            AlphaFormat=AC_SRC_ALPHA,
        )
        return bool(
            user32.UpdateLayeredWindow(
                hwnd,
                screen_dc,
                ctypes.byref(pt_dst),
                ctypes.byref(sz),
                mem_dc,
                ctypes.byref(pt_src),
                0,
                ctypes.byref(blend),
                ULW_ALPHA,
            )
        )
    finally:
        gdi32.SelectObject(mem_dc, old_obj)
        gdi32.DeleteObject(hbitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(0, screen_dc)


def _cue_wav(frequencies: tuple[int, ...], duration_ms: int, volume: float) -> bytes:
    """短正弦提示音，首尾平滑到零。试听时在两声之间留出空隙。"""
    rate = 48000
    count = round(rate * max(15, min(500, duration_ms)) / 1000)
    attack, release = min(count // 3, 240), min(count // 2, 864)
    envelope = np.ones(count)
    envelope[:attack] = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, attack))
    envelope[-release:] = 0.5 + 0.5 * np.cos(np.linspace(0, np.pi, release))
    envelope *= 32767 * max(0.0, min(1.0, volume))
    phase = np.arange(count) * (2 * np.pi / rate)
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for i, freq in enumerate(frequencies):
            if i:
                wav.writeframesraw(bytes(rate // 4 * 2))
            samples = np.sin(phase * max(37, min(20000, freq))) * envelope
            wav.writeframesraw(np.rint(samples).astype("<i2").tobytes())
    return data.getvalue()


class SoundFeedback:
    """基于 Windows 原生 winsound 的异步轻提示音播放器（永不阻塞主流程）。"""

    def __init__(
        self,
        enabled: bool = True,
        start_freq: int = 880,
        stop_freq: int = 660,
        error_freq: int = 400,
        duration_ms: int = 45,
        volume: float = DEFAULT_CUE_VOLUME,
    ) -> None:
        self.update(enabled, start_freq, stop_freq, error_freq, duration_ms, volume)
        self._queue: queue.Queue[bytes | tuple[int, int] | None] = queue.Queue()
        self._worker = threading.Thread(target=self._loop, name="SoundFeedback", daemon=True)
        self._worker.start()

    def update(
        self,
        enabled: bool,
        start_freq: int = 880,
        stop_freq: int = 660,
        error_freq: int = 400,
        duration_ms: int = 45,
        volume: float = DEFAULT_CUE_VOLUME,
    ) -> None:
        self.enabled = bool(enabled)
        self.start_freq = int(start_freq)
        self.stop_freq = int(stop_freq)
        self.error_freq = int(error_freq)
        self.duration_ms = int(duration_ms)
        self.volume = max(0.0, min(1.0, volume))
        # Render once, never on the hotkey/recording path.
        self._start = _cue_wav((self.start_freq,), self.duration_ms, self.volume)
        self._stop = _cue_wav((self.stop_freq,), self.duration_ms, self.volume)

    def play_start(self) -> None:
        if self.enabled and self.volume:
            self._queue.put(self._start)

    def play_stop(self) -> None:
        if self.enabled and self.volume:
            self._queue.put(self._stop)

    def preview(self, volume: float) -> None:
        if volume > 0:
            self._queue.put(_cue_wav((self.start_freq, self.stop_freq), self.duration_ms, volume))

    def play_error(self) -> None:
        if self.enabled:
            self._queue.put((self.error_freq, min(120, self.duration_ms * 2)))

    def stop(self) -> None:
        self._queue.put(None)

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                break
            if winsound is None:
                continue
            try:
                if isinstance(item, bytes):
                    winsound.PlaySound(item, winsound.SND_MEMORY | winsound.SND_NODEFAULT)
                    continue
                freq, duration = item
                safe_freq = max(37, min(32767, int(freq)))
                safe_dur = max(15, min(500, int(duration)))
                winsound.Beep(safe_freq, safe_dur)
            except Exception:
                pass


class StatusCapsule:
    """极简纯黑曜石悬浮状态胶囊。

    采用纯原生 Win32 `WS_POPUP | WS_EX_LAYERED | WS_EX_NOACTIVATE` 分层窗口，彻底绕开
    Tkinter 子窗口灰底覆盖问题，实现真正的每像素抗锯齿透明、克制投影与零焦点抢占。
    """

    _SUPERSAMPLE = 2

    def __init__(
        self,
        position: str = "bottom_center",
        opacity: float = 0.94,
        show_waveform: bool = True,
        margin_x: int = 24,
        margin_y: int = 24,
    ) -> None:
        self.position = position
        self.opacity = max(0.35, min(1.0, float(opacity)))
        self.show_waveform = bool(show_waveform)
        self.margin_x = int(margin_x)
        self.margin_y = int(margin_y)

        # 按当前显示器 DPI 自适应缩放逻辑像素，确保 1080p / 2K / 4K 比例克制精致
        self._dpi = get_system_dpi_scale()
        self._pad_x = self._dp(14)
        self._pad_top = self._dp(8)
        self._pad_bottom = self._dp(16)
        self._pill_h = self._dp(44)

        self._cmd_queue: queue.Queue[tuple[str, dict]] = queue.Queue()
        self._state: str = "hidden"  # hidden | listening | transcribing | success | error
        self._visible: bool = False
        self._fading_out: bool = False
        self._fade: float = 0.0
        self._label_text: str = ""
        self._sub_text: str = ""
        self._audio_level: float = 0.0
        self._smoothed_bars: list[float] = [0.16] * 5
        self._anim_phase: float = 0.0
        self._hide_after_id: str | None = None
        self._listening_since = 0.0
        self._preview_saved: tuple[str, float, bool] | None = None

        self._pill_w: int = self._dp(160)
        self._win_w: int = self._pill_w + self._pad_x * 2
        self._win_h: int = self._pill_h + self._pad_top + self._pad_bottom
        self._pos_x: int = 0
        self._pos_y: int = 0

        s = self._SUPERSAMPLE
        self._font_title = _load_windows_font(int(round(14 * self._dpi * s)), bold=False)
        self._font_tag = _load_windows_font(int(round(12 * self._dpi * s)), bold=False)
        self._base_cache: dict[tuple[int, int], Image.Image] = {}

        # 主线程隐藏 Tk root（承接事件循环与设置窗口）
        self._root = tk.Tk()
        self._root.withdraw()

        # 纯原生 Win32 分层弹出窗口（无任何 Tk 子控件遮挡，绝无灰色底块）
        ex_style = WS_EX_LAYERED | WS_EX_NOACTIVATE | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT
        self._hwnd = int(
            user32.CreateWindowExW(
                ex_style,
                "Static",
                "",
                WS_POPUP,
                -10000,
                -10000,
                self._win_w,
                self._win_h,
                None,
                None,
                None,
                None,
            )
            or 0
        )
        if self._hwnd:
            user32.ShowWindow(self._hwnd, SW_HIDE)

    def _dp(self, val: float) -> int:
        return max(1, int(round(val * self._dpi)))

    # ---- 线程安全的外部控制接口 ----

    @property
    def root(self) -> tk.Tk:
        return self._root

    def run_on_main_thread(self, callback: Callable[[], None]) -> None:
        self._cmd_queue.put(("call", {"fn": callback}))

    def show_listening(self, text: str = "正在聆听", sub_text: str = "") -> None:
        self._cmd_queue.put(
            ("show", {"state": "listening", "text": text, "sub_text": sub_text, "auto_hide_ms": 0})
        )

    def update_sub_text(self, sub_text: str) -> None:
        self._cmd_queue.put(("sub_text", {"sub_text": sub_text}))

    def update_level(self, level: float) -> None:
        self._cmd_queue.put(("level", {"level": max(0.0, min(1.0, float(level)))}))

    def show_transcribing(self, text: str = "正在转写", sub_text: str = "") -> None:
        self._cmd_queue.put(
            ("show", {"state": "transcribing", "text": text, "sub_text": sub_text, "auto_hide_ms": 0})
        )

    def show_success(self, text: str = "已上屏", sub_text: str = "", auto_hide_ms: int = 700) -> None:
        self._cmd_queue.put(
            ("show", {"state": "success", "text": text, "sub_text": sub_text, "auto_hide_ms": auto_hide_ms})
        )

    def show_error(self, text: str = "转写失败", sub_text: str = "", auto_hide_ms: int = 2200) -> None:
        self._cmd_queue.put(
            ("show", {"state": "error", "text": text, "sub_text": sub_text, "auto_hide_ms": auto_hide_ms})
        )

    def hide(self) -> None:
        self._cmd_queue.put(("hide", {}))

    def preview_demo(self, position=None, opacity=None, show_waveform=None) -> None:
        """使用当前草稿预览。真实录音或转写总是优先，预览不创建工作线程。"""
        self._cmd_queue.put(("preview", dict(position=position, opacity=opacity, show_waveform=show_waveform)))

    def _end_preview(self):
        if self._preview_saved is not None:
            self.position, self.opacity, self.show_waveform = self._preview_saved
            self._preview_saved = None

    def _elapsed(self):
        seconds = max(0, int(time.monotonic() - self._listening_since))
        return f"{seconds // 60}:{seconds % 60:02d}"

    def update_appearance(
        self,
        position: str,
        opacity: float,
        show_waveform: bool,
        margin_x: int,
        margin_y: int,
    ) -> None:
        self._cmd_queue.put(
            (
                "config",
                {
                    "position": position,
                    "opacity": opacity,
                    "show_waveform": show_waveform,
                    "margin_x": margin_x,
                    "margin_y": margin_y,
                },
            )
        )

    def stop(self) -> None:
        self._cmd_queue.put(("quit", {}))

    def run(self) -> None:
        """在主线程启动 Tkinter 事件循环。"""
        self._root.after(30, self._tick)
        self._root.mainloop()

    # ---- 极简黑曜石胶囊渲染 ----

    def _compute_geometry(self, pill_w: int) -> tuple[int, int, int, int]:
        win_w = pill_w + self._pad_x * 2
        win_h = self._pill_h + self._pad_top + self._pad_bottom
        left, top, right, bottom = get_work_area()
        mx = self._dp(self.margin_x)
        my = self._dp(self.margin_y)
        pos = (self.position or "bottom_center").lower()
        if pos == "bottom_right":
            x = right - pill_w - mx - self._pad_x
            y = bottom - self._pill_h - my - self._pad_top
        elif pos == "top_center":
            x = left + (right - left - win_w) // 2
            y = top + my - self._pad_top
        elif pos == "top_right":
            x = right - pill_w - mx - self._pad_x
            y = top + my - self._pad_top
        else:  # bottom_center (默认)
            x = left + (right - left - win_w) // 2
            y = bottom - self._pill_h - my - self._pad_top
        return int(x), int(y), int(win_w), int(win_h)

    def _estimate_pill_width(self, title: str, tag: str, state: str) -> int:
        s = self._SUPERSAMPLE
        dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        tb = dummy.textbbox((0, 0), title or "", font=self._font_title)
        text_w = (tb[2] - tb[0]) / s
        if state == "listening":
            text_w += dummy.textlength("   88:88", font=self._font_tag) / s
        if tag:
            gb = dummy.textbbox((0, 0), f" · {tag}", font=self._font_tag)
            text_w += (gb[2] - gb[0]) / s
        left_pad = self._dp(34)
        right_pad = self._dp(54) if (state == "listening" and self.show_waveform) else self._dp(18)
        return int(max(self._dp(92), min(self._dp(360), left_pad + text_w + right_pad)))

    def _get_or_build_base_layer(self, win_w: int, win_h: int) -> Image.Image:
        """构建并缓存 2× 超采样的极简哑光黑曜石胶囊底座（中性柔影 + 极细白描边，无任何彩色光斑）。"""
        key = (win_w, win_h)
        cached = self._base_cache.get(key)
        if cached is not None:
            return cached

        s = self._SUPERSAMPLE
        W, H = win_w * s, win_h * s
        px = self._pad_x * s
        pt = self._pad_top * s
        pill_w = (win_w - self._pad_x * 2) * s
        pill_h = self._pill_h * s
        radius = pill_h // 2

        canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))

        # 1. 克制的柔和中性投影
        shadow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(shadow).rounded_rectangle(
            (px, pt + self._dp(4) * s, px + pill_w, pt + pill_h + self._dp(4) * s),
            radius=radius,
            fill=(0, 0, 0, 92),
        )
        shadow = shadow.filter(ImageFilter.GaussianBlur(radius=self._dp(6) * s))
        canvas.alpha_composite(shadow)

        # 2. 纯净哑光黑曜石主体（极克制的暗灰微渐变）
        grad = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
        gd = ImageDraw.Draw(grad)
        for row in range(pill_h):
            t = row / max(1, pill_h - 1)
            v = int(26 - 10 * t)
            gd.line((0, row, pill_w, row), fill=(v, v + 8, v + 11, 248))

        mask = Image.new("L", (pill_w, pill_h), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, pill_w - 1, pill_h - 1), radius=radius, fill=255)
        pill = Image.new("RGBA", (pill_w, pill_h), (0, 0, 0, 0))
        pill.paste(grad, (0, 0), mask)

        # 3. 1px 极细中性玻璃白描边（高级克制感）
        ImageDraw.Draw(pill).rounded_rectangle(
            (1, 1, pill_w - 2, pill_h - 2),
            radius=max(2, radius - 1),
            outline=(255, 255, 255, 38),
            width=max(1, s),
        )

        canvas.alpha_composite(pill, dest=(px, pt))

        if len(self._base_cache) > 12:
            self._base_cache.clear()
        self._base_cache[key] = canvas
        return canvas

    def _compose_frame_image(self) -> Image.Image:
        """在哑光底座上绘制状态徽标、计时、文字与圆角声波，再 2× LANCZOS 下采样。"""
        s = self._SUPERSAMPLE
        base = self._get_or_build_base_layer(self._win_w, self._win_h)
        frame = base.copy()
        draw = ImageDraw.Draw(frame)

        px = self._pad_x * s
        pt = self._pad_top * s
        pill_w = (self._win_w - self._pad_x * 2) * s
        pill_h = self._pill_h * s
        cy = pt + pill_h // 2

        # ---- 1. 左侧极简状态标识 ----
        icon_cx = px + self._dp(19) * s
        if self._state == "listening":
            # 录音提示点
            pulse = 0.72 + 0.28 * math.sin(self._anim_phase * 2.4)
            r = self._dp(4.0) * s
            draw.ellipse(
                (icon_cx - r, cy - r, icon_cx + r, cy + r),
                fill=(255, 112, 77, int(255 * pulse)),
            )

        elif self._state == "transcribing":
            # 极简银白细旋转环
            r = self._dp(6.2) * s
            bbox = (icon_cx - r, cy - r, icon_cx + r, cy + r)
            stroke = max(2, int(round(1.7 * self._dpi * s)))
            draw.ellipse(bbox, outline=(255, 255, 255, 32), width=stroke)
            start_deg = (self._anim_phase * 150.0) % 360.0
            draw.arc(bbox, start=start_deg, end=start_deg + 100.0, fill=(244, 244, 245, 245), width=stroke)

        elif self._state == "success":
            # 干净的翡翠绿细对勾（无厚重色块底）
            u = self._dpi * s
            draw.line(
                [
                    (icon_cx - 4.4 * u, cy + 0.2 * u),
                    (icon_cx - 1.2 * u, cy + 3.4 * u),
                    (icon_cx + 4.8 * u, cy - 3.2 * u),
                ],
                fill=(52, 211, 153, 245),
                width=max(2, int(round(1.9 * u))),
                joint="curve",
            )

        else:  # error
            # 克制的琥珀色小圆点
            r = self._dp(4.0) * s
            draw.ellipse((icon_cx - r, cy - r, icon_cx + r, cy + r), fill=(245, 158, 11, 245))

        # ---- 2. 中部单行清晰文案 ----
        text_x = px + self._dp(34) * s
        title = self._label_text
        draw.text((text_x, cy), title, font=self._font_title, fill=(244, 244, 245, 248), anchor="lm")

        if self._sub_text or self._state == "listening":
            right = text_x + draw.textlength(title, font=self._font_title)
            secondary = "   " + self._elapsed() if self._state == "listening" else ""
            if self._sub_text:
                secondary += f" · {self._sub_text}"
            draw.text((right, cy), secondary, font=self._font_tag, fill=(208, 222, 224, 244), anchor="lm")

        # 3. 录音时显示实时音量
        if self._state == "listening" and self.show_waveform:
            bar_count = len(self._smoothed_bars)
            bar_w = max(2, int(round(2.4 * self._dpi * s)))
            bar_gap = max(2, int(round(3.2 * self._dpi * s)))
            total_w = bar_count * bar_w + (bar_count - 1) * bar_gap
            start_x = px + pill_w - self._dp(16) * s - total_w
            for idx, val in enumerate(self._smoothed_bars):
                bar_h = max(int(4 * self._dpi * s), int((4 + val * 13) * self._dpi * s))
                bx1 = start_x + idx * (bar_w + bar_gap)
                by1 = cy - bar_h // 2
                by2 = by1 + bar_h
                alpha = int(155 + 95 * val)
                draw.rounded_rectangle(
                    (bx1, by1, bx1 + bar_w, by2),
                    radius=max(1, bar_w // 2),
                    fill=(128, 232, 196, alpha),
                )

        return frame.resize((self._win_w, self._win_h), Image.Resampling.LANCZOS)

    def _present_frame(self) -> None:
        if not self._hwnd or self._state == "hidden":
            return
        img = self._compose_frame_image()
        alpha_byte = int(255 * self.opacity * max(0.0, min(1.0, self._fade)))
        _update_layered_rgba(self._hwnd, img, self._pos_x, self._pos_y, global_alpha=alpha_byte)

    def _show_noactivate(self, pill_w: int) -> None:
        if not self._hwnd:
            return
        self._pill_w = pill_w
        self._pos_x, self._pos_y, self._win_w, self._win_h = self._compute_geometry(pill_w)
        if not self._visible:
            self._fade = 0.8 if self._state == "listening" else 0.25
        self._fading_out = False
        self._present_frame()
        user32.SetWindowPos(
            self._hwnd,
            HWND_TOPMOST,
            self._pos_x,
            self._pos_y,
            self._win_w,
            self._win_h,
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
        user32.ShowWindow(self._hwnd, SW_SHOWNOACTIVATE)
        self._visible = True

    def _begin_hide(self, immediate: bool = False) -> None:
        self._cancel_auto_hide()
        if immediate or not self._visible:
            self._finalize_hide()
            return
        self._fading_out = True

    def _finalize_hide(self) -> None:
        self._cancel_auto_hide()
        self._end_preview()
        self._state = "hidden"
        self._visible = False
        self._fading_out = False
        self._fade = 0.0
        self._audio_level = 0.0
        if self._hwnd:
            user32.ShowWindow(self._hwnd, SW_HIDE)

    def _cancel_auto_hide(self) -> None:
        if self._hide_after_id is not None:
            try:
                self._root.after_cancel(self._hide_after_id)
            except Exception:
                pass
            self._hide_after_id = None

    def _tick(self) -> None:
        should_quit = False
        while True:
            try:
                cmd, payload = self._cmd_queue.get_nowait()
            except queue.Empty:
                break

            if cmd == "preview":
                if self._state != "hidden" and self._preview_saved is None:
                    continue
                self._end_preview()
                self._preview_saved = (self.position, self.opacity, self.show_waveform)
                self.position = payload.get("position") or self.position
                if payload.get("opacity") is not None:
                    self.opacity = float(payload["opacity"])
                if payload.get("show_waveform") is not None:
                    self.show_waveform = bool(payload["show_waveform"])
                cmd, payload = "show", dict(state="listening", text="正在聆听", sub_text="预览")
            elif cmd in ("show", "hide", "config") and self._preview_saved is not None:
                self._finalize_hide()

            if cmd == "quit":
                should_quit = True
                break
            elif cmd == "call":
                fn = payload.get("fn")
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        logger.exception("主线程 UI 回调执行失败")
            elif cmd == "config":
                self.position = str(payload["position"])
                self.opacity = max(0.35, min(1.0, float(payload["opacity"])))
                self.show_waveform = bool(payload["show_waveform"])
                self.margin_x = int(payload["margin_x"])
                self.margin_y = int(payload["margin_y"])
                if self._visible:
                    self._show_noactivate(self._estimate_pill_width(self._label_text, self._sub_text, self._state))
            elif cmd == "level":
                self._audio_level = float(payload["level"])
            elif cmd == "sub_text":
                if self._state == "listening" and self._preview_saved is None:
                    self._sub_text = str(payload.get("sub_text", ""))
                    new_w = self._estimate_pill_width(self._label_text, self._sub_text, self._state)
                    if new_w != self._pill_w:
                        self._show_noactivate(new_w)
            elif cmd == "hide":
                self._begin_hide(immediate=False)
            elif cmd == "show":
                self._cancel_auto_hide()
                self._state = str(payload["state"])
                if self._state == "listening":
                    self._listening_since = time.monotonic()
                    self._audio_level = 0
                    self._smoothed_bars = [0.16] * 5
                self._label_text = str(payload["text"])
                self._sub_text = str(payload.get("sub_text", ""))
                pill_w = self._estimate_pill_width(self._label_text, self._sub_text, self._state)
                self._show_noactivate(pill_w)
                auto_hide_ms = int(payload.get("auto_hide_ms", 0))
                if auto_hide_ms > 0:
                    self._hide_after_id = self._root.after(auto_hide_ms, self._begin_hide)

        if should_quit:
            self._finalize_hide()
            if self._hwnd:
                try:
                    user32.DestroyWindow(self._hwnd)
                except Exception:
                    pass
                self._hwnd = 0
            try:
                self._root.destroy()
            except Exception:
                pass
            return

        if self._preview_saved is not None:
            seconds = time.monotonic() - self._listening_since
            if seconds >= 3.2:
                self._begin_hide()
            elif seconds >= 2.4 and self._state != "success":
                self._state, self._label_text = "success", "预览结束"
                self._sub_text = ""
                self._show_noactivate(self._estimate_pill_width(self._label_text, "", self._state))
            elif 1.4 <= seconds < 2.4 and self._state != "transcribing":
                self._state, self._label_text = "transcribing", "正在转写"
                self._show_noactivate(self._estimate_pill_width(self._label_text, "预览", self._state))
            else:
                self._audio_level = 0.22 + 0.68 * abs(math.sin(seconds * 8.4))

        if self._state != "hidden":
            self._anim_phase += 0.14
            if self._fading_out:
                self._fade = max(0.0, self._fade - 0.25)
                if self._fade <= 0.01:
                    self._finalize_hide()
                else:
                    self._present_frame()
            else:
                fade_changed = self._fade < 1.0
                if fade_changed:
                    self._fade = min(1.0, self._fade + 0.25)
                if self._state == "listening":
                    weights = (0.50, 0.85, 1.0, 0.85, 0.50)
                    for idx, wgt in enumerate(weights):
                        idle_ripple = 0.14 + 0.08 * math.sin(self._anim_phase * 2.5 + idx * 1.05)
                        target = min(1.0, max(idle_ripple, self._audio_level * wgt * 1.15))
                        self._smoothed_bars[idx] = self._smoothed_bars[idx] * 0.52 + target * 0.48
                if fade_changed or self._state in ("listening", "transcribing"):
                    self._present_frame()

        self._root.after(30 if self._visible else 15, self._tick)


def create_tray_icon_image(state: str = "idle") -> Image.Image:
    """用 Pillow 绘制极简克制的麦克风托盘图标（哑光深炭灰常规态 / 红录音态 / 亮白青转写态）。"""
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    bg_colors = {
        "idle": (20, 29, 32, 255),          # 哑光黑曜石
        "listening": (220, 38, 38, 255),    # 纯正录音红
        "transcribing": (0, 109, 86, 255),  # 转写中
    }
    bg = bg_colors.get(state, bg_colors["idle"])

    draw.ellipse((12, 12, size - 12, size - 12), fill=bg)
    white = (128, 232, 196, 255) if state == "idle" else (250, 250, 250, 255)
    draw.rounded_rectangle((100, 52, 156, 140), radius=28, fill=white)
    draw.arc((74, 82, 182, 168), start=0, end=180, fill=white, width=14)
    draw.line((128, 166, 128, 198), fill=white, width=14)
    draw.line((96, 198, 160, 198), fill=white, width=14)

    return img.resize((64, 64), Image.Resampling.LANCZOS)


class TrayManager:
    """Windows 右下角系统托盘管理（支持双击打开设置、后端切换、模式切换、上下文开关、重试与通知）。"""

    def __init__(
        self,
        get_provider: Callable[[], str],
        get_mode: Callable[[], str],
        get_hotkey: Callable[[], str],
        has_cached_audio: Callable[[], bool],
        on_open_settings: Callable[[], None],
        on_switch_provider: Callable[[str], None],
        on_switch_mode: Callable[[str], None],
        on_retry_last: Callable[[], None],
        on_open_config: Callable[[], None],
        on_reload_config: Callable[[], None],
        on_exit: Callable[[], None],
        get_autostart: Callable[[], bool] | None = None,
        on_toggle_autostart: Callable[[], None] | None = None,
        get_context_enabled: Callable[[], bool] | None = None,
        on_toggle_context: Callable[[], None] | None = None,
        has_pending_text: Callable[[], bool] | None = None,
        on_copy_pending: Callable[[], None] | None = None,
        get_provider_labels: Callable[[], dict[str, str]] | None = None,
        on_history: Callable[[], None] | None = None,
    ) -> None:
        self._get_provider = get_provider
        self._get_provider_labels = get_provider_labels or (lambda: PROVIDER_LABELS)
        self._get_mode = get_mode
        self._get_hotkey = get_hotkey
        self._has_cached_audio = has_cached_audio
        self._on_open_settings = on_open_settings
        self._on_switch_provider = on_switch_provider
        self._on_switch_mode = on_switch_mode
        self._on_retry_last = on_retry_last
        self._on_history = on_history
        self._on_open_config = on_open_config
        self._on_reload_config = on_reload_config
        self._on_exit = on_exit
        self._get_autostart = get_autostart
        self._on_toggle_autostart = on_toggle_autostart
        self._get_context_enabled = get_context_enabled
        self._on_toggle_context = on_toggle_context
        self._has_pending_text = has_pending_text
        self._on_copy_pending = on_copy_pending

        self._icons = {
            "idle": create_tray_icon_image("idle"),
            "listening": create_tray_icon_image("listening"),
            "transcribing": create_tray_icon_image("transcribing"),
        }

        self._tray = pystray.Icon(
            name="VoiceType",
            icon=self._icons["idle"],
            title=self._build_tooltip(),
            menu=self._build_menu(),
        )
        self._thread: threading.Thread | None = None

    def _build_tooltip(self) -> str:
        prov = self._get_provider_labels().get(self._get_provider(), "请重新选择供应商")
        mode = MODE_LABELS.get(self._get_mode(), self._get_mode())
        hotkey = self._get_hotkey()
        return f"VoiceType {APP_VERSION} | {prov} · {mode} | 按住 {hotkey}"

    def _status_label(self, _item: pystray.MenuItem) -> str:
        prov = self._get_provider_labels().get(self._get_provider(), "请重新选择供应商")
        mode = MODE_LABELS.get(self._get_mode(), self._get_mode())
        return f"当前：{prov} · {mode} ({self._get_hotkey()})"

    def _build_menu(self) -> pystray.Menu:
        def provider_item(key, title):
            return pystray.MenuItem(
                title,
                lambda _icon, _item: self._on_switch_provider(key),
                checked=lambda _item: self._get_provider() == key,
                radio=True,
            )

        provider_menu = pystray.Menu(lambda: [
            provider_item(k, v) for k, v in self._get_provider_labels().items()
        ])

        mode_menu = pystray.Menu(
            pystray.MenuItem(
                "智能润色模式（去口癖 / 纠错 / 标点）",
                lambda _icon, _item: self._on_switch_mode("smart"),
                checked=lambda _item: self._get_mode() == "smart",
                radio=True,
            ),
            pystray.MenuItem(
                "忠实逐字模式（原样听写）",
                lambda _icon, _item: self._on_switch_mode("verbatim"),
                checked=lambda _item: self._get_mode() == "verbatim",
                radio=True,
            ),
        )

        items: list[pystray.MenuItem] = [
            pystray.MenuItem(self._status_label, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "打开设置窗口…",
                lambda _icon, _item: self._on_open_settings(),
                default=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("切换模型后端", provider_menu),
            pystray.MenuItem("切换转写模式", mode_menu),
            pystray.MenuItem(
                lambda _: f"重试上次转写 · {self._get_provider_labels().get(self._get_provider(), '检查服务')}",
                lambda _icon, _item: self._on_retry_last(),
                enabled=lambda _item: self._has_cached_audio(),
            ),
            pystray.Menu.SEPARATOR,
        ]
        if self._on_history:
            items.insert(3, pystray.MenuItem("录音历史…", lambda _icon, _item: self._on_history()))
        if self._has_pending_text and self._on_copy_pending:
            items.append(pystray.MenuItem(
                "复制未上屏的转写",
                lambda _icon, _item: self._on_copy_pending(),
                enabled=lambda _item: self._has_pending_text(),
            ))
        if self._get_context_enabled is not None and self._on_toggle_context is not None:
            items.append(
                pystray.MenuItem(
                    "上下文同音纠偏",
                    lambda _icon, _item: self._on_toggle_context(),
                    checked=lambda _item: bool(self._get_context_enabled()),
                )
            )
        if self._get_autostart is not None and self._on_toggle_autostart is not None:
            items.append(
                pystray.MenuItem(
                    "开机自动启动",
                    lambda _icon, _item: self._on_toggle_autostart(),
                    checked=lambda _item: bool(self._get_autostart()),
                )
            )
        items.extend(
            [
                pystray.MenuItem("打开配置文件 (config.yaml)", lambda _icon, _item: self._on_open_config()),
                pystray.MenuItem("重新加载配置", lambda _icon, _item: self._on_reload_config()),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出程序", lambda _icon, _item: self._on_exit()),
            ]
        )
        return pystray.Menu(*items)

    def start_background(self) -> None:
        self._thread = threading.Thread(target=self._tray.run, name="SystemTray", daemon=True)
        self._thread.start()

    def set_state(self, state: str) -> None:
        try:
            self._tray.icon = self._icons.get(state, self._icons["idle"])
            self._tray.title = self._build_tooltip()
            self._tray.update_menu()
        except Exception as exc:
            logger.debug("更新托盘状态失败: %s", exc)

    def refresh_menu(self) -> None:
        try:
            self._tray.title = self._build_tooltip()
            self._tray.update_menu()
        except Exception as exc:
            logger.debug("刷新托盘菜单失败: %s", exc)

    def notify(self, message: str, title: str = "VoiceType") -> None:
        try:
            short_msg = message if len(message) <= 220 else message[:217] + "..."
            self._tray.notify(short_msg, title)
        except Exception as exc:
            logger.debug("发送系统通知失败: %s", exc)

    def stop(self) -> None:
        try:
            self._tray.stop()
        except Exception:
            pass
