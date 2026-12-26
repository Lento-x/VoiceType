"""Shortcut recording dialog. Tk polls a single snapshot, never runs on a hook thread."""
from __future__ import annotations

import ctypes
from ctypes import wintypes as wt
import time
import tkinter as tk
from tkinter import messagebox

from hotkey_keys import MOUSE_LABELS, display_hotkey, reserved_shortcut, shortcut_warning
from settings_widgets import CARD, JADE, PALE, SUB, Control, Surface, font


def _foreground_guard(win):
    # Resolve the Tk wrapper once on the UI thread. Hook callbacks hold only a
    # native HWND and function, never a reference to the Tk interpreter.
    user = ctypes.WinDLL("user32", use_last_error=True)
    user.GetAncestor.argtypes = (wt.HWND, wt.UINT)
    user.GetAncestor.restype = wt.HWND
    user.GetForegroundWindow.restype = wt.HWND
    user.GetActiveWindow.restype = wt.HWND
    wrapper = user.GetAncestor(win.winfo_id(), 2)  # GA_ROOT
    if not wrapper:
        raise RuntimeError("无法确认录制窗口。")
    # The UI thread can be active before the foreground transition completes.
    # On a non-input desktop there is no foreground HWND. A hook thread owns
    # no active window, so it still fails closed during any transition.
    return lambda: (user.GetForegroundWindow() or user.GetActiveWindow()) == wrapper


class ShortcutDialog:
    def __init__(self, owner, mouse: bool):
        self.owner = owner
        self.listener = owner._hotkey_listener
        self.mouse = mouse
        self.win = None
        self.timer = None
        self.closed = False
        self.sided = None
        self._last = None

    def open(self):
        dp = self.owner._dp
        parent = self.owner._win
        title = "录制鼠标侧键" if self.mouse else "录制键盘快捷键"
        win = self.win = tk.Toplevel(parent, bg=CARD)
        win.withdraw()
        win.title(title)
        win.transient(parent)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Destroy>", lambda e: self.close(destroy=False) if e.widget == win else None)
        win.bind("<Escape>", lambda e: self.close())
        win.bind("<Unmap>", lambda e: self.close() if e.widget == win else None)
        body = tk.Frame(win, bg=CARD)
        body.pack(fill="both", expand=True, padx=dp(24), pady=dp(20))
        self.owner._label(body, title, 13, True).pack(anchor="w")
        instructions = ("按下并松开鼠标第四或第五按钮。请先关闭该侧键的外部映射。" if self.mouse else
                        "按住你想用的全部按键，再一起松开。按 Esc 取消。")
        tk.Label(body, text=instructions, font=font(), bg=CARD, fg=SUB, wraplength=dp(402),
                 anchor="w", justify="left").pack(fill="x", pady=(dp(6), dp(16)))
        panel = Surface(body, dp, padding=(12, 14), radius=12, fill=PALE, border=PALE)
        panel.pack(fill="x")
        self.preview = tk.Label(panel.body, bg=PALE, fg=JADE, font=font(15, True),
                                height=2, width=1, wraplength=dp(372), bd=0)
        self.preview.pack(fill="x")
        self.sided = tk.BooleanVar(win, value=False)
        if not self.mouse:
            row = tk.Frame(body, bg=CARD)
            row.pack(fill="x", pady=(dp(10), 0))
            self.owner._label(row, "组合键区分左右 Ctrl、Alt 和 Shift").pack(side="left")
            def flip():
                self.sided.set(not self.sided.get())
                toggle.redraw()
            toggle = Control(row, dp, "区分左右", flip, "switch", width=49, height=31, variable=self.sided)
            toggle.pack(side="right")
        self.note = tk.Label(body, font=font(9), bg=CARD, fg=SUB, wraplength=dp(402),
                             width=1, height=2, anchor="w", justify="left")
        self.note.pack(fill="x", pady=dp(10))
        buttons = tk.Frame(body, bg=CARD)
        buttons.pack(fill="x")
        Control(buttons, dp, "取消", self.close, width=74).pack(side="left")
        self.confirm_button = Control(buttons, dp, "使用此键", self.confirm, "primary", width=110)
        self.retry_button = Control(buttons, dp, "重新录制", self.retry, width=104)
        self.retry_button.pack(side="right", padx=dp(6))
        win.update_idletasks()
        width, height = dp(456), win.winfo_reqheight()
        x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - height) // 2
        win.geometry(f"{width}x{height}+{x}+{y}")
        win.deiconify()
        win.lift()
        win.grab_set()
        win.focus_set()
        self.foreground = _foreground_guard(win)
        self.retry()

    def retry(self):
        if self.closed:
            return
        try:
            self.listener.begin_capture(self.foreground, mouse=self.mouse)
            self._last = None
            self.deadline = time.monotonic() + 20
            self._poll()
        except Exception as exc:
            self._fail(exc)

    def _poll(self):
        if self.closed:
            return
        try:
            if self.timer:
                self.win.after_cancel(self.timer)
                self.timer = None
            state = self.listener.capture_preview(self.sided.get())
            if state is None or not self.foreground():
                self.close()
                return
            spec, ready, error = state
            if not ready and time.monotonic() >= self.deadline:
                self.close()
                return
            if state != self._last:
                self._last = state
                label = "等待侧键…" if self.mouse else "等待按键…"
                note = "录制期间不会启动麦克风。等待 20 秒或切换窗口将自动取消。"
                if spec:
                    label = MOUSE_LABELS[spec] if self.mouse else display_hotkey(spec)
                    note = "请松开按键。" if not ready else "选择后，请在设置页点击「保存并生效」。"
                    if ready and not self.mouse:
                        note = shortcut_warning(spec) or note
                self.preview.configure(text="请重试" if error else label)
                self.note.configure(text=error or note)
                if ready and spec and not error and (self.mouse or not reserved_shortcut(spec)):
                    self.confirm_button.pack(side="right", before=self.retry_button)
                else:
                    self.confirm_button.pack_forget()
            self.timer = self.win.after(40, self._poll)
        except Exception as exc:
            self._fail(exc)

    def confirm(self):
        if self.closed:
            return
        try:
            state = self.listener.capture_preview(self.sided.get())
            if state and state[1] and state[0] and not state[2] and (self.mouse or not reserved_shortcut(state[0])):
                if self.mouse:
                    self.owner._mouse_hotkey_var.set(MOUSE_LABELS[state[0]])
                else:
                    self.owner._hotkey_var.set(display_hotkey(state[0]))
        finally:
            self.close()

    def _fail(self, exc):
        self.close()
        messagebox.showerror("无法录制快捷键", str(exc), parent=self.owner._win)

    def close(self, *, destroy=True):
        if self.closed:
            return
        self.closed = True
        self.owner._shortcut_dialog = None
        try:
            self.listener.end_capture()
        finally:
            if self.win and self.timer:
                self.win.after_cancel(self.timer)
            if destroy and self.win and self.win.winfo_exists():
                self.win.destroy()
