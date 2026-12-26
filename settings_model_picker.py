"""Keyboard-friendly model search. Search terms never become configuration values."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from settings_widgets import BORDER, CARD, INK, JADE, LINE, PALE, SUB, Control, Surface, font


class ModelPicker:
    def __init__(self, forms, provider, label, combo, variable, role, defaults):
        self.forms, self.provider, self.combo = forms, provider, combo
        self.variable, self.role, self.defaults = variable, role, defaults
        owner, parent = forms.owner, forms.win
        owner._mask_keys()
        dp = owner._dp
        win = self.win = tk.Toplevel(parent, bg=CARD)
        win.withdraw()
        win.title(f"选择{label} · VoiceType")
        win.transient(parent)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", self.close)
        width, height = min(dp(540), parent.winfo_width()), min(dp(462), parent.winfo_height())
        x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.minsize(min(width, dp(400)), min(height, dp(310)))

        body = tk.Frame(win, bg=CARD)
        body.pack(fill="both", expand=True, padx=dp(20), pady=dp(16))
        head = tk.Frame(body, bg=CARD)
        head.pack(fill="x")
        owner._label(head, "选择" + label, 14, True).pack(side="left")
        self.count = owner._label(head, "", 9, fg=JADE)
        self.count.pack(side="right")
        search = Surface(body, dp, padding=(11, 8), radius=9, border=BORDER)
        search.pack(fill="x", pady=(dp(13), dp(10)))
        owner._label(search.body, "搜索", 9, fg=SUB).pack(side="left", padx=(0, dp(12)))
        self.query = tk.StringVar(win)
        self.entry = tk.Entry(search.body, textvariable=self.query, font=font(), width=1, relief="flat",
                              bd=0, fg=INK, bg=CARD, insertbackground=JADE, selectbackground=JADE,
                              selectforeground=CARD)
        self.entry.pack(fill="x", expand=True)
        self.entry.bind("<FocusIn>", lambda _: search.outline(JADE))
        self.entry.bind("<FocusOut>", lambda _: search.outline(BORDER))
        self.entry.bind("<Down>", lambda _: self.move(1))
        self.entry.bind("<Up>", lambda _: self.move(-1))

        footer = tk.Frame(body, bg=CARD)
        footer.pack(side="bottom", fill="x", pady=(dp(10), 0))
        self.accept = Control(footer, dp, "选用模型", self.choose, "primary", width=106)
        self.accept.pack(side="right")
        self.cancel = Control(footer, dp, "取消", self.close, "link", width=70)
        self.cancel.pack(side="right", padx=dp(4))
        self.detail = tk.Entry(footer, state="readonly", readonlybackground=CARD, relief="flat",
                               bd=0, font=font(9), fg=SUB, width=1, selectbackground=JADE)
        self.detail.pack(side="left", fill="x", expand=True)
        self.note = owner._label(body, "", 9, fg=SUB, wrap=True)
        self.note.pack(side="bottom", fill="x", pady=(dp(9), 0))

        style = ttk.Style(win)
        style.configure("Models.Treeview", font=font(), foreground=INK, fieldbackground=CARD,
                        background=CARD, bordercolor=LINE, lightcolor=LINE, darkcolor=LINE,
                        rowheight=dp(35), borderwidth=1)
        style.map("Models.Treeview", background=[("selected", PALE)], foreground=[("selected", JADE)])
        frame = tk.Frame(body, bg=CARD)
        frame.pack(fill="both", expand=True)
        self.list = tree = ttk.Treeview(frame, style="Models.Treeview", columns=("type", "id"),
                                        selectmode="browse", show="", height=1)
        tree.column("type", anchor="center", stretch=False, width=dp(108))
        tree.column("id", anchor="w", width=dp(210))
        tree.tag_configure("preferred", foreground=JADE)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        scroll.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(fill="both", expand=True)
        tree.bind("<<TreeviewSelect>>", self.describe)
        tree.bind("<Double-1>", self._double_click)
        for widget in (tree, self.entry):
            widget.bind("<Return>", self.choose)
            widget.bind("<KP_Enter>", self.choose)
        self.rows = {}
        self.handle = self.query.trace_add("write", self.filter)
        self.reload()
        win.deiconify()
        win.grab_set()
        self.entry.focus_set()

    def reload(self):
        """Rebuild once per response. Reuse items while typing, including for large catalogs."""
        catalog = self.forms.fetched.get(self.provider)
        mode = self.forms.audio_mode(self.provider)
        names = catalog.choices(self.role, mode) if catalog else ()
        preferred = set(catalog.preferred(self.role, mode) if catalog else ())
        remote = set(names)
        if self.rows:
            self.list.delete(*self.rows)
            self.rows.clear()
        for name in dict.fromkeys((*names, *self.defaults)):
            best = name in preferred
            group = "优先匹配" if best else "其他模型" if name in remote else "内置候选"
            iid = self.list.insert("", "end", values=(group, name), tags=("preferred",) if best else ())
            self.rows[iid] = name
        self.filter()

    def filter(self, *_):
        keyword = self.query.get().casefold().strip()
        ids = [i for i, name in self.rows.items() if keyword in name.casefold()]
        self.list.set_children("", *ids)
        self.count.configure(text=f"{len(ids)} / {len(self.rows)} 个模型")
        if ids:
            current = self.variable.get()
            target = next((i for i in ids if self.rows[i] == current), ids[0])
            self.highlight(target)
            message = "↑ ↓ 选择，回车确认。请核对模型是否支持当前用途。"
        else:
            self.list.selection_remove(*self.list.selection())
            self.list.focus("")
            message = "没有匹配的模型。试试其他关键词，或返回手动输入。"
        if self.provider in self.forms.requests:
            message = "正在刷新模型列表…"
        elif not self.rows:
            message = self.forms.status[self.provider].cget("text")
        self.note.configure(text=message)
        self.describe()

    def highlight(self, iid):
        self.list.selection_set(iid)
        self.list.focus(iid)
        self.list.see(iid)

    def move(self, step):
        ids = self.list.get_children()
        if ids:
            current = self.list.focus()
            index = ids.index(current) if current in ids else 0
            self.highlight(ids[max(0, min(len(ids)-1, index + step))])
        return "break"

    def describe(self, _event=None):
        name = self.rows.get(self.list.focus(), "")
        self.detail.configure(state="normal")
        self.detail.delete(0, "end")
        self.detail.insert(0, name)
        self.detail.xview_moveto(0)
        self.detail.configure(state="readonly")
        if name and not self.accept.winfo_manager():
            self.accept.pack(side="right", before=self.cancel)
        elif not name:
            self.accept.pack_forget()

    def _double_click(self, event):
        if self.list.identify_row(event.y):
            return self.choose()

    def choose(self, _event=None):
        iid = self.list.focus()
        if iid and iid in self.list.get_children():
            self.variable.set(self.rows[iid])
            self.close()
        return "break"

    def close(self, _event=None):
        self.forms.chooser = None
        self.query.trace_remove("write", self.handle)
        self.win.grab_release()
        self.win.destroy()
        self.combo.focus_set()
        self.forms = self.variable = self.combo = None
        return "break"
