"""VoiceType 现代侧边栏可视化设置窗口：支持卡片切换模型后端、API Key、上下文纠偏、词库、悬浮条预览与开机自启。"""

from __future__ import annotations

import logging
import os
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Callable

import sounddevice as sd
from PIL import ImageTk

from config import ConfigManager, DEFAULT_SYSTEM_PROMPT, DEFAULT_VERBATIM_PROMPT
from context_reader import DEFAULT_PRIVACY_BLACKLIST
from hotkey import parse_hotkey_spec
from startup import is_autostart_enabled, set_autostart

logger = logging.getLogger(__name__)

# 极简高级黑白灰配色体系（Linear / Apple 风格，克制中性）
_C_BG = "#FAFAFA"
_C_SIDEBAR = "#F4F4F5"
_C_CARD = "#FFFFFF"
_C_BORDER = "#E4E4E7"
_C_INPUT_BORDER = "#D4D4D8"
_C_ACCENT = "#18181B"
_C_ACCENT_HOVER = "#27272A"
_C_ACCENT_SOFT = "#F4F4F5"
_C_ACCENT_BORDER = "#18181B"
_C_TEXT = "#09090B"
_C_TEXT_SEC = "#52525B"
_C_TEXT_MUTED = "#71717A"
_C_GREEN_BG = "#ECFDF5"
_C_GREEN_FG = "#059669"
_C_TAG_BG = "#F4F4F5"

_FONT = "Microsoft YaHei UI"

_POSITION_CHOICES = (
    ("bottom_center", "底部居中（推荐）"),
    ("bottom_right", "屏幕右下角"),
    ("top_center", "顶部居中"),
    ("top_right", "屏幕右上角"),
)

_HOTKEY_PRESETS = ("alt_r", "f2", "f8", "ctrl_r", "caps_lock", "ctrl+alt")
_BAILIAN_MODELS = ("qwen-audio-3.1-asr-flash", "qwen3-asr-flash")
_GEMINI_MODELS = ("gemini-helium", "gemini-transcribe-1", "gemini-4-hydrogen")

