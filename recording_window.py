"""Recording history, opened explicitly from the tray or recording settings."""
from __future__ import annotations

import ctypes
from pathlib import Path
import shutil
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from clipboard_paste import set_clipboard_text
from settings_widgets import BACKGROUND, CARD, INK, JADE, LINE, PALE, SUB, Control, font

_STATES = {"failed": "转写失败", "pending": "未完成", "empty": "无文字", "legacy": "旧版缓存", "success": "已转写"}


class RecordingWindow:
    def __init__(self, root, app):
        self.root, self.app = root, app
        self.win = None
        self.selected = None
        self.playing = False
        self.clips = {}
        self.player = ctypes.WinDLL("winmm").mciSendStringW
        self.player.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p]
        self.player.restype = ctypes.c_uint

    def open(self):
        if self.win is not None:
            self.win.deiconify()
            self.win.lift()
            self.refresh()
            return
        win = self.win = tk.Toplevel(self.root, bg=BACKGROUND)
        win.withdraw()
        win.title("录音历史 · VoiceType")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _: self.close())
        scale = max(1, win.winfo_fpixels("1i") / 96)
        dp = lambda x: round(x * scale)
        sw, sh = win.winfo_screenwidth(), win.winfo_screenheight()
        w, h = min(dp(798), sw-32), min(dp(574), sh-dp(72))
        win.minsize(min(w, dp(648)), min(h, dp(430)))
        win.geometry(f"{w}x{h}+{(sw-w)//2}+{max(0,(sh-h)//2-dp(22))}")
        content = tk.Frame(win, bg=BACKGROUND)
        content.pack(fill="both", expand=True, padx=dp(20), pady=dp(14))
        top = tk.Frame(content, bg=BACKGROUND)
        top.pack(fill="x")
        tk.Label(top, text="录音历史", font=font(16, True), fg=INK, bg=BACKGROUND).pack(side="left")
        self.count = tk.Label(top, font=font(10), fg=SUB, bg=BACKGROUND)
        self.count.pack(side="left", padx=dp(10))
        self.only_pending = tk.BooleanVar(win)
        Control(top, dp, "刷新", self.refresh, "link", width=64, height=34).pack(side="right")
        tk.Checkbutton(top, text="只看未完成", variable=self.only_pending, command=self.refresh,
                       bg=BACKGROUND, activebackground=BACKGROUND, fg=JADE, font=font()).pack(side="right", padx=dp(8))
        tk.Label(content, text="本机保存最近 50 条成功录音和文字。转写失败或未完成的录音会保留，直至手动删除。",
                 font=font(9), fg=SUB, bg=BACKGROUND, anchor="w", wraplength=dp(610), justify="left").pack(
                     fill="x", pady=(dp(3), dp(12)))
        panel = tk.Frame(content, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(1, weight=1)
        panel.rowconfigure(0, weight=1)
        left = tk.Frame(panel, bg=CARD)
        left.grid(row=0, column=0, sticky="nsew")
        style = ttk.Style(win)
        style.configure("Clips.Treeview", rowheight=dp(44), font=font(9), foreground=INK, background=CARD,
                        fieldbackground=CARD, borderwidth=0)
        style.map("Clips.Treeview", background=[("selected", PALE)], foreground=[("selected", JADE)])
        self.tree = tree = ttk.Treeview(left, show="headings", style="Clips.Treeview", height=4,
                                        selectmode="browse", columns=("time", "duration", "state"))
        for name, title, width in [("time", "录音时间", 124), ("duration", "时长", 56), ("state", "结果", 74)]:
            tree.heading(name, text=title)
            tree.column(name, width=dp(width), anchor="center", stretch=False)
        scroll = ttk.Scrollbar(left, command=tree.yview)
        scroll.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scroll.set)
        tree.tag_configure("warn", foreground="#995119")
        tree.pack(side="left", fill="both", expand=True)
        tree.bind("<<TreeviewSelect>>", self._select)
        tree.bind("<Double-Button-1>", lambda _: self.play())
        right = tk.Frame(panel, bg=CARD)
        right.grid(row=0, column=1, sticky="nsew", padx=dp(16), pady=dp(12))
        self.caption = tk.Label(right, font=font(11, True), fg=INK, bg=CARD, anchor="w")
        self.caption.pack(fill="x")
        self.note = tk.Label(right, font=font(9), fg=JADE, bg=CARD, justify="left", anchor="w", wraplength=dp(300))
        self.note.pack(fill="x", pady=(dp(6), dp(10)))
        self.note.bind("<Configure>", lambda e: self.note.configure(wraplength=max(100, e.width-4)))
        self.destination = tk.Label(right, font=font(9), fg=SUB, bg=CARD, justify="left", anchor="w", wraplength=dp(300))
        self.destination.pack(side="bottom", fill="x", pady=(dp(8), 0))
        self.destination.bind("<Configure>", lambda e: self.destination.configure(wraplength=max(100, e.width-4)))
        area = tk.Frame(right, bg=CARD)
        area.pack(fill="both", expand=True)
        self.body = tk.Text(area, bg=BACKGROUND, fg=INK, relief="flat", wrap="word", font=font(10),
                            width=8, height=3, padx=dp(10), pady=dp(8), spacing2=dp(4), state="disabled")
        scroll = ttk.Scrollbar(area, command=self.body.yview)
        self.body.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.body.pack(fill="both", expand=True)
        self.actions = actions = tk.Frame(content, bg=BACKGROUND)
        self.buttons = {}
        for i, (title, fn, kind) in enumerate([
                ("试听", self.play, "plain"), ("导出 WAV", self.export, "plain"),
                ("删除", self.delete, "plain"), ("复制文字", self.copy, "plain"),
                ("转写", self.retry, "primary")]):
            actions.columnconfigure(i, weight=1, uniform="actions")
            button = Control(actions, dp, title, fn, kind)
            button.grid(row=0, column=i, sticky="ew")
            self.buttons[title] = button
        self.refresh()
        win.deiconify()
        tree.focus_set()

    def refresh(self):
        if self.win is None:
            return
        try:
            clips = self.app.recordings.list()
        except OSError:
            self.note.configure(text="无法读取录音目录，请检查权限。")
            return
        pending = sum(c.state != "success" for c in clips)
        size = sum(c.size for c in clips) / 1_000_000
        self.count.configure(text=f"{len(clips)} 条  ·  {size:.1f} MB  ·  待处理 {pending}")
        cfg = self.app.config
        self.revision = self.app._destination_revision
        provider = cfg.provider_labels().get(cfg.provider, "当前供应商")
        self.destination.configure(text=f"转写服务 · {provider}\n不发送屏幕内容，转写后自动复制。")
        previous = self.selected.path.name if self.selected else ""
        self.clips = {c.path.name: c for c in clips if not self.only_pending.get() or c.state != "success"}
        self.tree.delete(*self.tree.get_children())
        for key, clip in self.clips.items():
            self.tree.insert("", "end", iid=key, values=(clip.label[5:], clip.duration, _STATES[clip.state]),
                             tags=("warn",) if clip.state != "success" else ())
        if self.clips:
            key = previous if previous in self.clips else next(iter(self.clips))
            self.tree.selection_set(key)
            self.tree.focus(key)
            self.tree.see(key)
            self.actions.pack(fill="x", pady=(12, 0))
        else:
            self.actions.pack_forget()
        self._select()

    def _select(self, _event=None):
        keys = self.tree.selection()
        clip = self.clips.get(keys[0]) if keys else None
        if self.selected and (not clip or self.selected.identity != clip.identity):
            self.stop()
        self.selected = clip
        if not clip:
            self.caption.configure(text="暂无未完成的录音" if self.only_pending.get() else "还没有录音")
            self.note.configure(text="完成录音后即可在这里试听、导出或重新转写。")
            text = ""
        else:
            self.caption.configure(text=f"{clip.label}    ·    {clip.duration}")
            note = clip.message or _STATES[clip.state]
            if clip.state == "pending" and self.app._busy_transcribing:
                note = "正在处理，请稍候"
            if clip.state != "success" and clip.text:
                note += "  ·  下方为上次成功的转写"
            self.note.configure(text=note, fg=JADE if clip.state == "success" else "#995119")
            text = clip.text or "暂无转写文本。可以试听原音，或选择下方的「转写」。"
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("1.0", text)
        self.body.configure(state="disabled")

    def _current(self):
        clip = self.selected
        if clip and self.app.recordings.get(clip.path) == clip:
            return clip
        self.refresh()
        self.note.configure(text="录音已变更，请重新选择。")
        return None

    def stop(self):
        if self.playing:
            self.player("close VTRecording", None, 0, None)
            self.playing = False
            button = self.buttons["试听"]
            button.title = "试听"
            button.redraw()
            self.win.after_cancel(self.poll)

    def play(self):
        if self.playing:
            self.stop()
            return
        clip = self._current()
        if not clip:
            return
        if self.app.recorder.is_recording:
            self.note.configure(text="请在结束录音后试听。")
            return
        command = f'open "{clip.path}" type waveaudio alias VTRecording'
        if self.player(command, None, 0, None) or self.player("play VTRecording", None, 0, None):
            self.player("close VTRecording", None, 0, None)
            self.note.configure(text="无法播放，请检查音频设备或导出 WAV 后试听。")
            return
        self.playing = True
        button = self.buttons["试听"]
        button.title = "停止"
        button.redraw()

        def check():
            mode = ctypes.create_unicode_buffer(32)
            if (self.app.recorder.is_recording or self.player("status VTRecording mode", mode, 32, None)
                    or mode.value != "playing"):
                self.stop()
            else:
                self.poll = self.win.after(200, check)
        self.poll = self.win.after(200, check)

    def export(self):
        clip = self._current()
        if not clip:
            return
        target = filedialog.asksaveasfilename(parent=self.win, title="导出原始录音", defaultextension=".wav",
            filetypes=[("WAV 音频", "*.wav")], initialfile="VoiceType-" + clip.label.replace("  ", "-").replace(":", "") + ".wav")
        if not target:
            return
        try:
            with clip.path.open("rb") as src, Path(target).open("xb") as dst:
                shutil.copyfileobj(src, dst)
            self.note.configure(text="原音已导出。")
        except FileExistsError:
            self.note.configure(text="同名文件已存在，请另选文件名。")
        except OSError:
            self.note.configure(text="导出失败，请检查目标目录和可用空间。")

    def copy(self):
        clip = self._current()
        if not clip:
            return
        if not clip.text:
            self.note.configure(text="此录音暂无文字，请先重新转写。")
            return
        try:
            set_clipboard_text(clip.text, self.app.config.data.get("exclude_from_clipboard_history", True))
            self.note.configure(text="文字已复制。")
        except Exception:
            self.note.configure(text="剪贴板暂时不可用，请重试。")

    def retry(self):
        clip = self._current()
        if not clip:
            return
        self.stop()
        if self.app.retry_recording(clip, self.revision):
            self.note.configure(text="正在重新转写…")
        else:
            self.refresh()
            self.note.configure(text="正在录音或转写，或设置已变更。请核对供应商后再试。")

    def ask_delete(self, clip):
        # The user may have selected another row, closed the history window,
        # or started a new dictation while the network request was running.
        if self.app._shutting_down or self.app.recordings.get(clip.path) != clip:
            return
        delete = messagebox.askyesno(
            "转写完成 · 已复制到剪贴板",
            f"{clip.label}  ·  {clip.duration}\n文字已复制，可按 Ctrl + V 粘贴。\n\n"
            "要删除这条录音及其历史记录吗？剪贴板中的文字会保留。",
            parent=self.win or self.root, default="no", icon="question")
        if delete:
            try:
                self.app.delete_recording(clip)
                self.refresh()
            except OSError:
                self.app.tray.notify("录音正被使用或已变更，未删除。请稍后在录音历史中确认。")

    def delete(self):
        clip = self._current()
        if not clip:
            return
        self.stop()
        if not messagebox.askyesno("删除录音", f"永久删除 {clip.label} 的原音和本条转写？\n此操作无法撤销。",
                                   parent=self.win, default="no"):
            return
        try:
            self.app.delete_recording(clip)
            self.refresh()
        except OSError:
            self.note.configure(text="删除失败，请确认录音未被占用或更改，稍后重试。")

    def close(self):
        self.stop()
        self.win.destroy()
        self.win = self.selected = None
        self.clips.clear()
        self.buttons.clear()
