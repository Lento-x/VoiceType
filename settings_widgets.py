"""Small DPI-aware Tk controls for the VoiceType settings window."""
from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from functools import lru_cache

from PIL import Image, ImageDraw, ImageTk

BACKGROUND = "#F3F6F6"
CARD = "#FFFFFF"
INK = "#141D20"
SUB = "#516368"
LINE = "#DAE3E4"
BORDER = "#B5C5C7"
JADE = "#006D56"
MINT = "#80E8C4"
PALE = "#E4F7F0"
SIDE = "#141C1F"
ACTIVE = "#263538"
SILVER = "#B9C8CA"
FONT = "Microsoft YaHei UI"


def font(size: int = 10, bold: bool = False):
    return FONT, size, "bold" if bold else "normal"


@lru_cache(maxsize=96)
def _icon(name: str, color: str, size: int) -> Image.Image:
    """Draw the small, matching sidebar glyphs on a 24-unit grid."""
    scale = 4 * size / 24
    image = Image.new("RGBA", (size * 4, size * 4))
    draw = ImageDraw.Draw(image)
    stroke = max(2, round(scale * 1.8))

    def path(*xy):
        pts = [(round(x * scale), round(y * scale)) for x, y in zip(xy[::2], xy[1::2])]
        draw.line(pts, color, stroke, joint="curve")
        for x, y in (pts[0], pts[-1]):
            r = (stroke - 1) / 2
            draw.ellipse((x - r, y - r, x + r, y + r), color)

    def box(coords, radius, fill=None):
        draw.rounded_rectangle(tuple(round(x * scale) for x in coords), round(radius * scale),
                               fill=fill, outline=color, width=stroke)

    if name == "models":
        path(2, 8, 12, 3, 22, 8, 12, 13, 2, 8)
        path(2, 12, 12, 17, 22, 12)
        path(2, 16, 12, 21, 22, 16)
    elif name == "input":
        box((1, 4, 23, 20), 3)
        for i in range(5, 20, 4):
            path(i, 9, i, 9.25)
            path(i, 12, i, 12.25)
        path(8, 16, 16, 16)
    elif name == "context":
        path(12, 2, 21, 5, 21, 11, 19, 16, 16, 19, 12, 22, 8, 19, 5, 16, 3, 11, 3, 5, 12, 2)
        path(8, 11, 11, 14, 16.5, 8.5)
    elif name == "prompts":
        path(3, 21, 4, 15.5, 17, 2.5, 21.5, 7, 8.5, 20, 3, 21)
        path(14.5, 5.5, 18.5, 9.5)
        path(14, 21, 22, 21)
    elif name == "appearance":
        for y, x in [(5, 8), (12, 16), (19, 10)]:
            path(2.5, y, x - 3, y)
            path(x + 3, y, 21.5, y)
            box((x - 3, y - 3, x + 3, y + 3), 3)
    elif name == "brand":
        draw.rounded_rectangle((0, 0, size * 4 - 1, size * 4 - 1), round(7 * scale), fill=MINT)
        for x, h in zip((6, 9, 12, 15, 18), (2, 4.7, 7, 4.7, 2)):
            path(x, 12 - h, x, 12 + h)
    elif name == "history":
        draw.arc(tuple(round(v * scale) for v in (3, 3, 21, 21)), 208, 530, fill=color, width=stroke)
        path(3, 4, 3, 9, 8, 9)
        path(12, 7, 12, 12, 16, 14)
    elif name == "wave":
        for x, h in zip((4, 8, 12, 16, 20), (3, 7, 10, 6, 3)):
            path(x, 12 - h, x, 12 + h)
    elif name == "check":
        path(4, 12, 10, 18, 20, 6)
    return image.resize((size, size), Image.Resampling.LANCZOS)


def icon(widget, name, color, size):
    return ImageTk.PhotoImage(_icon(name, color, size), master=widget)


@lru_cache(maxsize=64)
def _corners(r, color, edge, thickness):
    # Only supersample the curved corners, even for a maximized settings pane.
    size = r * 8
    bitmap = Image.new("RGBA", (size, size))
    ImageDraw.Draw(bitmap).ellipse((0, 0, size-1, size-1), fill=color, outline=edge, width=4*thickness)
    bitmap = bitmap.resize((r*2, r*2), Image.Resampling.LANCZOS)
    return tuple(bitmap.crop((i, j, i+r, j+r)) for i in (0, r) for j in (0, r))