_PROVIDER_CARDS_META = (
    ("deepseek", "DeepSeek", "ASR + 对话纠偏", "推荐 · 响应快", ("DEEPSEEK_API_KEY",)),
    ("bailian", "阿里云百炼", "Qwen Audio / ASR", "国内直连稳定", ("DASHSCOPE_API_KEY", "BAILIAN_API_KEY")),
    ("gemini", "Google Gemini", "Helium 一步润色", "多语种上下文强", ("GEMINI_API_KEY", "GOOGLE_API_KEY")),
)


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
    ) -> None:
        self._root = root
        self._config = config_manager
        self._on_saved = on_saved
        self._on_preview_capsule = on_preview_capsule
        self._icon_image_factory = icon_image_factory

        self._win: tk.Toplevel | None = None
        self._icon_photo: ImageTk.PhotoImage | None = None
        self._brand_photo: ImageTk.PhotoImage | None = None
        self._device_choices: list[tuple[str, int | str | None]] = []
        self._nav_buttons: dict[str, tuple[tk.Frame, tk.Frame, tk.Label]] = {}
        self._pages: dict[str, tk.Frame] = {}
        self._provider_card_widgets: dict[str, dict[str, tk.Widget]] = {}
        self._mode_card_widgets: dict[str, dict[str, tk.Widget]] = {}
        self._active_page: str = "models"

    def open(self) -> None:
        if self._win is not None and self._win.winfo_exists():
            self._win.deiconify()
            self._win.lift()
            self._win.focus_force()
            return
        self._build_window()

    def close(self) -> None:
        if self._win is not None and self._win.winfo_exists():
            try:
                self._win.destroy()
            except Exception:
                pass
        self._win = None
        self._nav_buttons.clear()
        self._pages.clear()
        self._provider_card_widgets.clear()
        self._mode_card_widgets.clear()

    # ---- 基础 UI 构造组件 ----

    def _make_card(self, parent: tk.Widget, title: str, subtitle: str = "") -> tk.Frame:
        outer = tk.Frame(
            parent,
            bg=_C_CARD,
            highlightbackground=_C_BORDER,
            highlightthickness=1,
            bd=0,
        )
        outer.pack(fill="x", pady=(0, 14))
        inner = tk.Frame(outer, bg=_C_CARD, padx=18, pady=15)
        inner.pack(fill="both", expand=True)

        tk.Label(
            inner,
            text=title,
            bg=_C_CARD,
            fg=_C_TEXT,
            font=(_FONT, 10, "bold"),
            anchor="w",
        ).pack(fill="x")
        if subtitle:
            tk.Label(
                inner,
                text=subtitle,
                bg=_C_CARD,
                fg=_C_TEXT_MUTED,
                font=(_FONT, 8),
                anchor="w",
            ).pack(fill="x", pady=(2, 10))
        else:
            tk.Frame(inner, bg=_C_CARD, height=8).pack(fill="x")
        body = tk.Frame(inner, bg=_C_CARD)
        body.pack(fill="both", expand=True)
        return body

    def _make_entry(
        self,
        parent: tk.Widget,
        textvariable: tk.Variable,
        show: str = "",
        width: int = 28,
    ) -> tuple[tk.Frame, tk.Entry]:
        wrap = tk.Frame(
            parent,
            bg=_C_CARD,
            highlightbackground=_C_INPUT_BORDER,
            highlightcolor=_C_ACCENT,
            highlightthickness=1,
            bd=0,
        )
        entry = tk.Entry(
            wrap,
            textvariable=textvariable,
            show=show,
            width=width,
            bg=_C_CARD,
            fg=_C_TEXT,
            insertbackground=_C_ACCENT,
            relief="flat",
            bd=0,
            font=(_FONT, 9),
        )
        entry.pack(fill="both", expand=True, padx=9, pady=6)
        entry.bind("<FocusIn>", lambda _e: wrap.configure(highlightbackground=_C_ACCENT))
        entry.bind("<FocusOut>", lambda _e: wrap.configure(highlightbackground=_C_INPUT_BORDER))
        return wrap, entry

    def _make_text_area(self, parent: tk.Widget, height: int = 6) -> tuple[tk.Frame, tk.Text]:
        wrap = tk.Frame(
            parent,
            bg=_C_CARD,
            highlightbackground=_C_INPUT_BORDER,
            highlightthickness=1,
            bd=0,
        )
        sb = ttk.Scrollbar(wrap, orient="vertical")
        txt = tk.Text(
            wrap,
            height=height,
            bg=_C_CARD,
            fg=_C_TEXT,
            insertbackground=_C_ACCENT,
            relief="flat",
            bd=0,
            wrap="word",
            font=(_FONT, 9),
            padx=10,
            pady=8,
            yscrollcommand=sb.set,
        )
        sb.configure(command=txt.yview)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)
        txt.bind("<FocusIn>", lambda _e: wrap.configure(highlightbackground=_C_ACCENT))
        txt.bind("<FocusOut>", lambda _e: wrap.configure(highlightbackground=_C_INPUT_BORDER))
        return wrap, txt

    def _make_button(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], None],
        variant: str = "secondary",
        padx: int = 16,
        pady: int = 7,
    ) -> tk.Label:
        styles = {
            "primary": (_C_ACCENT, "#FFFFFF", _C_ACCENT_HOVER, _C_ACCENT),
            "soft": ("#FFFFFF", _C_TEXT, "#F4F4F5", _C_INPUT_BORDER),
            "secondary": ("#F4F4F5", _C_TEXT_SEC, "#E4E4E7", _C_BORDER),
        }
        bg, fg, hover_bg, border = styles.get(variant, styles["secondary"])
        btn = tk.Label(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            font=(_FONT, 9, "bold" if variant == "primary" else "normal"),
            padx=padx,
            pady=pady,
            cursor="hand2",
            highlightbackground=border,
            highlightthickness=1 if variant != "primary" else 0,
        )
        btn.bind("<Enter>", lambda _e: btn.configure(bg=hover_bg))
        btn.bind("<Leave>", lambda _e: btn.configure(bg=bg))
        btn.bind("<Button-1>", lambda _e: command())
        return btn

    def _make_checkbox(self, parent: tk.Widget, text: str, variable: tk.BooleanVar) -> tk.Checkbutton:
        return tk.Checkbutton(
            parent,
            text=text,
            variable=variable,
            bg=_C_CARD,
            activebackground=_C_CARD,
            fg=_C_TEXT,
            activeforeground=_C_TEXT,
            selectcolor=_C_CARD,
            font=(_FONT, 9),
            cursor="hand2",
            anchor="w",
        )

    # ---- 主窗口组装 ----

    def _build_window(self) -> None:
        win = tk.Toplevel(self._root)
        win.title("VoiceType 设置")
        win.configure(bg=_C_BG)
        win.minsize(780, 620)
        win.protocol("WM_DELETE_WINDOW", self.close)
        self._win = win

        # 窗口图标与侧边栏品牌图标
        if self._icon_image_factory is not None:
            try:
                pil_img = self._icon_image_factory("idle")
                self._icon_photo = ImageTk.PhotoImage(pil_img)  # type: ignore[arg-type]
                win.iconphoto(False, self._icon_photo)
                brand_resized = pil_img.resize((30, 30))  # type: ignore[attr-defined]
                self._brand_photo = ImageTk.PhotoImage(brand_resized)
            except Exception:
                pass

        # 居中显示
        win_w, win_h = 840, 660
        scr_w = win.winfo_screenwidth()
        scr_h = win.winfo_screenheight()
        pos_x = max(20, (scr_w - win_w) // 2)
        pos_y = max(20, (scr_h - win_h) // 2 - 20)
        win.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")

        # 美化下拉框 / 滚动条 ttk 样式
        style = ttk.Style(win)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Modern.TCombobox",
            fieldbackground=_C_CARD,
            background="#F1F5F9",
            bordercolor=_C_INPUT_BORDER,
            arrowcolor=_C_TEXT_SEC,
            padding=5,
            font=(_FONT, 9),
        )
        style.configure("Modern.Horizontal.TScale", background=_C_CARD, troughcolor="#E2E8F0")

        # 绑定当前配置到变量
        self._init_vars()

        # 整体上下结构：主体（左导航 + 右内容） + 底部固定保存栏
        body = tk.Frame(win, bg=_C_BG)
        body.pack(fill="both", expand=True)

        # ---- 左侧导航栏 ----
        sidebar = tk.Frame(body, bg=_C_SIDEBAR, width=196)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        tk.Frame(body, bg=_C_BORDER, width=1).pack(side="left", fill="y")

        brand = tk.Frame(sidebar, bg=_C_SIDEBAR, padx=16, pady=18)
        brand.pack(fill="x")
        if self._brand_photo is not None:
            tk.Label(brand, image=self._brand_photo, bg=_C_SIDEBAR).pack(side="left", padx=(0, 10))
        brand_txt = tk.Frame(brand, bg=_C_SIDEBAR)
        brand_txt.pack(side="left")
        tk.Label(brand_txt, text="VoiceType", bg=_C_SIDEBAR, fg=_C_TEXT, font=(_FONT, 12, "bold")).pack(anchor="w")
        tk.Label(brand_txt, text="全局语音转文字", bg=_C_SIDEBAR, fg=_C_TEXT_MUTED, font=(_FONT, 8)).pack(anchor="w")

        nav_items = [
            ("models", "模型与密钥"),
            ("context", "上下文与词库"),
            ("prompts", "润色提示词"),
            ("appearance", "录音与外观"),
        ]
        nav_wrap = tk.Frame(sidebar, bg=_C_SIDEBAR, padx=10)
        nav_wrap.pack(fill="x", pady=(4, 0))
        for key, label in nav_items:
            row = tk.Frame(nav_wrap, bg=_C_SIDEBAR, cursor="hand2")
            row.pack(fill="x", pady=3)
            bar = tk.Frame(row, bg=_C_SIDEBAR, width=3)
            bar.pack(side="left", fill="y", pady=5)
            lbl = tk.Label(
                row,
                text=label,
                bg=_C_SIDEBAR,
                fg=_C_TEXT_SEC,
                font=(_FONT, 9),
                anchor="w",
                padx=12,
                pady=9,
                cursor="hand2",
            )
            lbl.pack(side="left", fill="x", expand=True)
            for w in (row, bar, lbl):
                w.bind("<Button-1>", lambda _e, k=key: self._select_page(k))
            self._nav_buttons[key] = (row, bar, lbl)

        # 侧边栏底部快捷体验与路径信息
        sb_footer = tk.Frame(sidebar, bg=_C_SIDEBAR, padx=14, pady=14)
        sb_footer.pack(side="bottom", fill="x")
        if self._on_preview_capsule is not None:
            preview_btn = self._make_button(
                sb_footer,
                "预览悬浮提示条",
                self._on_preview_capsule,
                variant="soft",
                padx=10,
                pady=6,
            )
            preview_btn.pack(fill="x", pady=(0, 10))
        tk.Label(
            sb_footer,
            text=f"快捷键：{self._config.data.get('hotkey', 'alt_r')}\n保存即热重载生效",
            bg=_C_SIDEBAR,
            fg=_C_TEXT_MUTED,
            font=(_FONT, 8),
            justify="left",
            anchor="w",
        ).pack(fill="x")

        # ---- 右侧可滚动内容区 ----
        right_shell = tk.Frame(body, bg=_C_BG)
        right_shell.pack(side="left", fill="both", expand=True)

        self._scroll_canvas = tk.Canvas(right_shell, bg=_C_BG, highlightthickness=0, bd=0)
        vbar = ttk.Scrollbar(right_shell, orient="vertical", command=self._scroll_canvas.yview)
        self._scroll_canvas.configure(yscrollcommand=vbar.set)
        vbar.pack(side="right", fill="y")
        self._scroll_canvas.pack(side="left", fill="both", expand=True)

        self._content_host = tk.Frame(self._scroll_canvas, bg=_C_BG, padx=22, pady=18)
        self._canvas_window_id = self._scroll_canvas.create_window(
            (0, 0), window=self._content_host, anchor="nw"
        )
        self._content_host.bind(
            "<Configure>",
            lambda _e: self._scroll_canvas.configure(scrollregion=self._scroll_canvas.bbox("all")),
        )
        self._scroll_canvas.bind(
            "<Configure>",
            lambda e: self._scroll_canvas.itemconfigure(self._canvas_window_id, width=e.width),
        )
        win.bind("<MouseWheel>", self._on_mousewheel)

        # 构建 4 个独立页面
        self._pages["models"] = self._build_models_page(self._content_host)
        self._pages["context"] = self._build_context_page(self._content_host)
        self._pages["prompts"] = self._build_prompts_page(self._content_host)
        self._pages["appearance"] = self._build_appearance_page(self._content_host)

        # ---- 底部固定操作栏 ----
        tk.Frame(win, bg=_C_BORDER, height=1).pack(fill="x")
        footer = tk.Frame(win, bg=_C_CARD, padx=20, pady=12)
        footer.pack(fill="x")
        tk.Label(
            footer,
            text=f"配置路径：{self._config.config_path}",
            bg=_C_CARD,
            fg=_C_TEXT_MUTED,
            font=(_FONT, 8),
        ).pack(side="left")

        self._make_button(footer, "保存并生效", self._save_and_apply, variant="primary", padx=20, pady=7).pack(
            side="right"
        )
        self._make_button(footer, "取消", self.close, variant="secondary", padx=16, pady=7).pack(
            side="right", padx=(0, 10)
        )

        self._select_page("models")
        self._refresh_provider_cards()
        self._refresh_mode_cards()

        win.lift()
        win.focus_force()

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

        self._provider_var = tk.StringVar(value=str(data.get("provider", "bailian")))
        self._mode_var = tk.StringVar(value=str(data.get("mode", "smart")))
        self._hotkey_var = tk.StringVar(value=str(data.get("hotkey", "alt_r")))
        self._suppress_hotkey_var = tk.BooleanVar(value=bool(data.get("suppress_hotkey", True)))
        self._autostart_var = tk.BooleanVar(value=is_autostart_enabled())

        # API Keys & 模型
        self._bailian_key_var = tk.StringVar(value=str(b_cfg.get("api_key", "") or ""))
        self._bailian_model_var = tk.StringVar(value=str(b_cfg.get("model", "qwen-audio-3.1-asr-flash")))
        self._bailian_base_url_var = tk.StringVar(
            value=str(b_cfg.get("base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1"))
        )
        self._bailian_lang_var = tk.StringVar(value=str(b_cfg.get("language", "") or ""))
        self._bailian_polish_model_var = tk.StringVar(value=str(b_cfg.get("polish_model", "") or ""))

        self._gemini_key_var = tk.StringVar(value=str(g_cfg.get("api_key", "") or ""))
        self._gemini_model_var = tk.StringVar(value=str(g_cfg.get("model", "gemini-helium")))

        self._deepseek_key_var = tk.StringVar(value=str(d_cfg.get("api_key", "") or ""))
        self._deepseek_base_url_var = tk.StringVar(value=str(d_cfg.get("base_url", "https://api.deepseek.com")))
        self._deepseek_chat_model_var = tk.StringVar(value=str(d_cfg.get("chat_model", "deepseek-chat")))
        self._deepseek_min_chars_var = tk.StringVar(value=str(d_cfg.get("polish_min_chars", 15)))

        # 上下文感知设置
        self._ctx_enabled_var = tk.BooleanVar(value=bool(ctx_cfg.get("enabled", True)))
        self._ctx_read_uia_var = tk.BooleanVar(value=bool(ctx_cfg.get("read_uia", True)))
        self._ctx_memory_var = tk.BooleanVar(value=bool(ctx_cfg.get("use_session_memory", True)))
        self._ctx_always_polish_var = tk.BooleanVar(value=bool(ctx_cfg.get("always_polish_with_context", True)))
        self._ctx_max_chars_var = tk.StringVar(value=str(ctx_cfg.get("max_chars", 600)))
        blacklist = ctx_cfg.get("privacy_blacklist", list(DEFAULT_PRIVACY_BLACKLIST))
        self._ctx_blacklist_var = tk.StringVar(value=", ".join(str(x) for x in blacklist if str(x).strip()))

        # 录音、剪贴板与外观
        self._min_dur_var = tk.StringVar(value=str(data.get("min_duration_seconds", 0.4)))
        self._max_dur_var = tk.StringVar(value=str(data.get("max_duration_seconds", 120)))
        self._restore_delay_var = tk.StringVar(value=str(data.get("clipboard_restore_delay", 0.3)))
        self._exclude_history_var = tk.BooleanVar(value=bool(data.get("exclude_from_clipboard_history", True)))

        self._position_var = tk.StringVar(
            value=self._position_code_to_label(str(ui_cfg.get("position", "bottom_center")))
        )
        self._opacity_var = tk.DoubleVar(value=float(ui_cfg.get("opacity", 0.94)))
        self._opacity_label_var = tk.StringVar(value=f"{int(round(self._opacity_var.get() * 100))}%")
        self._show_waveform_var = tk.BooleanVar(value=bool(ui_cfg.get("show_waveform", True)))
        self._sound_enabled_var = tk.BooleanVar(value=bool(sound_cfg.get("enabled", True)))

        self._device_choices = _list_input_devices()
        current_dev = audio_cfg.get("device")
        selected_label = self._device_choices[0][0]
        for lbl, val in self._device_choices:
            if val == current_dev:
                selected_label = lbl
                break
        if isinstance(current_dev, str) and current_dev.strip():
            selected_label = current_dev
        self._device_var = tk.StringVar(value=selected_label)

    def _on_mousewheel(self, event: tk.Event) -> None:
        if self._win is None or not self._win.winfo_exists():
            return
        # 若光标正停留在多行 Text 内，让 Text 自己滚动
        if isinstance(event.widget, tk.Text):
            return
        self._scroll_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _select_page(self, page_key: str) -> None:
        self._active_page = page_key
        for key, frame in self._pages.items():
            if key == page_key:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for key, (row, bar, lbl) in self._nav_buttons.items():
            active = key == page_key
            bg = _C_ACCENT_SOFT if active else _C_SIDEBAR
            fg = _C_ACCENT if active else _C_TEXT_SEC
            row.configure(bg=bg)
            bar.configure(bg=_C_ACCENT if active else _C_SIDEBAR)
            lbl.configure(bg=bg, fg=fg, font=(_FONT, 9, "bold" if active else "normal"))
        self._scroll_canvas.yview_moveto(0.0)

    # ---- Page 1: 模型与密钥 ----

    def _build_models_page(self, parent: tk.Frame) -> tk.Frame:
        page = tk.Frame(parent, bg=_C_BG)

        # 1. 可点击模型后端卡片
        card_prov = self._make_card(page, "选择默认语音转写后端", "点击卡片即可切换当前使用的语音大模型服务")
        grid = tk.Frame(card_prov, bg=_C_CARD)
        grid.pack(fill="x")
        for col in range(3):
            grid.columnconfigure(col, weight=1, uniform="prov")

        for col, (code, name, sub, tag, env_names) in enumerate(_PROVIDER_CARDS_META):
            box = tk.Frame(
                grid,
                bg=_C_CARD,
                highlightbackground=_C_BORDER,
                highlightthickness=2,
                padx=12,
                pady=11,
                cursor="hand2",
            )
            box.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 8, 0))

            top_row = tk.Frame(box, bg=_C_CARD, cursor="hand2")
            top_row.pack(fill="x")
            title_lbl = tk.Label(top_row, text=name, bg=_C_CARD, fg=_C_TEXT, font=(_FONT, 10, "bold"), cursor="hand2")
            title_lbl.pack(side="left")
            badge_lbl = tk.Label(
                top_row, text="", bg=_C_CARD, fg=_C_ACCENT, font=(_FONT, 8, "bold"), cursor="hand2"
            )
            badge_lbl.pack(side="right")

            sub_lbl = tk.Label(box, text=sub, bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 8), anchor="w", cursor="hand2")
            sub_lbl.pack(fill="x", pady=(4, 2))
            tag_lbl = tk.Label(box, text=tag, bg=_C_CARD, fg=_C_TEXT_MUTED, font=(_FONT, 8), anchor="w", cursor="hand2")
            tag_lbl.pack(fill="x")

            has_key = bool(self._config.get_api_key(code))
            key_lbl = tk.Label(
                box,
                text="● 密钥已就绪" if has_key else "○ 待填入密钥",
                bg=_C_CARD,
                fg=_C_GREEN_FG if has_key else _C_TEXT_MUTED,
                font=(_FONT, 8),
                anchor="w",
                cursor="hand2",
            )
            key_lbl.pack(fill="x", pady=(6, 0))

            widgets = {
                "box": box,
                "top": top_row,
                "title": title_lbl,
                "badge": badge_lbl,
                "sub": sub_lbl,
                "tag": tag_lbl,
                "key": key_lbl,
            }
            self._provider_card_widgets[code] = widgets
            for w in widgets.values():
                w.bind("<Button-1>", lambda _e, c=code: self._pick_provider(c))

        # 2. 各平台 API Key 与模型参数
        card_keys = self._make_card(
            page,
            "API 密钥与模型配置",
            "留空时自动读取 .env 或系统环境变量；在此填入后点击“保存并生效”会持久化到 config.yaml",
        )
        card_keys.columnconfigure(1, weight=1)

        self._add_secret_row(card_keys, 0, "DeepSeek Key", self._deepseek_key_var, ("DEEPSEEK_API_KEY",))
        tk.Label(card_keys, text="润色触发阈值", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=1, column=0, sticky="w", pady=(3, 12)
        )
        ds_sub = tk.Frame(card_keys, bg=_C_CARD)
        ds_sub.grid(row=1, column=1, columnspan=3, sticky="w", padx=(8, 0), pady=(3, 12))
        w_min, _ = self._make_entry(ds_sub, self._deepseek_min_chars_var, width=6)
        w_min.pack(side="left")
        tk.Label(
            ds_sub,
            text=" 字（无上下文时超过该字数才调用 deepseek-chat；有上下文时短句默认也会纠偏）",
            bg=_C_CARD,
            fg=_C_TEXT_MUTED,
            font=(_FONT, 8),
        ).pack(side="left", padx=(8, 0))

        self._add_secret_row(card_keys, 2, "阿里云百炼 Key", self._bailian_key_var, ("DASHSCOPE_API_KEY", "BAILIAN_API_KEY"))
        tk.Label(card_keys, text="百炼模型名", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=3, column=0, sticky="w", pady=(3, 12)
        )
        b_row = tk.Frame(card_keys, bg=_C_CARD)
        b_row.grid(row=3, column=1, columnspan=3, sticky="w", padx=(8, 0), pady=(3, 12))
        ttk.Combobox(
            b_row,
            textvariable=self._bailian_model_var,
            values=_BAILIAN_MODELS,
            width=28,
            style="Modern.TCombobox",
        ).pack(side="left")
        tk.Label(
            b_row,
            text="  提示：qwen3-asr-flash 通常更快",
            bg=_C_CARD,
            fg=_C_TEXT_MUTED,
            font=(_FONT, 8),
        ).pack(side="left")

        self._add_secret_row(card_keys, 4, "Google Gemini Key", self._gemini_key_var, ("GEMINI_API_KEY", "GOOGLE_API_KEY"))
        tk.Label(card_keys, text="Gemini 模型名", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=5, column=0, sticky="w", pady=(3, 2)
        )
        g_row = tk.Frame(card_keys, bg=_C_CARD)
        g_row.grid(row=5, column=1, columnspan=3, sticky="w", padx=(8, 0), pady=(3, 2))
        ttk.Combobox(
            g_row,
            textvariable=self._gemini_model_var,
            values=_GEMINI_MODELS,
            width=28,
            style="Modern.TCombobox",
        ).pack(side="left")
        tk.Label(
            g_row,
            text="  推荐 gemini-helium 或 gemini-transcribe-1",
            bg=_C_CARD,
            fg=_C_TEXT_MUTED,
            font=(_FONT, 8),
        ).pack(side="left")

        # 3. 转写模式、快捷键与开机自启
        card_ctrl = self._make_card(page, "触发方式与启动偏好", "配置按住说话热键、润色模式及 Windows 自启")

        mode_grid = tk.Frame(card_ctrl, bg=_C_CARD)
        mode_grid.pack(fill="x", pady=(0, 12))
        mode_grid.columnconfigure(0, weight=1, uniform="mode")
        mode_grid.columnconfigure(1, weight=1, uniform="mode")

        for col, (mcode, mtitle, mdesc) in enumerate(
            (
                ("smart", "智能润色模式", "自动去口癖、改口修正、标点与上下文同音纠偏"),
                ("verbatim", "忠实逐字模式", "尽量原样保留口语内容，仅补全基础标点"),
            )
        ):
            mbox = tk.Frame(
                mode_grid,
                bg=_C_CARD,
                highlightbackground=_C_BORDER,
                highlightthickness=2,
                padx=12,
                pady=9,
                cursor="hand2",
            )
            mbox.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 10, 0))
            mt = tk.Label(mbox, text=mtitle, bg=_C_CARD, fg=_C_TEXT, font=(_FONT, 9, "bold"), anchor="w", cursor="hand2")
            mt.pack(fill="x")
            md = tk.Label(mbox, text=mdesc, bg=_C_CARD, fg=_C_TEXT_MUTED, font=(_FONT, 8), anchor="w", cursor="hand2")
            md.pack(fill="x", pady=(2, 0))
            self._mode_card_widgets[mcode] = {"box": mbox, "title": mt, "desc": md}
            for w in (mbox, mt, md):
                w.bind("<Button-1>", lambda _e, m=mcode: self._pick_mode(m))

        hk_row = tk.Frame(card_ctrl, bg=_C_CARD)
        hk_row.pack(fill="x", pady=(0, 8))
        tk.Label(hk_row, text="按住说话快捷键：", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).pack(side="left")
        ttk.Combobox(
            hk_row,
            textvariable=self._hotkey_var,
            values=_HOTKEY_PRESETS,
            width=14,
            style="Modern.TCombobox",
        ).pack(side="left", padx=(6, 12))
        self._make_checkbox(
            hk_row,
            "拦截单键默认行为（防右 Alt 激活菜单 / F2 触发重命名）",
            self._suppress_hotkey_var,
        ).pack(side="left")

        self._make_checkbox(
            card_ctrl,
            "跟随 Windows 开机自动启动（自动管理 shell:startup 快捷方式）",
            self._autostart_var,
        ).pack(anchor="w")

        return page

    def _add_secret_row(
        self,
        parent: tk.Frame,
        row: int,
        label: str,
        var: tk.StringVar,
        env_names: tuple[str, ...],
    ) -> None:
        tk.Label(parent, text=label, bg=_C_CARD, fg=_C_TEXT, font=(_FONT, 9)).grid(row=row, column=0, sticky="w", pady=4)
        wrap, entry = self._make_entry(parent, var, show="•", width=34)
        wrap.grid(row=row, column=1, sticky="ew", padx=(8, 6), pady=4)

        shown = tk.BooleanVar(value=False)

        def toggle() -> None:
            nxt = not shown.get()
            shown.set(nxt)
            entry.configure(show="" if nxt else "•")
            btn.configure(text="隐藏" if nxt else "显示")

        btn = self._make_button(parent, "显示", toggle, variant="secondary", padx=10, pady=5)
        btn.grid(row=row, column=2, sticky="w", padx=(0, 8), pady=4)

        env_present = any(bool(os.getenv(n, "").strip()) for n in env_names)
        if env_present:
            tk.Label(
                parent,
                text="✓ 环境变量已就绪",
                bg=_C_GREEN_BG,
                fg=_C_GREEN_FG,
                font=(_FONT, 8, "bold"),
                padx=7,
                pady=3,
            ).grid(row=row, column=3, sticky="w", pady=4)
        else:
            tk.Label(
                parent,
                text=env_names[0],
                bg=_C_TAG_BG,
                fg=_C_TEXT_MUTED,
                font=(_FONT, 8),
                padx=7,
                pady=3,
            ).grid(row=row, column=3, sticky="w", pady=4)

    def _pick_provider(self, code: str) -> None:
        self._provider_var.set(code)
        self._refresh_provider_cards()

    def _refresh_provider_cards(self) -> None:
        cur = self._provider_var.get()
        for code, widgets in self._provider_card_widgets.items():
            selected = code == cur
            bg = _C_ACCENT_SOFT if selected else _C_CARD
            border = _C_ACCENT if selected else _C_BORDER
            widgets["box"].configure(bg=bg, highlightbackground=border)  # type: ignore[call-arg]
            widgets["top"].configure(bg=bg)  # type: ignore[call-arg]
            widgets["title"].configure(bg=bg, fg=_C_ACCENT if selected else _C_TEXT)  # type: ignore[call-arg]
            widgets["badge"].configure(bg=bg, text="✓ 当前" if selected else "")  # type: ignore[call-arg]
            widgets["sub"].configure(bg=bg)  # type: ignore[call-arg]
            widgets["tag"].configure(bg=bg)  # type: ignore[call-arg]
            widgets["key"].configure(bg=bg)  # type: ignore[call-arg]

    def _pick_mode(self, mode: str) -> None:
        self._mode_var.set(mode)
        self._refresh_mode_cards()

    def _refresh_mode_cards(self) -> None:
        cur = self._mode_var.get()
        for code, widgets in self._mode_card_widgets.items():
            selected = code == cur
            bg = _C_ACCENT_SOFT if selected else _C_CARD
            border = _C_ACCENT if selected else _C_BORDER
            widgets["box"].configure(bg=bg, highlightbackground=border)  # type: ignore[call-arg]
            widgets["title"].configure(bg=bg, fg=_C_ACCENT if selected else _C_TEXT)  # type: ignore[call-arg]
            widgets["desc"].configure(bg=bg)  # type: ignore[call-arg]

    # ---- Page 2: 上下文感知与个人词库 ----

    def _build_context_page(self, parent: tk.Frame) -> tk.Frame:
        page = tk.Frame(parent, bg=_C_BG)

        card_ctx = self._make_card(
            page,
            "智能上下文感知（同音词纠偏 · 轻量稳妥版）",
            "按住录音期间后台静默读取当前对话框与近期语音记忆，让“见在 / 违在”等特定译法与专业术语准确上屏",
        )
        self._make_checkbox(card_ctx, "启用上下文感知纠错（总开关）", self._ctx_enabled_var).pack(anchor="w", pady=2)
        self._make_checkbox(
            card_ctx,
            "通过 Windows UI Automation 无感读取当前对话框内容与输入框草稿（零剪贴板污染）",
            self._ctx_read_uia_var,
        ).pack(anchor="w", pady=2)
        self._make_checkbox(
            card_ctx,
            "启用近期转写滚动记忆（纯内存保留同窗口 5 分钟内最近 6 条转写，永不落盘）",
            self._ctx_memory_var,
        ).pack(anchor="w", pady=2)
        self._make_checkbox(
            card_ctx,
            "捕获到上下文时，DeepSeek 对短句（≤15字）也执行一次同音词纠偏",
            self._ctx_always_polish_var,
        ).pack(anchor="w", pady=(2, 10))

        len_row = tk.Frame(card_ctx, bg=_C_CARD)
        len_row.pack(fill="x", pady=(0, 10))
        tk.Label(len_row, text="上下文最大截取字符数：", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).pack(side="left")
        w_max, _ = self._make_entry(len_row, self._ctx_max_chars_var, width=8)
        w_max.pack(side="left", padx=(6, 8))
        tk.Label(
            len_row,
            text="字（建议 400 ~ 800，兼顾准确率与速度）",
            bg=_C_CARD,
            fg=_C_TEXT_MUTED,
            font=(_FONT, 8),
        ).pack(side="left")

        bl_head = tk.Frame(card_ctx, bg=_C_CARD)
        bl_head.pack(fill="x", pady=(2, 4))
        tk.Label(
            bl_head,
            text="隐私黑名单关键词（命中窗口标题或进程名时自动跳过读取，密码框始终强制跳过）：",
            bg=_C_CARD,
            fg=_C_TEXT_SEC,
            font=(_FONT, 8),
        ).pack(side="left")
        self._make_button(
            bl_head,
            "恢复默认",
            lambda: self._ctx_blacklist_var.set(", ".join(DEFAULT_PRIVACY_BLACKLIST)),
            variant="secondary",
            padx=8,
            pady=2,
        ).pack(side="right")

        w_bl, _ = self._make_entry(card_ctx, self._ctx_blacklist_var, width=60)
        w_bl.pack(fill="x")

        # 个人专属词库
        card_vocab = self._make_card(
            page,
            "个人词库 / 热词表",
            "每行填写一个专有名词、自造译名、人名或英文术语（例如：见在、违在、presence、absence、FastAPI）",
        )
        v_wrap, self._vocab_text = self._make_text_area(card_vocab, height=9)
        v_wrap.pack(fill="both", expand=True)
        vocab = [str(w).strip() for w in self._config.data.get("custom_vocabulary", []) if str(w).strip()]
        self._vocab_text.insert("1.0", "\n".join(vocab))

        return page

    # ---- Page 3: 润色提示词 ----

    def _build_prompts_page(self, parent: tk.Frame) -> tk.Frame:
        page = tk.Frame(parent, bg=_C_BG)

        card_sys = self._make_card(page, "智能润色 System Prompt", "决定模型如何去口癖、修正中途改口与排版标点")
        s_bar = tk.Frame(card_sys, bg=_C_CARD)
        s_bar.pack(fill="x", pady=(0, 6))
        self._make_button(s_bar, "恢复默认提示词", self._reset_system_prompt, variant="secondary", padx=10, pady=4).pack(
            side="right"
        )
        sw, self._sys_prompt_text = self._make_text_area(card_sys, height=10)
        sw.pack(fill="both", expand=True)
        self._sys_prompt_text.insert("1.0", str(self._config.data.get("system_prompt", DEFAULT_SYSTEM_PROMPT)))

        card_verb = self._make_card(page, "忠实逐字模式 Prompt", "切换为“忠实逐字模式”时使用的转写指令")
        v_bar = tk.Frame(card_verb, bg=_C_CARD)
        v_bar.pack(fill="x", pady=(0, 6))
        self._make_button(v_bar, "恢复默认", self._reset_verbatim_prompt, variant="secondary", padx=10, pady=4).pack(
            side="right"
        )
        vw, self._verb_prompt_text = self._make_text_area(card_verb, height=4)
        vw.pack(fill="x")
        self._verb_prompt_text.insert("1.0", str(self._config.data.get("verbatim_prompt", DEFAULT_VERBATIM_PROMPT)))

        return page

    # ---- Page 4: 录音、外观与高级 ----

    def _build_appearance_page(self, parent: tk.Frame) -> tk.Frame:
        page = tk.Frame(parent, bg=_C_BG)

        # 悬浮胶囊外观
        card_ui = self._make_card(page, "悬浮状态胶囊与轻提示音", "采用 Windows 分层玻璃拟态渲染，支持柔和阴影与动态声波，绝不抢占焦点")
        row1 = tk.Frame(card_ui, bg=_C_CARD)
        row1.pack(fill="x", pady=(0, 10))
        tk.Label(row1, text="显示位置：", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).pack(side="left")
        ttk.Combobox(
            row1,
            textvariable=self._position_var,
            values=[lbl for _, lbl in _POSITION_CHOICES],
            state="readonly",
            width=18,
            style="Modern.TCombobox",
        ).pack(side="left", padx=(6, 22))

        tk.Label(row1, text="不透明度：", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).pack(side="left")
        ttk.Scale(
            row1,
            from_=0.45,
            to=1.0,
            variable=self._opacity_var,
            length=130,
            style="Modern.Horizontal.TScale",
            command=lambda val: self._opacity_label_var.set(f"{int(round(float(val) * 100))}%"),
        ).pack(side="left", padx=(6, 6))
        tk.Label(row1, textvariable=self._opacity_label_var, bg=_C_CARD, fg=_C_ACCENT, font=(_FONT, 9, "bold")).pack(
            side="left"
        )

        row2 = tk.Frame(card_ui, bg=_C_CARD)
        row2.pack(fill="x")
        self._make_checkbox(row2, "录音时显示动态圆角声波条", self._show_waveform_var).pack(side="left", padx=(0, 18))
        self._make_checkbox(row2, "开始 / 结束录音轻提示音 (winsound)", self._sound_enabled_var).pack(side="left")
        if self._on_preview_capsule is not None:
            self._make_button(
                row2, "预览效果", self._on_preview_capsule, variant="soft", padx=12, pady=4
            ).pack(side="right")

        # 麦克风与剪贴板
        card_rec = self._make_card(page, "麦克风与剪贴板行为", "防误触时长过滤与粘贴后自动还原剪贴板")
        dev_row = tk.Frame(card_rec, bg=_C_CARD)
        dev_row.pack(fill="x", pady=(0, 10))
        tk.Label(dev_row, text="麦克风设备：", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).pack(side="left")
        ttk.Combobox(
            dev_row,
            textvariable=self._device_var,
            values=[lbl for lbl, _ in self._device_choices],
            width=46,
            style="Modern.TCombobox",
        ).pack(side="left", padx=(6, 0), fill="x", expand=True)

        num_row = tk.Frame(card_rec, bg=_C_CARD)
        num_row.pack(fill="x", pady=(0, 8))
        for lbl_text, var in (
            ("防误触最短(秒)：", self._min_dur_var),
            ("最大录音(秒)：", self._max_dur_var),
            ("剪贴板恢复延迟(秒)：", self._restore_delay_var),
        ):
            tk.Label(num_row, text=lbl_text, bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).pack(side="left")
            w_e, _ = self._make_entry(num_row, var, width=6)
            w_e.pack(side="left", padx=(4, 14))

        self._make_checkbox(
            card_rec,
            "临时粘贴文本时不写入 Windows 11 剪贴板历史 (Win+V)",
            self._exclude_history_var,
        ).pack(anchor="w")

        # 后端高级地址
        card_adv = self._make_card(page, "后端高级接口参数", "自定义代理网关或二段润色模型（一般保持默认即可）")
        card_adv.columnconfigure(1, weight=1)
        card_adv.columnconfigure(3, weight=1)

        tk.Label(card_adv, text="百炼 Base URL", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=0, column=0, sticky="w", pady=4
        )
        wb, _ = self._make_entry(card_adv, self._bailian_base_url_var, width=42)
        wb.grid(row=0, column=1, columnspan=3, sticky="ew", padx=(8, 0), pady=4)

        tk.Label(card_adv, text="百炼语种提示", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=1, column=0, sticky="w", pady=4
        )
        wl, _ = self._make_entry(card_adv, self._bailian_lang_var, width=12)
        wl.grid(row=1, column=1, sticky="ew", padx=(8, 14), pady=4)

        tk.Label(card_adv, text="百炼二段润色模型", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=1, column=2, sticky="w", pady=4
        )
        wp, _ = self._make_entry(card_adv, self._bailian_polish_model_var, width=18)
        wp.grid(row=1, column=3, sticky="ew", padx=(8, 0), pady=4)

        tk.Label(card_adv, text="DeepSeek URL", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=2, column=0, sticky="w", pady=4
        )
        wd, _ = self._make_entry(card_adv, self._deepseek_base_url_var, width=22)
        wd.grid(row=2, column=1, sticky="ew", padx=(8, 14), pady=4)

        tk.Label(card_adv, text="DeepSeek 润色模型", bg=_C_CARD, fg=_C_TEXT_SEC, font=(_FONT, 9)).grid(
            row=2, column=2, sticky="w", pady=4
        )
        wc, _ = self._make_entry(card_adv, self._deepseek_chat_model_var, width=18)
        wc.grid(row=2, column=3, sticky="ew", padx=(8, 0), pady=4)

        return page

    # ---- 工具方法与保存 ----

    def _reset_system_prompt(self) -> None:
        self._sys_prompt_text.delete("1.0", "end")
        self._sys_prompt_text.insert("1.0", DEFAULT_SYSTEM_PROMPT)

    def _reset_verbatim_prompt(self) -> None:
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

    def _save_and_apply(self) -> None:
        hotkey_str = self._hotkey_var.get().strip().lower()
        try:
            parse_hotkey_spec(hotkey_str)
        except ValueError as exc:
            messagebox.showerror("快捷键无效", str(exc), parent=self._win)
            return

        try:
            min_dur = max(0.05, float(self._min_dur_var.get().strip()))
            max_dur = max(5.0, float(self._max_dur_var.get().strip()))
            restore_delay = max(0.0, float(self._restore_delay_var.get().strip()))
            polish_min_chars = max(0, int(self._deepseek_min_chars_var.get().strip()))
            ctx_max_chars = max(100, min(3000, int(self._ctx_max_chars_var.get().strip())))
        except ValueError:
            messagebox.showerror("参数格式错误", "时长、延迟、字数阈值与上下文长度必须为有效数字。", parent=self._win)
            return

        data = self._config.data
        data["provider"] = self._provider_var.get()
        data["mode"] = self._mode_var.get()
        data["hotkey"] = hotkey_str
        data["suppress_hotkey"] = bool(self._suppress_hotkey_var.get())
        data["min_duration_seconds"] = min_dur
        data["max_duration_seconds"] = max_dur
        data["clipboard_restore_delay"] = restore_delay
        data["exclude_from_clipboard_history"] = bool(self._exclude_history_var.get())

        data["system_prompt"] = self._sys_prompt_text.get("1.0", "end").strip()
        data["verbatim_prompt"] = self._verb_prompt_text.get("1.0", "end").strip()
        raw_vocab_lines = self._vocab_text.get("1.0", "end").splitlines()
        data["custom_vocabulary"] = [line.strip() for line in raw_vocab_lines if line.strip()]

        data.setdefault("audio", {})["device"] = self._resolve_selected_device()

        ui_cfg = data.setdefault("ui", {})
        ui_cfg["position"] = self._position_label_to_code(self._position_var.get())
        ui_cfg["opacity"] = round(float(self._opacity_var.get()), 2)
        ui_cfg["show_waveform"] = bool(self._show_waveform_var.get())

        data.setdefault("sound_feedback", {})["enabled"] = bool(self._sound_enabled_var.get())

        ctx_cfg = data.setdefault("context", {})
        ctx_cfg["enabled"] = bool(self._ctx_enabled_var.get())
        ctx_cfg["read_uia"] = bool(self._ctx_read_uia_var.get())
        ctx_cfg["use_session_memory"] = bool(self._ctx_memory_var.get())
        ctx_cfg["always_polish_with_context"] = bool(self._ctx_always_polish_var.get())
        ctx_cfg["max_chars"] = ctx_max_chars
        raw_bl = self._ctx_blacklist_var.get().replace("，", ",")
        ctx_cfg["privacy_blacklist"] = [tok.strip() for tok in raw_bl.split(",") if tok.strip()]

        providers = data.setdefault("providers", {})
        b_cfg = providers.setdefault("bailian", {})
        b_cfg["api_key"] = self._bailian_key_var.get().strip()
        b_cfg["model"] = self._bailian_model_var.get().strip() or "qwen-audio-3.1-asr-flash"
        b_cfg["base_url"] = self._bailian_base_url_var.get().strip() or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        b_cfg["language"] = self._bailian_lang_var.get().strip()
        b_cfg["polish_model"] = self._bailian_polish_model_var.get().strip()

        g_cfg = providers.setdefault("gemini", {})
        g_cfg["api_key"] = self._gemini_key_var.get().strip()
        g_cfg["model"] = self._gemini_model_var.get().strip() or "gemini-helium"

        d_cfg = providers.setdefault("deepseek", {})
        d_cfg["api_key"] = self._deepseek_key_var.get().strip()
        d_cfg["base_url"] = self._deepseek_base_url_var.get().strip() or "https://api.deepseek.com"
        d_cfg["chat_model"] = self._deepseek_chat_model_var.get().strip() or "deepseek-chat"
        d_cfg["polish_min_chars"] = polish_min_chars

        try:
            self._config.save()
        except Exception as exc:
            messagebox.showerror("保存失败", f"写入配置文件失败：\n{exc}", parent=self._win)
            return

        desired_autostart = bool(self._autostart_var.get())
        if desired_autostart != is_autostart_enabled():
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
