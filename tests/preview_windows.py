"""Capture only VoiceType on a separate test desktop. Use --capsules for status frames."""
from __future__ import annotations

import ctypes as ct
import ctypes.wintypes as wt
from contextlib import chdir
import faulthandler
import os
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch

from run_isolated import private_desktop


def print_client(widget):
    from PIL import Image
    from ui import user32, gdi32, BITMAPINFO, BITMAPINFOHEADER

    widget.update()
    hwnd = widget.winfo_id()
    width, height = widget.winfo_width(), widget.winfo_height()
    info = BITMAPINFO()
    info.bmiHeader = BITMAPINFOHEADER(ct.sizeof(BITMAPINFOHEADER), width, -height, 1, 32)
    bits = ct.c_void_p()
    user32.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    user32.PrintWindow.restype = wt.BOOL
    dc = user32.GetDC(hwnd)
    mem = gdi32.CreateCompatibleDC(dc)
    bmp = gdi32.CreateDIBSection(dc, ct.byref(info), 0, ct.byref(bits), None, 0)
    if not bmp:
        raise ct.WinError(ct.get_last_error())
    original = gdi32.SelectObject(mem, bmp)
    try:
        if not user32.PrintWindow(hwnd, mem, 3):
            raise ct.WinError(ct.get_last_error())
        gdi32.GdiFlush()
        return Image.frombytes("RGB", (width, height), ct.string_at(bits, width * height * 4), "raw", "BGRX")
    finally:
        gdi32.SelectObject(mem, original)
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(hwnd, dc)


def capture_capsules(out: Path, scale: float):
    """Use the application renderer at a fixed input level without opening the microphone."""
    from ui import StatusCapsule, user32

    with patch("ui.get_system_dpi_scale", return_value=scale):
        capsule = StatusCapsule()
    try:
        capsule._listening_since = time.monotonic() - 8
        capsule._smoothed_bars = [.18, .72, .98, .32, .61]
        capsule._anim_phase = .68
        for state, label, tag in (
            ("listening", "正在聆听", "上下文"),
            ("transcribing", "正在转写", "上下文"),
            ("success", "已上屏", ""),
            ("error", "请从托盘复制", ""),
        ):
            capsule._state = state
            capsule._label_text = label
            capsule._sub_text = tag
            width = capsule._estimate_pill_width(label, tag, state)
            _, _, capsule._win_w, capsule._win_h = capsule._compute_geometry(width)
            frame = capsule._compose_frame_image()
            frame.save(out / f"悬浮条-{label}.png")
            print(label, frame.size)
    finally:
        if capsule._hwnd:
            user32.DestroyWindow(capsule._hwnd)
        capsule.root.destroy()


def main():
    handles = private_desktop()
    faulthandler.dump_traceback_later(60, exit=True)
    repo = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(repo))
    from ui import create_tray_icon_image, enable_dpi_awareness
    from config import ConfigManager
    from settings_ui import SettingsWindow
    from provider_catalog import Catalog
    import tkinter as tk

    out = repo / "build" / "验收"
    out.mkdir(parents=True, exist_ok=True)
    enable_dpi_awareness()
    if sys.argv[1:] == ["--capsules"]:
        capture_capsules(out, float(os.getenv("VT_TEST_SCALE", "2")))
        faulthandler.cancel_dump_traceback_later()
        return
    root = tk.Tk()
    root.withdraw()
    if scale := os.getenv("VT_TEST_SCALE"):
        root.tk.call("tk", "scaling", float(scale) * 96 / 72)
    try:
        with tempfile.TemporaryDirectory() as temporary, chdir(temporary), (
            patch("settings_ui.is_autostart_enabled", return_value=False)
        ), patch("settings_ui._list_input_devices", return_value=[("系统默认麦克风", None)]):
            base = Path(temporary)
            (base / ".env").touch()
            for key in ("DASHSCOPE_API_KEY", "BAILIAN_API_KEY", "DEEPSEEK_API_KEY",
                        "GEMINI_API_KEY", "GOOGLE_API_KEY"):
                os.environ.pop(key, None)
            config = ConfigManager(base / "config.yaml", base / ".env")
            # 预览仅展示配置文件名，不让开发机的用户名和随机临时路径进入截图。
            config.config_path = Path("config.yaml")
            config.data["provider"] = "deepseek"
            sw = SettingsWindow(root, config, lambda: None, on_preview_capsule=lambda: None,
                                icon_image_factory=create_tray_icon_image, catalog_loader=None,
                                on_preview_sound=lambda _: None)
            sw.open()
            win = sw._win
            if size := os.getenv("VT_TEST_GEOMETRY"):
                win.geometry(size)
            root.update()
            print("size", win.winfo_geometry(), "dpi", win.winfo_fpixels("1i"))
            for specification in sys.argv[1:] or ["models=Windows-模型"]:
                action, label = specification.split("=")
                page, _, option = action.partition(".")
                sw._select_page(page)
                if option in ("deepseek", "gemini", "bailian"):
                    sw._pick_provider(option)
                if option in ("custom", "remote", "search"):
                    manager = sw._provider_forms
                    if option in ("custom", "search"):
                        if not manager.custom:
                            manager.add()
                        key = next(iter(manager.custom))
                        sw._pick_provider(key)
                        fields = manager.custom[key]
                        fields["name"].set("示例转写")
                        fields["base_url"].set("https://speech.example.com/v1")
                        fields["model"].set("whisper-1")
                        fields["polish_model"].set("chat-model")
                        speech = ("audio-preview", "demo-transcribe", "whisper-1")
                        chat = ("chat-light", "chat-model", "demo-text")
                        sample = Catalog(speech + chat + ("demo-embedding",), speech, chat)
                    else:
                        key = "deepseek"
                        sw._pick_provider(key)
                        sample = Catalog(("deepseek-chat", "deepseek-reasoner"), (), ("deepseek-chat", "deepseek-reasoner"))
                    sw._key_vars[key].set("PREVIEW-FIXTURE-ONLY")
                    manager.loader = lambda *_: sample
                    manager.load(key, manual=True)
                    win.focus_set()
                    win.after(140, win.quit)
                    win.mainloop()
                    sw._scroll_canvas.yview_moveto(0)
                    if option == "search":
                        combo = manager.dropdowns[key][0][0]
                        combo.master.grid_slaves(row=0, column=2)[0].invoke()
                root.update()
                if page == "input" and option == "history":
                    sw._exclude_history_var.set(False)
                if option in ("end", "history"):
                    sw._scroll_canvas.yview_moveto(1)
                root.update()
                img = print_client(manager.chooser.win if option == "search" else win)
                if option == "search":
                    manager.chooser.close()
                print(label, img.getextrema())
                img.save(out / (label + ".png"))
            sw.close()
    finally:
        root.destroy()
    faulthandler.cancel_dump_traceback_later()


if __name__ == "__main__":
    main()