def rounded(canvas: tk.Canvas, x, y, w, h, r, color, border="", thickness=1):
    """Draw a rounded fill with antialiased corners, without covering the controls."""
    x, y, w, h = map(round, (x, y, w, h))
    r = min(round(r), w // 2, h // 2)
    if r <= 0:
        return
    edge = border or color
    def draw_fill(inset, shade):
        canvas.create_rectangle(x+r, y+inset, x+w-r, y+h-inset, fill=shade, outline="")
        canvas.create_rectangle(x+inset, y+r, x+w-inset, y+h-r, fill=shade, outline="")
    draw_fill(0, edge)
    if edge != color:
        draw_fill(thickness, color)
    key = (r, color, edge, thickness)
    if key != getattr(canvas, "_corner_key", None):
        # Reuse the same four Tk images during resize within this interpreter.
        canvas._corner_images = [ImageTk.PhotoImage(piece, master=canvas) for piece in _corners(*key)]
        canvas._corner_key = key
    points = [(i, j) for i in (x, x+w-r) for j in (y, y+h-r)]
    for point, photo in zip(points, canvas._corner_images):
        canvas.create_image(*point, image=photo, anchor="nw")


class Surface(tk.Canvas):
    """A frame with rounded background. Its contents determine its natural height."""
    def __init__(self, parent, dp, *, padding=(18, 15), radius=15, border=LINE, fill=CARD):
        super().__init__(parent, background=parent.cget("background"), borderwidth=0,
                         highlightthickness=0, width=1, height=1)
        self.dp, self.radius = dp, radius
        self.fill, self.border = fill, border
        self._painted = None
        self.body = tk.Frame(self, bg=fill)
        self.body.pack(fill="both", expand=True, padx=dp(padding[0]), pady=dp(padding[1]))
        self.bind("<Configure>", self.repaint)

    def repaint(self, _event=None):
        w, h = self.winfo_width(), self.winfo_height()
        state = w, h, self.fill, self.border
        if state == self._painted:
            return
        self._painted = state
        self.delete("all")
        inset = self.dp(1)
        rounded(self, inset, inset, w-2*inset, h-2*inset, self.dp(self.radius),
                self.fill, self.border, inset)

    def outline(self, color):
        self.border = color
        self.repaint()

    def destroy(self):
        self._corner_images = []
        super().destroy()
        self.body = self.dp = None


class PercentScale(tk.Canvas):
    """百分比调节。支持点按、拖动、方向键、Home / End 与 Page Up / Down。"""

    def __init__(self, parent, dp, variable: tk.DoubleVar, *, minimum=0):
        super().__init__(parent, bg=CARD, width=1, height=dp(30), bd=0, highlightthickness=0,
                         takefocus=1, cursor="hand2")
        self._margin = dp(13)
        self._radius = dp(9)
        self._line_width = dp(5)
        self._value = variable
        self._minimum = minimum
        self.bind("<ButtonPress-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<Configure>", self._redraw)
        self.bind("<FocusIn>", self._redraw)
        self.bind("<FocusOut>", self._redraw)
        for key, step in (("Left", -1), ("Down", -1), ("Right", 1), ("Up", 1),
                          ("Prior", 10), ("Next", -10), ("Home", -100), ("End", 100)):
            self.bind(f"<{key}>", lambda e, n=step: self._set(self._value.get() * 100 + n))
        self._watch = self._value.trace_add("write", self._redraw)

    def destroy(self):
        self._value.trace_remove("write", self._watch)
        super().destroy()

    def _set(self, percent):
        self._value.set(max(self._minimum, min(100, round(percent))) / 100)
        return "break"

    def _drag(self, event):
        self.focus_set()
        span = max(1, self.winfo_width() - 2 * self._margin)
        return self._set(self._minimum + (event.x - self._margin) * (100 - self._minimum) / span)

    def _redraw(self, *_):
        self.delete("all")
        left, right = self._margin, self.winfo_width() - self._margin
        if right <= left:
            return
        x = left + (right - left) * (self._value.get() * 100 - self._minimum) / (100 - self._minimum)
        y, r = self.winfo_height() / 2, self._radius
        self.create_line(left, y, right, y, fill=LINE, width=self._line_width, capstyle="round")
        self.create_line(left, y, x, y, fill=JADE, width=self._line_width, capstyle="round")
        if self.focus_get() is self:
            margin = self._margin
            self.create_oval(x-margin, y-margin, x+margin, y+margin, fill=MINT, outline="")
        rounded(self, x-r, y-r, 2*r, 2*r, r, CARD, JADE, max(2, round(r / 3)))


class Control(tk.Canvas):
    """A click target with Tab, Enter, Space, hover and a visible focus ring."""
    def __init__(self, parent, dp, title, command: Callable, kind="plain", *, width=1,
                 height=40, glyph="", subtitle="", variable=None):
        super().__init__(parent, bg=parent.cget("background"), highlightthickness=0, bd=0,
                         width=dp(width), height=dp(height), takefocus=1, cursor="hand2")
        self.dp, self.title, self.kind = dp, title, kind
        self.command, self.glyph = command, glyph
        self.subtitle = subtitle
        self.variable = variable
        self.hover = self.focused = self.selected = False
        self.bind("<Configure>", self.redraw)
        self.bind("<Enter>", lambda e: self._set("hover", True))
        self.bind("<Leave>", lambda e: self._set("hover", False))
        self.bind("<FocusIn>", lambda e: self._set("focused", True))
        self.bind("<FocusOut>", lambda e: self._set("focused", False))
        self.bind("<Button-1>", lambda e: self.focus_set())
        self.bind("<ButtonRelease-1>", self._release)
        for seq in ("<space>", "<Return>", "<KP_Enter>"):
            self.bind(seq, self.invoke)

    def destroy(self):
        # Closures for expandable fields can reference their own button. Release
        # all Tk resources here, never from garbage collection on a worker.
        self.command = self.variable = self.dp = self.photo = None
        self._corner_images = []
        super().destroy()

    def invoke(self, _event=None):
        self.command()
        return "break"

    def _release(self, event):
        if 0 <= event.x < self.winfo_width() and 0 <= event.y < self.winfo_height():
            self.invoke()

    def _set(self, key, value):
        setattr(self, key, value)
        self.redraw()

    def redraw(self, _event=None):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if w < 3 or h < 3:
            return
        dp = self.dp
        pad = dp(2)
        text = self.create_text
        choice = self.kind == "choice"
        bg, fg, edge = ("#F1F6F5" if self.hover else CARD), INK, LINE
        if self.kind == "nav":
            bg = ACTIVE if self.selected else "#1E2B2E" if self.hover else SIDE
            fg, edge = (CARD if self.selected else SILVER), ""
        elif self.kind == "primary":
            bg, fg, edge = ("#005B49" if self.hover else JADE), CARD, ""
        elif self.kind == "link":
            bg, fg, edge = (PALE if self.hover else CARD), JADE, ""
        elif choice and self.selected:
            bg, fg, edge = PALE, JADE, JADE
        elif self.kind == "switch":
            self._switch(w, h)
            return
        if self.focused:
            edge = MINT if self.kind in ("nav", "primary") else JADE
        rounded(self, pad, pad, w-2*pad, h-2*pad, dp(11), bg, edge,
                dp(2 if self.focused else 1))
        if self.kind == "nav":
            self.photo = icon(self, self.glyph, MINT if self.selected else SILVER, dp(20))
            self.create_image(dp(23), h/2, image=self.photo)
            text(dp(46), h/2, anchor="w", text=self.title, fill=fg, font=font(10, self.selected))
        elif choice:
            x, y = w-dp(20), dp(22)
            r = dp(7)
            self.create_oval(x-r, y-r, x+r, y+r, outline=JADE if self.selected else BORDER,
                             fill=CARD, width=dp(1.5))
            if self.selected:
                r = dp(4)
                self.create_oval(x-r, y-r, x+r, y+r, fill=JADE, outline="")
            title = "Gemini" if self.title == "Google Gemini" and w < dp(166) else self.title
            text(dp(15), y, anchor="w", text=title, font=font(11, True), fill=fg)
            text(dp(15), h-dp(20), anchor="w", text=self.subtitle, font=font(9),
                 fill=JADE if self.selected else SUB)
        else:
            text(w/2, h/2, text=self.title, fill=fg, font=font(10, self.kind == "primary"))

    def _switch(self, w, h):
        dp = self.dp
        enabled = self.variable.get()
        disabled = self.cget("state") == "disabled"
        if self.focused:
            self.create_rectangle(1, 1, w-2, h-2, outline=JADE, width=dp(1))
        color = LINE if disabled else (JADE if enabled else "#859599")
        rounded(self, dp(4), dp(4), w-dp(8), h-dp(8), h/2, color)
        x, r = (w-h/2 if enabled else h/2), h/2-dp(7)
        self.create_oval(x-r, h/2-r, x+r, h/2+r, fill=CARD, outline="")
