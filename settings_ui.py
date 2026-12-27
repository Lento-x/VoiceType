"""Native Windows settings. Keep changes local until the user saves."""
from __future__ import annotations

import copy
import logging
import math
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

import sounddevice as sd
from PIL import ImageTk

from config import APP_VERSION, ConfigManager, DEFAULT_CUE_VOLUME, DEFAULT_SYSTEM_PROMPT, DEFAULT_VERBATIM_PROMPT
from context_reader import DEFAULT_PRIVACY_BLACKLIST
from hotkey_keys import (
    MOUSE_LABELS, display_hotkey, display_shortcuts, normalize_hotkey, normalize_mouse,
    reserved_shortcut, shortcut_warning,
)
from settings_hotkeys import ShortcutDialog
from provider_catalog import BASE_URLS, fetch_catalog, normalized_base
from settings_providers import ProviderForms
from settings_widgets import (
    ACTIVE, BACKGROUND, BORDER, CARD, INK, JADE, LINE, MINT, SIDE, SILVER, SUB,
    Control, PercentScale, Surface, font, icon, rounded,
)
from startup import is_autostart_enabled, set_autostart

logger = logging.getLogger(__name__)

_PAGES = {
    "models": "模型与密钥",
    "input": "快捷键与录音",
    "context": "上下文与词库",
    "prompts": "润色提示词",
    "appearance": "悬浮条与声音",
}

_POSITION_CHOICES = (
    ("bottom_center", "底部居中（推荐）"),
    ("bottom_right", "屏幕右下角"),
    ("top_center", "顶部居中"),
    ("top_right", "屏幕右上角"),
)

_HOTKEY_PRESETS = ("alt_r", "f2", "f8", "ctrl_r", "caps_lock", "ctrl+alt")
_BAILIAN_MODELS = ("qwen-audio-3.1-asr-flash", "qwen3-asr-flash")
_GEMINI_MODELS = ("gemini-helium", "gemini-transcribe-1", "gemini-4-hydrogen")

_PROVIDERS = {
    "deepseek": ("DeepSeek", ("DEEPSEEK_API_KEY",)),
    "bailian": ("阿里云百炼", ("DASHSCOPE_API_KEY", "BAILIAN_API_KEY")),
    "gemini": ("Google Gemini", ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
}


def _valid_base_url(value: str) -> bool:
    """使用与模型获取和保存时相同的地址规则。"""
    try:
        normalized_base("deepseek", value)
        return True
    except ValueError:
        return False


def _list_input_devices() -> list[tuple[str, int | str | None]]:
    items: list[tuple[str, int | str | None]] = [("系统默认麦克风", None)]
    try:
        devices = sd.query_devices()
        seen: set[str] = set()
        for idx, dev in enumerate(devices):
            if int(dev.get("max_input_channels", 0)) > 0:
                name = str(dev.get("name", f"Device {idx}")).strip()
                if name not in seen:
                    seen.add(name)
                    items.append((f"[{idx}] {name}", idx))
    except Exception as exc:
        logger.debug("枚举麦克风设备失败: %s", exc)
    return items


class SettingsWindow:
    """运行在主线程 Tk root 下的现代侧边栏设置窗口（关闭仅销毁自身，不影响托盘常驻）。"""

    def __init__(
        self,
        root: tk.Tk,
        config_manager: ConfigManager,
        on_saved: Callable[[], None],
        on_preview_capsule: Callable[[], None] | None = None,
        icon_image_factory: Callable[[str], object] | None = None,
        catalog_loader: Callable | None = fetch_catalog,
        on_preview_sound: Callable[[float], None] | None = None,
        hotkey_listener=None,
        on_history: Callable[[], None] | None = None,
    ) -> None:
        self._root = root
        self._config = config_manager
        self._on_saved = on_saved
        self._on_preview_capsule = on_preview_capsule
        self._on_preview_sound = on_preview_sound
        self._icon_image_factory = icon_image_factory
        self._catalog_loader = catalog_loader
        self._hotkey_listener = hotkey_listener
        self._on_history = on_history
        self._shortcut_dialog: ShortcutDialog | None = None

        self._win: tk.Toplevel | None = None
        self._icon_photo: ImageTk.PhotoImage | None = None
        self._brand_photo: ImageTk.PhotoImage | None = None
        self._device_choices: list[tuple[str, int | str | None]] = []
        self._nav_buttons: dict[str, Control] = {}
        self._pages: dict[str, tk.Frame] = {}
        self._text_before: dict[tk.Text, str] = {}
        self._providers: dict[str, Control] = {}
        self._forms: dict[str, tk.Frame] = {}
        self._modes: dict[str, Control] = {}
        self._keys: dict[str, tuple[tk.Entry, Control]] = {}
        self._fields: dict[str, tk.Widget] = {}
        self._advanced_panels = {}
        self._scroll_positions: dict[str, float] = {}
        self._active_page = ""
        self._dirty = False
        self._scale = 1.0
        self._traces = []

    def open(self) -> None:
        if self._win is not None and self._win.winfo_exists():
            self._win.deiconify()
            self._win.lift()
            self._win.focus_set()
            return
        self._build_window()

    def close(self) -> None:
        if self._shortcut_dialog:
            self._shortcut_dialog.close()
        if self._win is not None and self._win.winfo_exists():
            self._mask_keys()
            for var, handle in self._traces:
                var.trace_remove("write", handle)
            self._traces.clear()
            for var in self._key_vars.values():
                var.set("")
            self._key_vars.clear()
            self._provider_forms.close()
            self._provider_forms = None
            self._win.destroy()
            self._icon_photo = self._brand_photo = None
            self._observed.clear()
            self._initial.clear()
        self._win = None
        for state in (self._nav_buttons, self._pages, self._text_before, self._providers, self._forms,
                      self._modes, self._keys, self._fields, self._advanced_panels, self._scroll_positions):
            state.clear()
        self._active_page = ""
        self._dirty = False

    def _confirm_close(self) -> None:
        if self._shortcut_dialog:
            self._shortcut_dialog.close()
            return
        if self._dirty:
            choice = messagebox.askyesnocancel(
                "尚未保存", "保存对设置的修改吗？", parent=self._win,
            )
            if choice is None:
                return
            if choice:
                self._save_and_apply()
                return
        self.close()

    def _dp(self, units: float) -> int:
        return round(self._scale * units)

    def _build_window(self):
        from ui import get_work_area

        win = self._win = tk.Toplevel(self._root, bg=BACKGROUND)
        win.withdraw()
        win.title(f"VoiceType {APP_VERSION} 设置")
        win.protocol("WM_DELETE_WINDOW", self._confirm_close)
        if self._icon_image_factory:
            self._icon_photo = ImageTk.PhotoImage(self._icon_image_factory("idle"), master=win)
            win.iconphoto(False, self._icon_photo)
        self._scale = round(win.winfo_fpixels("1i") / 96, 2)
        dp = self._dp
        left, top, right, bottom = get_work_area()
        width = min(dp(972), max(1, right-left-dp(36)))
        height = min(dp(746), max(1, bottom-top-dp(80)))
        # Decide once for this window, so resizing cannot change padding and
        # set off a second round of reflow around a scrollbar threshold.
        self._compact = height < dp(735)
        win.minsize(min(width, dp(820)), min(height, dp(470)))
        win.geometry(f"{width}x{height}+{left+(right-left-width)//2}+{top+(bottom-top-height)//2}")
        style = ttk.Style(win)
        style.theme_use("clam")
        style.configure("VT.TCombobox", fieldbackground=CARD, background=CARD, foreground=INK,
                        arrowcolor=SUB, arrowsize=dp(13), bordercolor=BORDER, lightcolor=CARD,
                        darkcolor=CARD, padding=(dp(10), dp(6)))
        style.map("VT.TCombobox", fieldbackground=[("readonly", CARD)],
                  foreground=[("readonly", INK)], bordercolor=[("focus", JADE)],
                  selectbackground=[("readonly", CARD)], selectforeground=[("readonly", INK)])
        style.layout("VT.Vertical.TScrollbar", [
            ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
                ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})
            ]})
        ])
        style.configure("VT.Vertical.TScrollbar", background=BORDER, troughcolor=BACKGROUND,
                        bordercolor=BACKGROUND, lightcolor=BORDER, darkcolor=BORDER,
                        arrowsize=dp(8), borderwidth=0, relief="flat", gripcount=0)
        self._init_vars()
        self._initial = copy.deepcopy(self._config.data)
        self._initial_autostart = self._autostart_var.get()
        self._build_sidebar(win)
        main = tk.Frame(win, bg=BACKGROUND)
        main.pack(fill="both", expand=True)

        self._footer(main)
        self._heading = self._label(main, "", 17, True)
        self._heading.pack(fill="x", padx=dp(28),
                           pady=(dp(14), dp(8)) if self._compact else (dp(22), dp(14)))
        # Keep the scrollbar out of the width calculation. Packing it in and
        # out used to rewrap the hints and change whether it was needed.
        viewport = tk.Frame(main, bg=BACKGROUND)
        viewport.pack(fill="both", expand=True)
        gutter = dp(8)
        self._content_width = max(1, width - dp(202) - gutter)
        self._scroll_canvas = canvas = tk.Canvas(viewport, bg=BACKGROUND, bd=0, highlightthickness=0,
                                                 width=1, height=1)
        bar = ttk.Scrollbar(viewport, style="VT.Vertical.TScrollbar", command=canvas.yview)
        def scroll_changed(first, last):
            bar.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                if bar.winfo_manager():
                    bar.place_forget()
            elif not bar.winfo_manager():
                bar.place(relx=1, anchor="ne", width=gutter, relheight=1)
        canvas.configure(yscrollcommand=scroll_changed)
        canvas.pack(fill="both", expand=True, padx=(0, gutter))
        self._inner = tk.Frame(canvas, bg=BACKGROUND)
        self._slot = canvas.create_window(0, 0, anchor="nw", window=self._inner, width=self._content_width)
        def resize(event):
            if event.width > 1 and self._content_width != event.width:
                self._content_width = event.width
                canvas.itemconfigure(self._slot, width=event.width)
        canvas.bind("<Configure>", resize)
        self._inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox(self._slot)))
        # The four secondary pages can contain long prompts and dictionaries.
        # Construct them only when requested, keeping their drafts on navigation.
        self._ensure_page("models")
        self._pick_provider(self._provider_var.get())
        self._pick_mode(self._mode_var.get())
        self._select_page("models")
        self._watch_changes()

        win.bind("<MouseWheel>", self._on_mousewheel)
        win.bind("<FocusIn>", self._keep_visible, add="+")
        win.bind("<FocusOut>", self._on_focus_out, add="+")
        win.bind("<Unmap>", lambda e: self._mask_keys() if e.widget == win else None)
        win.bind("<Escape>", lambda e: self._confirm_close())
        win.bind("<Control-s>", lambda e: self._save_and_apply())
        win.bind("<Control-S>", lambda e: self._save_and_apply())
        for i, key in enumerate(_PAGES, 1):
            win.bind(f"<Control-Key-{i}>", lambda e, k=key: self._select_page(k))
        # Tk/Windows finalizes child HWND sizes on first mapping. Don't show
        # provisional widget geometry, and never wait for the network here.
        def reveal(event):
            if event.widget is win:
                win.unbind("<Map>", on_map)
                win.update_idletasks()
                win.attributes("-alpha", 1.0)
        on_map = win.bind("<Map>", reveal, add="+")
        win.attributes("-alpha", 0.0)
        win.deiconify()
        win.lift()
        win.focus_set()

    def _label(self, parent, title, size=10, bold=False, fg=INK, wrap=False):
        label = tk.Label(parent, text=title, font=font(size, bold), fg=fg,
                         bg=parent.cget("background"), anchor="w", justify="left", bd=0, padx=0, pady=0)
        if wrap:
            # Start with the panel's actual text width. The available space
            # controls wrapping, not the requested width of the text itself.
            initial = self._content_width - self._dp(26) - self._dp(22) - 2 * self._dp(18)
            label.configure(width=1, wraplength=max(40, initial - 2))
            def fit(event):
                length = max(40, event.width - 2)
                if event.width > 1 and int(label.cget("wraplength")) != length:
                    label.configure(wraplength=length)
            label.bind("<Configure>", fit)
        return label

    def _build_sidebar(self, win):
        dp = self._dp
        side = tk.Frame(win, bg=SIDE, width=dp(202))
        side.pack(side="left", fill="y")
        side.pack_propagate(False)
        brand = tk.Frame(side, bg=SIDE)
        brand.pack(fill="x", padx=dp(22), pady=(dp(25), dp(30)))
        self._brand_photo = icon(win, "brand", SIDE, dp(35))
        tk.Label(brand, image=self._brand_photo, bg=SIDE, bd=0).pack(side="left", padx=(0, dp(10)))
        tk.Label(brand, text="VoiceType", fg=CARD, bg=SIDE, bd=0, padx=0,
                 font=("Segoe UI", 15, "bold")).pack(side="left")
        for key, name in _PAGES.items():
            item = Control(side, dp, name, lambda k=key: self._select_page(k), "nav", height=50, glyph=key)
            item.pack(fill="x", padx=dp(12), pady=dp(2))
            self._nav_buttons[key] = item
        if self._on_history:
            history = Control(side, dp, "录音历史", self._on_history, "nav", height=50, glyph="history")
            history.pack(fill="x", padx=dp(12), pady=dp(2))
        guide = tk.Frame(side, bg=SIDE)
        # 小屏或高缩放时优先保留所有导航项。
        def fit_guide(event):
            available = event.height - sum(
                widget.winfo_reqheight() + dp(4) for widget in self._nav_buttons.values()
            ) - brand.winfo_reqheight() - dp(55) - (dp(54) if self._on_history else 0)
            if available >= guide.winfo_reqheight() + dp(48):
                if not guide.winfo_manager():
                    guide.pack(side="bottom", fill="x", padx=dp(22), pady=dp(24))
            else:
                guide.pack_forget()
        side.bind("<Configure>", fit_guide)
        tk.Frame(guide, height=dp(1), bg="#354346").pack(fill="x")
        self._label(guide, "按住说话", 9, fg=SILVER).pack(anchor="w", pady=(dp(15), dp(7)))
        badge = Surface(guide, dp, padding=(10, 4), radius=8, fill=ACTIVE, border="#465759")
        badge.pack(anchor="w")
        hotkey = display_shortcuts(self._config.data["hotkey"], self._config.data.get("mouse_hotkey", ""))
        caption = self._label(badge.body, hotkey, 10, True, MINT)
        caption.configure(wraplength=dp(134))
        caption.pack()
        self._label(guide, "松开后自动转写并粘贴", 9, fg=SILVER).pack(anchor="w", pady=(dp(8), 0))

    def _footer(self, parent):
        dp = self._dp
        footer = tk.Frame(parent, bg=CARD)
        footer.pack(side="bottom", fill="x")
        tk.Frame(footer, bg=LINE, height=dp(1)).pack(fill="x")
        row = tk.Frame(footer, bg=CARD)
        row.pack(fill="x", padx=dp(25), pady=dp(8 if self._compact else 13))
        Control(row, dp, "保存并生效", self._save_and_apply, "primary", width=126, height=44).pack(side="right")
        Control(row, dp, "取消", self.close, width=78, height=44).pack(side="right", padx=dp(8))
        self._status = self._label(row, "Ctrl + S  保存设置", 9, fg=SUB)
        self._status.pack(fill="x", pady=(0, dp(3)))
        self._path = self._label(row, "", 8, fg=SUB)
        self._path.pack(fill="x")
        self._path.bind("<Configure>", self._fit_path)

    def _fit_path(self, event):
        path = str(self._config.config_path)
        measure = lambda s: int(self._path.tk.call("font", "measure", self._path.cget("font"), s))
        if measure(path) > event.width:
            start = path[:3] + "…"
            low, high = 3, len(path)
            while low < high:
                mid = (low + high) // 2
                if measure(start + path[mid:]) > event.width:
                    low = mid + 1
                else:
                    high = mid
            path = start + path[low:]
        if self._path.cget("text") != path:
            self._path.configure(text=path)

    def _init_vars(self) -> None:
        data = self._config.data
        providers = data.get("providers", {})
        b_cfg = providers.get("bailian", {})
        g_cfg = providers.get("gemini", {})
        d_cfg = providers.get("deepseek", {})
        audio_cfg = data.get("audio", {})
        ui_cfg = data.get("ui", {})
        sound_cfg = data.get("sound_feedback", {})
        ctx_cfg = self._config.context_config

        current = data.get("provider", "bailian")
        self._provider_var = tk.StringVar(self._win, value=current if current in self._config.provider_labels() else "bailian")
        self._mode_var = tk.StringVar(self._win, value=str(data.get("mode", "smart")))
        self._hotkey_var = tk.StringVar(self._win, value=display_hotkey(data.get("hotkey", "alt_r")))
        self._mouse_hotkey_var = tk.StringVar(self._win, value=MOUSE_LABELS[data.get("mouse_hotkey", "")])
        self._suppress_mouse_var = tk.BooleanVar(self._win, value=data.get("suppress_mouse_hotkey", True))
        self._allow_injected_var = tk.BooleanVar(self._win, value=data.get("allow_injected_hotkey", True))
        self._suppress_hotkey_var = tk.BooleanVar(self._win, value=bool(data.get("suppress_hotkey", True)))
        self._autostart_var = tk.BooleanVar(self._win, value=is_autostart_enabled())

        # API Keys & 模型
        self._bailian_key_var = tk.StringVar(self._win, value=str(b_cfg.get("api_key", "") or ""))
        self._bailian_model_var = tk.StringVar(self._win, value=str(b_cfg.get("model", "qwen-audio-3.1-asr-flash")))
        self._bailian_base_url_var = tk.StringVar(
            self._win, value=str(b_cfg.get("base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1"))
        )
        self._bailian_lang_var = tk.StringVar(self._win, value=str(b_cfg.get("language", "") or ""))
        self._bailian_polish_model_var = tk.StringVar(self._win, value=str(b_cfg.get("polish_model", "") or ""))

        self._gemini_key_var = tk.StringVar(self._win, value=str(g_cfg.get("api_key", "") or ""))
        self._gemini_base_url_var = tk.StringVar(self._win, value=str(g_cfg.get("base_url", BASE_URLS["gemini"])))
        self._gemini_model_var = tk.StringVar(self._win, value=str(g_cfg.get("model", "gemini-helium")))

        self._deepseek_key_var = tk.StringVar(self._win, value=str(d_cfg.get("api_key", "") or ""))
        self._deepseek_base_url_var = tk.StringVar(self._win, value=str(d_cfg.get("base_url", "https://api.deepseek.com")))
        self._deepseek_chat_model_var = tk.StringVar(self._win, value=str(d_cfg.get("chat_model", "deepseek-chat")))
        self._deepseek_min_chars_var = tk.StringVar(self._win, value=str(d_cfg.get("polish_min_chars", 15)))

        # 上下文感知设置
        self._ctx_enabled_var = tk.BooleanVar(self._win, value=bool(ctx_cfg.get("enabled", True)))
        self._ctx_read_uia_var = tk.BooleanVar(self._win, value=bool(ctx_cfg.get("read_uia", True)))
        self._ctx_memory_var = tk.BooleanVar(self._win, value=bool(ctx_cfg.get("use_session_memory", True)))
        self._ctx_always_polish_var = tk.BooleanVar(self._win, value=bool(ctx_cfg.get("always_polish_with_context", True)))
        self._ctx_max_chars_var = tk.StringVar(self._win, value=str(ctx_cfg.get("max_chars", 600)))

        # 录音、剪贴板与外观
        self._min_dur_var = tk.StringVar(self._win, value=str(data.get("min_duration_seconds", 0.4)))
        self._max_dur_var = tk.StringVar(self._win, value=str(data.get("max_duration_seconds", 600)))
        self._restore_delay_var = tk.StringVar(self._win, value=str(data.get("clipboard_restore_delay", 0.3)))
        self._exclude_history_var = tk.BooleanVar(self._win, value=bool(data.get("exclude_from_clipboard_history", True)))

        self._position_var = tk.StringVar(
            self._win, value=self._position_code_to_label(str(ui_cfg.get("position", "bottom_center")))
        )
        self._opacity_var = tk.DoubleVar(self._win, value=float(ui_cfg.get("opacity", 0.94)))
        self._opacity_label_var = tk.StringVar(self._win, value=f"{int(round(self._opacity_var.get() * 100))}%")
        self._show_waveform_var = tk.BooleanVar(self._win, value=bool(ui_cfg.get("show_waveform", True)))
        self._sound_enabled_var = tk.BooleanVar(self._win, value=bool(sound_cfg.get("enabled", True)))
        self._volume_var = tk.DoubleVar(self._win, value=float(sound_cfg.get("volume", DEFAULT_CUE_VOLUME)))
        self._fast_start_var = tk.BooleanVar(self._win, value=bool(audio_cfg.get("fast_start", True)))

        self._device_choices = _list_input_devices()
        current_dev = audio_cfg.get("device")
        selected_label = self._device_choices[0][0]
        for lbl, val in self._device_choices:
            if val == current_dev:
                selected_label = lbl
                break
        else:
            if isinstance(current_dev, int):
                selected_label = f"[{current_dev}] 已保存的设备（当前未连接）"
                self._device_choices.append((selected_label, current_dev))
        if isinstance(current_dev, str) and current_dev.strip():
            selected_label = current_dev
        self._device_var = tk.StringVar(self._win, value=selected_label)

    def _watch(self, var, callback):
        self._traces.append((var, var.trace_add("write", callback)))

    def _unwatch(self, variables):
        removed = {id(var) for var in variables}
        remaining = []
        for var, handle in self._traces:
            if id(var) in removed:
                var.trace_remove("write", handle)
            else:
                remaining.append((var, handle))
        self._traces = remaining

    def _watch_changes(self):
        self._observed = {name: var.get() for name, var in vars(self).items()
                          if name.endswith("_var") and name != "_opacity_label_var" and isinstance(var, tk.Variable)}
        for name in self._observed:
            self._watch(getattr(self, name), self._mark_dirty)

    def _text_edited(self, event):
        if event.widget.edit_modified():
            event.widget.edit_modified(False)
            self._mark_dirty()

    def _mark_dirty(self, *_):
        if not self._win:
            return
        self._dirty = self._provider_forms.data() != self._provider_forms.initial_data or any(
            getattr(self, k).get() != v for k, v in self._observed.items()
        ) or any(
            t.get("1.0", "end-1c") != old for t, old in self._text_before.items()
        )
        self._status.configure(text="有未保存的修改    Ctrl + S" if self._dirty else "Ctrl + S  保存设置",
                               fg=JADE if self._dirty else SUB)

    def _on_mousewheel(self, event):
        if not isinstance(event.widget, tk.Text):
            return self._scroll(event.delta)

    def _scroll(self, delta):
        canvas = self._scroll_canvas
        height = max(1, self._inner.winfo_height())
        if height > canvas.winfo_height():
            top = canvas.yview()[0] - (delta / 120) * self._dp(56) / height
            canvas.yview_moveto(top)
        return "break"

    def _keep_visible(self, event):
        widget = event.widget
        if not str(widget).startswith(str(self._inner) + "."):
            return
        canvas = self._scroll_canvas
        y = widget.winfo_rooty() - canvas.winfo_rooty()
        bottom = y + widget.winfo_height()
        limit = canvas.winfo_height()
        gap = self._dp(12)
        delta = y - gap if y < gap else bottom - limit + gap if bottom > limit-gap else 0
        if delta:
            canvas.yview_moveto(canvas.yview()[0] + delta / max(1, self._inner.winfo_height()))

    def _ensure_page(self, page_key: str) -> tk.Frame:
        if page_key not in self._pages:
            page = tk.Frame(self._inner, bg=BACKGROUND)
            getattr(self, "_build_" + page_key + "_page")(page)
            self._pages[page_key] = page
        return self._pages[page_key]

    def _select_page(self, page_key: str):
        self._mask_keys()
        if page_key == self._active_page:
            return
        page = self._ensure_page(page_key)
        if self._active_page:
            self._scroll_positions[self._active_page] = self._scroll_canvas.yview()[0]
            self._pages[self._active_page].pack_forget()
        self._active_page = page_key
        self._heading.configure(text=_PAGES[page_key])
        page.pack(fill="x", padx=(self._dp(26), self._dp(22)))
        for key, item in self._nav_buttons.items():
            item.selected = key == page_key
            item.redraw()
        self._scroll_canvas.update_idletasks()
        self._scroll_canvas.yview_moveto(self._scroll_positions.get(page_key, 0))

    def _panel(self, parent, title, note="", action=None):
        dp = self._dp
        panel = Surface(parent, dp, padding=(18, 10 if self._compact else 15))
        panel.pack(fill="x", pady=(0, dp(10 if self._compact else 14)))
        head = tk.Frame(panel.body, bg=CARD)
        head.pack(fill="x", pady=(0, dp(4 if self._compact else 8)))
        if action:
            label, fn = action
            Control(head, dp, label, fn, "link", width=105, height=34).pack(side="right")
        self._label(head, title, 12, True).pack(side="left")
        if note:
            self._hint(panel.body, note)
        return panel.body

    def _hint(self, parent, message):
        label = self._label(parent, message, 9, fg=SUB, wrap=True)
        label.pack(fill="x", pady=(self._dp(1), self._dp(3)) if self._compact else (self._dp(2), self._dp(5)))
        return label

    def _row(self, parent, label):
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=self._dp(5))
        self._label(row, label).pack(side="left", padx=(0, self._dp(14)))
        return row

    def _field(self, parent, label, var, *, choices=None, readonly=False, secret=None, hint=None):
        dp = self._dp
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=dp(3 if self._compact else 5))
        row.grid_columnconfigure(0, minsize=dp(113))
        row.grid_columnconfigure(1, weight=1)
        self._label(row, label).grid(row=0, column=0, sticky="w")
        if choices is not None:
            widget = ttk.Combobox(row, textvariable=var, values=choices, font=font(),
                                  width=1, state="readonly" if readonly else "normal", style="VT.TCombobox")
            widget.grid(row=0, column=1, sticky="ew")
            widget.bind("<MouseWheel>", self._on_mousewheel)
        else:
            surface = Surface(row, dp, padding=(11, 8), radius=9, border=BORDER)
            surface.grid(row=0, column=1, sticky="ew")
            widget = tk.Entry(surface.body, textvariable=var, font=font(), width=1,
                              relief="flat", bd=0, fg=INK, bg=CARD, insertbackground=JADE,
                              selectbackground=JADE, selectforeground=CARD, show="●" if secret else "")
            widget.pack(fill="x")
            widget.bind("<FocusIn>", lambda e: surface.outline(JADE))
            widget.bind("<FocusOut>", lambda e: surface.outline(BORDER))
        if secret:
            button = Control(row, dp, "显示", lambda: self._toggle_key(secret), "link", width=60, height=38)
            button.grid(row=0, column=2, padx=(dp(4), 0))
            self._keys[secret] = (widget, button)
        self._fields[str(var)] = widget
        if hint:
            self._hint(parent, hint)
        return widget

    def _toggle(self, parent, title, var, note="", *, availability=None):
        dp = self._dp
        row = tk.Frame(parent, bg=CARD)
        row.pack(fill="x", pady=dp(7))
        def flip():
            if availability is None or availability[1]():
                var.set(not var.get())
        button = Control(row, dp, title, flip, "switch", width=49, height=31, variable=var)
        button.pack(side="right", padx=(dp(14), 0))
        label = self._label(row, title, wrap=True)
        label.pack(fill="x")
        label.bind("<Button-1>", lambda e: flip())
        label.configure(cursor="hand2")
        if note:
            self._label(row, note, 9, fg=SUB, wrap=True).pack(fill="x", pady=(dp(3), 0))
        self._watch(var, lambda *_: button.redraw())
        if availability:
            source, is_available = availability

            def refresh(*_):
                active = is_available()
                button.configure(takefocus=int(active), cursor="hand2" if active else "arrow",
                                 state="normal" if active else "disabled")
                label.configure(fg=INK if active else SUB, cursor="hand2" if active else "arrow")
                button.redraw()
            self._watch(source, refresh)
            refresh()

    def _text(self, parent, value, height=6):
        dp = self._dp
        surface = Surface(parent, dp, padding=(10, 9), radius=10, border=BORDER)
        surface.pack(fill="x", pady=dp(4))
        widget = tk.Text(surface.body, height=height, width=1, wrap="char", font=font(),
                         bg=CARD, fg=INK, insertbackground=JADE, selectbackground=JADE,
                         selectforeground=CARD, undo=True, bd=0, highlightthickness=0,
                         spacing1=dp(2), spacing3=dp(2))
        scroll = ttk.Scrollbar(surface.body, style="VT.Vertical.TScrollbar", command=widget.yview)
        widget.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        widget.pack(fill="x", expand=True)
        widget.insert("1.0", value)
        widget.edit_reset()
        self._text_before[widget] = widget.get("1.0", "end-1c")
        widget.edit_modified(False)
        widget.bind("<<Modified>>", self._text_edited)
        widget.bind("<FocusIn>", lambda e: surface.outline(JADE))
        widget.bind("<FocusOut>", lambda e: surface.outline(BORDER))
        widget.bind("<Tab>", lambda e: e.widget.tk_focusNext().focus_set() or "break")
        widget.bind("<Shift-Tab>", lambda e: e.widget.tk_focusPrev().focus_set() or "break")
        def scroll_text(event):
            first, last = widget.yview()
            if (event.delta > 0 and first <= 0) or (event.delta < 0 and last >= 1):
                return self._scroll(event.delta)
        widget.bind("<MouseWheel>", scroll_text)
        return widget

    def _build_models_page(self, parent):
        dp = self._dp
        panel = self._panel(parent, "转写服务", action=("＋ 新增供应商", lambda: self._provider_forms.add()))
        cards = tk.Frame(panel, bg=CARD)
        cards.pack(fill="x", padx=0)
        self._key_vars = {name: getattr(self, f"_{name}_key_var") for name in _PROVIDERS}
        for column, (key, (name, _)) in enumerate(_PROVIDERS.items()):
            cards.columnconfigure(column, weight=1, uniform="service")
            item = Control(cards, dp, name, lambda k=key: self._pick_provider(k), "choice",
                           height=66 if self._compact else 70)
            item.grid(row=0, column=column, sticky="ew", padx=(0 if column == 0 else dp(8), 0))
            self._providers[key] = item
            self._watch(self._key_vars[key], lambda *_: self._show_key_status())

        self._provider_forms = manager = ProviderForms(self, panel, _PROVIDERS)
        for key, (_, env) in _PROVIDERS.items():
            box = self._forms[key] = tk.Frame(panel, bg=CARD)
            self._field(box, "API 密钥", self._key_vars[key], secret=key,
                        hint=f"留空时读取 {env[0]}。在此输入的密钥会以明文保存到本机配置文件。")
            tk.Frame(box, bg=LINE, height=dp(1)).pack(fill="x", pady=(dp(4 if self._compact else 8), dp(2)))
            manager.catalog_row(key, box)
            if key == "deepseek":
                manager.model_field(key, box, "润色模型", self._deepseek_chat_model_var, "text", ("deepseek-chat",))
                self._field(box, "润色字数阈值", self._deepseek_min_chars_var,
                            hint="语音识别使用固定接口。没有上下文时，超过该字数才会润色。")
            elif key == "bailian":
                manager.model_field(key, box, "语音模型", self._bailian_model_var, "audio", _BAILIAN_MODELS)
                manager.model_field(key, box, "二段润色模型", self._bailian_polish_model_var, "text")
                self._hint(box, "留空时只使用语音模型。填写后，智能润色模式可额外调用一次文本模型。")
            else:
                manager.model_field(key, box, "语音模型", self._gemini_model_var, "audio", _GEMINI_MODELS)
            self._advanced(box, key)

        modes = tk.Frame(self._panel(parent, "转写模式"), bg=CARD)
        modes.pack(fill="x")
        for i, (key, title, note) in enumerate((
            ("smart", "智能润色", "去除口头禅，修正口误，补齐标点"),
            ("verbatim", "忠实逐字", "保留原话，只补充必要标点"),
        )):
            modes.columnconfigure(i, weight=1, uniform="mode")
            item = Control(modes, dp, title, lambda k=key: self._pick_mode(k), "choice",
                           subtitle=note, height=66 if self._compact else 72)
            item.grid(row=0, column=i, sticky="ew", padx=(dp(8) if i else 0, 0))
            self._modes[key] = item

    def _advanced(self, box, key):
        dp = self._dp
        details = tk.Frame(box, bg=CARD)
        def expand():
            if details.winfo_manager():
                details.pack_forget()
                button.title = "接口与高级参数  ＋"
            else:
                details.pack(fill="x")
                button.title = "收起参数  −"
            button.redraw()

        button = Control(box, dp, "接口与高级参数  ＋", expand, "link", width=150, height=36)
        self._advanced_panels[key] = (details, button)
        button.pack(anchor="w", pady=(dp(2 if self._compact else 4), 0))
        url = self._provider_forms.urls[key]
        self._field(details, "接口地址", url)
        Control(details, dp, "恢复官方接口", lambda: url.set(BASE_URLS[key]), "link", width=116,
                height=34).pack(anchor="e")
        if key == "bailian":
            self._field(details, "语种提示", self._bailian_lang_var)

    def _show_key_status(self):
        for key, card in self._providers.items():
            raw = self._key_vars[key].get().strip()
            source = self._config.resolve_api_key(raw, _PROVIDERS[key][1])
            if not source:
                card.subtitle = "未找到环境变量" if raw else "待填写密钥"
            elif not raw or raw.startswith("${"):
                card.subtitle = "已读取环境变量"
            else:
                card.subtitle = "已填写密钥"
            card.selected = key == self._provider_var.get()
            card.redraw()

    def _pick_provider(self, code: str):
        self._mask_keys()
        self._provider_var.set(code)
        for key, frame in self._forms.items():
            if key == code:
                frame.pack(fill="x", pady=(self._dp(9), 0))
            else:
                frame.pack_forget()
        self._show_key_status()
        self._provider_forms.selected(code)

    def _pick_mode(self, mode: str):
        self._mode_var.set(mode)
        for name, card in self._modes.items():
            card.selected = name == mode
            card.redraw()

    def _toggle_key(self, provider):
        widget, button = self._keys[provider]
        show = bool(widget.cget("show"))
        self._mask_keys()
        if show:
            widget.configure(show="")
            button.title = "隐藏"
            button.redraw()

    def _mask_keys(self):
        for widget, button in self._keys.values():
            if not widget.cget("show"):
                widget.configure(show="●")
                button.title = "显示"
                button.redraw()

    def _on_focus_out(self, event):
        if event.widget == self._win:
            self._mask_keys()

    def _record_shortcut(self, mouse=False):
        if self._shortcut_dialog:
            return
        if not self._hotkey_listener:
            messagebox.showwarning("无法录制", "请在运行中的 VoiceType 里录制快捷键。", parent=self._win)
            return
        dialog = self._shortcut_dialog = ShortcutDialog(self, mouse)
        try:
            dialog.open()
        except Exception as exc:
            dialog.close()
            messagebox.showerror("无法录制快捷键", str(exc), parent=self._win)

    def _build_input_page(self, parent):
        panel = self._panel(parent, "按住说话", "按下开始录音，松开结束。可以同时设置一个键盘快捷键和一个鼠标侧键。")
        keyboard = self._field(panel, "键盘快捷键", self._hotkey_var,
                               choices=[display_hotkey(name) for name in _HOTKEY_PRESETS])
        Control(keyboard.master, self._dp, "录制快捷键", self._record_shortcut, "link",
                width=102, height=38).grid(row=0, column=2, padx=(self._dp(6), 0))
        hint = self._hint(panel, "")

        def explain(*_):
            try:
                warning = shortcut_warning(self._hotkey_var.get())
            except ValueError:
                warning = ""
            hint.configure(text=warning or "可直接输入 F1–F24、Ctrl + Shift + F8 等，或点击录制。",
                           fg="#96500E" if warning else SUB)
        self._watch(self._hotkey_var, explain)
        explain()
        self._toggle(panel, "拦截单键快捷键的原始功能", self._suppress_hotkey_var,
                     availability=(self._hotkey_var, lambda: "+" not in self._hotkey_var.get()))
        self._toggle(panel, "允许第三方软件模拟的录音快捷键", self._allow_injected_var,
                     "开启后，XMBC 等软件模拟的匹配按键也能启动麦克风。VoiceType 自身的粘贴始终忽略。")
        tk.Frame(panel, bg=LINE, height=self._dp(1)).pack(fill="x", pady=self._dp(10))
        mouse = self._field(panel, "鼠标侧键", self._mouse_hotkey_var,
                            choices=list(MOUSE_LABELS.values()), readonly=True)
        Control(mouse.master, self._dp, "录制侧键", lambda: self._record_shortcut(True), "link",
                width=102, height=38).grid(row=0, column=2, padx=(self._dp(6), 0))
        self._toggle(panel, "拦截所选侧键的后退或前进功能", self._suppress_mouse_var,
                     "未设置时不监听鼠标。若已用 XMBC 把侧键映射为键盘快捷键，请勿重复绑定。",
                     availability=(self._mouse_hotkey_var, lambda: self._mouse_hotkey_var.get() != MOUSE_LABELS[""]))
        audio = self._panel(parent, "录音", "原音和转写保存在本机。成功记录保留最近 50 条，失败录音请手动删除。",
                            action=("录音历史", self._on_history) if self._on_history else None)
        self._toggle(audio, "登录 Windows 时启动", self._autostart_var)
        self._field(audio, "麦克风", self._device_var, choices=[d[0] for d in self._device_choices])
        self._toggle(audio, "快速开麦", self._fast_start_var,
                     "预先准备麦克风，按下快捷键才开始采音。若耳机切换异常，可关闭。")
        self._field(audio, "最短时长（秒）", self._min_dur_var)
        self._field(audio, "最长时长（秒）", self._max_dur_var,
                    hint="到达上限自动结束。长录音按停顿分段上传，每段最多 110 秒，合并后一次上屏。")
        paste = self._panel(parent, "自动粘贴")
        self._field(paste, "恢复延迟（秒）", self._restore_delay_var,
                    hint="粘贴后恢复原剪贴板内容。目标软件响应较慢时可适当增加延迟。")
        self._toggle(paste, "排除剪贴板历史记录", self._exclude_history_var,
                     "取消勾选后，每次成功转写都可用 Win + V 找回，切换窗口也会保留。需开启 Windows 剪贴板历史记录。")

    def _build_context_page(self, parent):
        panel = self._panel(parent, "上下文纠偏", "屏幕文字、近期转写和个人词库可作为纠偏参考，随请求交给所选服务。")
        self._toggle(panel, "使用上下文", self._ctx_enabled_var)
        self._toggle(panel, "读取当前输入框与附近文字", self._ctx_read_uia_var,
                     "通过 Windows 辅助功能读取可访问文本，跳过密码框。")
        self._toggle(panel, "参考同一窗口的近期转写", self._ctx_memory_var, "仅保存在内存中。")
        self._toggle(panel, "有上下文时也润色短句", self._ctx_always_polish_var)
        self._field(panel, "最多参考字数", self._ctx_max_chars_var, hint="可设置 100 至 3000 字，默认 600 字。")
        privacy = self._panel(parent, "隐私黑名单",
                              "窗口标题或进程名包含这些词时，跳过上下文读取。用逗号或换行分隔。",
                              ("恢复默认", self._reset_blacklist))
        blacklist = self._config.context_config.get("privacy_blacklist", DEFAULT_PRIVACY_BLACKLIST)
        self._blacklist_text = self._text(privacy, ", ".join(x for x in blacklist if x.strip()), height=3)
        vocab = self._panel(parent, "个人词库", "每行输入一个常用人名、地名或专业术语。")
        self._vocab_text = self._text(vocab, "\n".join(self._config.custom_vocabulary), height=7)

    def _build_prompts_page(self, parent):
        smart = self._panel(parent, "智能润色", "用于去除口头禅、调整措辞和标点。",
                            ("恢复默认", self._reset_system_prompt))
        self._sys_prompt_text = self._text(smart, str(self._config.data["system_prompt"]), 8)
        verbatim = self._panel(parent, "忠实逐字", "保留说话时的用词和顺序，适用于访谈、引用等场景。",
                               ("恢复默认", self._reset_verbatim_prompt))
        self._verb_prompt_text = self._text(verbatim, str(self._config.data["verbatim_prompt"]), 5)

    def _build_appearance_page(self, parent):
        dp = self._dp
        action = ("预览效果", self._on_preview_capsule) if self._on_preview_capsule else None
        panel = self._panel(parent, "悬浮提示条", action=action)
        stage = Surface(panel, dp, padding=(8, 8), radius=12, border=BACKGROUND, fill=BACKGROUND)
        stage.pack(fill="x", pady=(0, dp(8)))
        self._stage = tk.Canvas(stage.body, width=1, height=dp(140), bg=BACKGROUND, bd=0, highlightthickness=0)
        self._stage.pack(fill="x")
        self._stage.bind("<Configure>", self._draw_preview)
        self._field(panel, "显示位置", self._position_var, choices=[lbl for _, lbl in _POSITION_CHOICES], readonly=True)
        row = self._row(panel, "不透明度")
        value = self._label(row, "", 10, True, JADE)
        value.configure(textvariable=self._opacity_label_var)
        value.pack(side="right", padx=(dp(12), 0))
        self._opacity_scale = PercentScale(row, dp, self._opacity_var, minimum=35)
        self._opacity_scale.pack(fill="x", padx=(dp(32), 0), pady=dp(2))
        self._toggle(panel, "显示实时音量波形", self._show_waveform_var)
        for var in (self._position_var, self._opacity_var, self._show_waveform_var):
            self._watch(var, self._draw_preview)
        action = ("试听起止音", lambda: self._on_preview_sound(self._volume_var.get())) if self._on_preview_sound else None
        audio = self._panel(parent, "提示音", action=action)
        self._toggle(audio, "播放提示音", self._sound_enabled_var, "开始录音、结束录音和转写失败时发声。")
        row = self._row(audio, "起止音量")
        percent = self._label(row, "", 10, True, JADE)
        percent.configure(width=5, anchor="e")
        percent.pack(side="right", padx=(dp(12), 0))
        def update_volume(*_):
            percent.configure(text=f"{round(self._volume_var.get() * 100)}%")
        self._watch(self._volume_var, update_volume)
        update_volume()
        self._volume_scale = PercentScale(row, dp, self._volume_var)
        self._volume_scale.pack(fill="x", padx=(dp(20), 0), pady=dp(2))
        self._hint(audio, "只调整开始和结束两声，试听不会打开麦克风。")

    def draft_appearance(self) -> dict:
        return dict(position=self._position_label_to_code(self._position_var.get()),
                    opacity=round(float(self._opacity_var.get()), 2),
                    show_waveform=self._show_waveform_var.get())

    def _draw_preview(self, *_):
        dp, canvas = self._dp, self._stage
        draft = self.draft_appearance()
        self._opacity_label_var.set(f"{round(draft['opacity'] * 100)}%")
        canvas.delete("all")
        w, h = canvas.winfo_width(), canvas.winfo_height()
        if w <= 1:
            return
        length, height = dp(230 if draft["show_waveform"] else 178), dp(50)
        pos = draft["position"]
        x = (w-length)/2 if pos.endswith("center") else w-length-dp(16)
        y = dp(14) if pos.startswith("top") else h-height-dp(14)
        cy = y + height/2
        alpha = draft["opacity"]
        def blend(hex_color):
            return "#" + "".join(f"{round(int(hex_color[i:i+2], 16)*alpha + (1-alpha)*244):02x}"
                                 for i in (1, 3, 5))
        rounded(canvas, x, y, length, height, height/2, blend(INK))
        r = dp(5)
        canvas.create_oval(x+dp(21)-r, cy-r, x+dp(21)+r, cy+r, fill=blend("#FF704D"), outline="")
        canvas.create_text(x+dp(37), cy, text="正在聆听", anchor="w", fill=CARD, font=font(11, True))
        canvas.create_text(x+dp(118), cy, text="0:08", anchor="w", fill=blend("#D4DFE1"), font=font(10))
        if draft["show_waveform"]:
            for i, n in enumerate((6, 12, 19, 10, 7)):
                px = x + dp(171 + i*8)
                canvas.create_line(px, cy-dp(n/2), px, cy+dp(n/2), fill=blend(MINT), width=dp(3), capstyle="round")

    def _reset_blacklist(self) -> None:
        self._ensure_page("context")
        self._blacklist_text.replace("1.0", "end-1c", ", ".join(DEFAULT_PRIVACY_BLACKLIST))

    def _reset_system_prompt(self) -> None:
        self._ensure_page("prompts")
        self._sys_prompt_text.delete("1.0", "end")
        self._sys_prompt_text.insert("1.0", DEFAULT_SYSTEM_PROMPT)

    def _reset_verbatim_prompt(self) -> None:
        self._ensure_page("prompts")
        self._verb_prompt_text.delete("1.0", "end")
        self._verb_prompt_text.insert("1.0", DEFAULT_VERBATIM_PROMPT)

    @staticmethod
    def _position_code_to_label(code: str) -> str:
        for c, lbl in _POSITION_CHOICES:
            if c == code:
                return lbl
        return _POSITION_CHOICES[0][1]

    @staticmethod
    def _position_label_to_code(label: str) -> str:
        for c, lbl in _POSITION_CHOICES:
            if lbl == label or c == label:
                return c
        return "bottom_center"

    def _resolve_selected_device(self) -> int | str | None:
        selected = self._device_var.get().strip()
        for lbl, val in self._device_choices:
            if lbl == selected:
                return val
        return selected or None

    def _invalid(self, page, variable, reason):
        self._select_page(page)
        widget = self._fields.get(str(variable))
        if widget:
            widget.focus_set()
            widget.selection_range(0, "end")
        messagebox.showerror("请检查设置", reason, parent=self._win)

    def _save_and_apply(self):
        if self._shortcut_dialog:
            return
        hotkey_str = self._hotkey_var.get().strip().lower()
        if not hotkey_str:
            return self._invalid("input", self._hotkey_var, "请填写按住说话的快捷键。")
        try:
            hotkey_str = normalize_hotkey(hotkey_str)
            if hotkey_str != self._initial["hotkey"] and reserved_shortcut(hotkey_str):
                return self._invalid("input", self._hotkey_var, shortcut_warning(hotkey_str))
        except ValueError as exc:
            return self._invalid("input", self._hotkey_var, str(exc))

        try:
            mouse_hotkey = normalize_mouse(self._mouse_hotkey_var.get())
        except ValueError as exc:
            return self._invalid("input", self._mouse_hotkey_var, str(exc))

        values = []
        for page, var, parse, low, high, reason in (
            ("input", self._min_dur_var, float, 0.05, math.inf, "最短录音时长至少为 0.05 秒。"),
            ("input", self._max_dur_var, float, 5, math.inf, "最长录音时长至少为 5 秒。"),
            ("input", self._restore_delay_var, float, 0, math.inf, "剪贴板恢复延迟必须为非负秒数。"),
            ("models", self._deepseek_min_chars_var, int, 0, math.inf, "润色字数阈值必须是非负整数。"),
            ("context", self._ctx_max_chars_var, int, 100, 3000, "上下文字数必须是 100 至 3000 的整数。"),
        ):
            try:
                value = parse(var.get().strip())
                if not math.isfinite(value) or not low <= value <= high:
                    raise ValueError
            except (ValueError, OverflowError):
                if page == "models":
                    self._pick_provider("deepseek")
                return self._invalid(page, var, reason)
            values.append(value)
        min_dur, max_dur, restore_delay, polish_min_chars, ctx_max_chars = values
        if min_dur >= max_dur:
            return self._invalid("input", self._min_dur_var, "最短录音时长必须小于最长录音时长。")

        profiles = self._provider_forms.validate()
        if profiles is None:
            return
        addresses = {}
        for provider in _PROVIDERS:
            field = self._provider_forms.urls[provider]
            url = field.get().strip()
            initial_url = self._initial["providers"][provider].get("base_url")
            try:
                addresses[provider] = url if url and url == initial_url else normalized_base(provider, url)
            except ValueError as exc:
                self._pick_provider(provider)
                panel, button = self._advanced_panels[provider]
                if not panel.winfo_manager():
                    button.invoke()
                return self._invalid("models", field, str(exc))

        # 托盘支持在本窗口打开时切换这三项。其他外部改动不应被旧表单覆盖。
        expected = copy.deepcopy(self._initial)
        for name in ("provider", "mode"):
            expected[name] = self._config.data[name]
        expected["context"]["enabled"] = self._config.data["context"]["enabled"]
        if expected != self._config.data:
            messagebox.showerror("配置已更新", "请关闭并重新打开设置，以免覆盖外部更改。", parent=self._win)
            return
        data = copy.deepcopy(self._config.data)
        data["provider"] = self._provider_var.get()
        data["mode"] = self._mode_var.get()
        data["hotkey"] = hotkey_str
        data["suppress_hotkey"] = bool(self._suppress_hotkey_var.get())
        data["allow_injected_hotkey"] = self._allow_injected_var.get()
        data["mouse_hotkey"] = mouse_hotkey
        data["suppress_mouse_hotkey"] = self._suppress_mouse_var.get()
        data["min_duration_seconds"] = min_dur
        data["max_duration_seconds"] = max_dur
        data["clipboard_restore_delay"] = restore_delay
        data["exclude_from_clipboard_history"] = bool(self._exclude_history_var.get())

        if "prompts" in self._pages:
            data["system_prompt"] = self._sys_prompt_text.get("1.0", "end").strip()
            data["verbatim_prompt"] = self._verb_prompt_text.get("1.0", "end").strip()
        if "context" in self._pages:
            raw_vocab_lines = self._vocab_text.get("1.0", "end").splitlines()
            data["custom_vocabulary"] = [line.strip() for line in raw_vocab_lines if line.strip()]

        data.setdefault("audio", {})["device"] = self._resolve_selected_device()
        data["audio"]["fast_start"] = bool(self._fast_start_var.get())

        ui_cfg = data.setdefault("ui", {})
        ui_cfg["position"] = self._position_label_to_code(self._position_var.get())
        ui_cfg["opacity"] = round(float(self._opacity_var.get()), 2)
        ui_cfg["show_waveform"] = bool(self._show_waveform_var.get())

        data.setdefault("sound_feedback", {})["enabled"] = bool(self._sound_enabled_var.get())
        data["sound_feedback"]["volume"] = round(self._volume_var.get(), 2)

        ctx_cfg = data.setdefault("context", {})
        ctx_cfg["enabled"] = bool(self._ctx_enabled_var.get())
        ctx_cfg["read_uia"] = bool(self._ctx_read_uia_var.get())
        ctx_cfg["use_session_memory"] = bool(self._ctx_memory_var.get())
        ctx_cfg["always_polish_with_context"] = bool(self._ctx_always_polish_var.get())
        ctx_cfg["max_chars"] = ctx_max_chars
        if "context" in self._pages:
            raw_bl = self._blacklist_text.get("1.0", "end-1c").replace("，", ",").replace("\n", ",")
            ctx_cfg["privacy_blacklist"] = [tok.strip() for tok in raw_bl.split(",") if tok.strip()]

        providers = data.setdefault("providers", {})
        for name in self._provider_forms.original:
            providers.pop(name, None)
        providers.update(profiles)
        b_cfg = providers.setdefault("bailian", {})
        b_cfg["api_key"] = self._bailian_key_var.get().strip()
        b_cfg["model"] = self._bailian_model_var.get().strip() or "qwen-audio-3.1-asr-flash"
        b_cfg["base_url"] = addresses["bailian"]
        b_cfg["language"] = self._bailian_lang_var.get().strip()
        b_cfg["polish_model"] = self._bailian_polish_model_var.get().strip()

        g_cfg = providers.setdefault("gemini", {})
        g_cfg["api_key"] = self._gemini_key_var.get().strip()
        g_cfg["base_url"] = addresses["gemini"]
        g_cfg["model"] = self._gemini_model_var.get().strip() or "gemini-helium"

        d_cfg = providers.setdefault("deepseek", {})
        d_cfg["api_key"] = self._deepseek_key_var.get().strip()
        d_cfg["base_url"] = addresses["deepseek"]
        d_cfg["chat_model"] = self._deepseek_chat_model_var.get().strip() or "deepseek-chat"
        d_cfg["polish_min_chars"] = polish_min_chars

        # 只覆盖本次明确修改的值。保留打开窗口后经托盘修改的运行选项。
        latest = self._config.data
        for name in ("provider", "mode"):
            if data[name] == self._initial[name] and (name != "provider" or latest[name] in providers):
                data[name] = latest[name]
        if ctx_cfg["enabled"] == self._initial["context"]["enabled"]:
            ctx_cfg["enabled"] = latest["context"]["enabled"]
        try:
            self._config.data = data
            self._config.save()
        except Exception as exc:
            self._config.data = latest
            messagebox.showerror("保存失败", f"写入配置文件失败：\n{exc}", parent=self._win)
            return

        desired_autostart = bool(self._autostart_var.get())
        if desired_autostart != self._initial_autostart and desired_autostart != is_autostart_enabled():
            ok, msg = set_autostart(desired_autostart)
            if not ok:
                messagebox.showwarning("开机自启提示", msg, parent=self._win)

        try:
            self._on_saved()
        except Exception as exc:
            logger.exception("应用设置时发生异常")
            messagebox.showwarning("应用异常", f"配置已保存，但热重载时出现异常：\n{exc}", parent=self._win)
            return

        self.close()
