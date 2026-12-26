"""Stable shortcut names, Windows VK translation and the one-chord capture model."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

# VK_RETURN with LLKHF_EXTENDED is the keypad Enter key.
NUM_ENTER = 0x100 | 0x0D
# Negative internal codes keep mouse buttons outside the keyboard VK namespace.
MOUSE_CODES = {"": 0, "xbutton1": -1, "xbutton2": -2}
MOUSE_LABELS = {"": "未设置", "xbutton1": "鼠标第四按钮（后退）", "xbutton2": "鼠标第五按钮（前进）"}


def normalize_mouse(spec: str) -> str:
    spec = spec.strip().lower()
    for name, label in MOUSE_LABELS.items():
        if spec in (name, label):
            return name
    raise ValueError("鼠标快捷键仅支持第四、第五按钮。")


MODIFIERS = ("ctrl", "alt", "shift", "win")
KEY_VK_MAP = {
    "ctrl": (0xA2, 0xA3, 0x11), "alt": (0xA4, 0xA5, 0x12),
    "shift": (0xA0, 0xA1, 0x10), "win": (0x5B, 0x5C),
    **{f"f{i}": (0x6F + i,) for i in range(1, 25)},
    **{chr(vk).lower(): (vk,) for vk in (*range(48, 58), *range(65, 91))},
    **{f"num{i}": (0x60 + i,) for i in range(10)},
    "num_mul": (0x6A,), "num_add": (0x6B,), "num_separator": (0x6C,),
    "num_sub": (0x6D,), "num_decimal": (0x6E,), "num_div": (0x6F,), "num_enter": (NUM_ENTER,),
    "num_lock": (0x90,), "caps_lock": (0x14,), "scroll_lock": (0x91,), "pause": (0x13,),
    "insert": (0x2D,), "space": (0x20,), "tab": (0x09,), "esc": (0x1B,),
    "backspace": (0x08,), "delete": (0x2E,), "home": (0x24,), "end": (0x23,),
    "page_up": (0x21,), "page_down": (0x22,), "enter": (0x0D,),
    "left": (0x25,), "up": (0x26,), "right": (0x27,), "down": (0x28,),
    "print_screen": (0x2C,), "menu": (0x5D,), "grave": (0xC0,),
    "minus": (0xBD,), "equal": (0xBB,), "comma": (0xBC,), "period": (0xBE,),
    "semicolon": (0xBA,), "slash": (0xBF,), "backslash": (0xDC,),
    "bracket_l": (0xDB,), "bracket_r": (0xDD,), "quote": (0xDE,),
}
_LABELS = {
    "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win",
    "space": "空格", "enter": "Enter", "esc": "Esc", "caps_lock": "Caps Lock",
    "scroll_lock": "Scroll Lock", "pause": "Pause", "num_lock": "Num Lock",
    "print_screen": "Print Screen", "page_up": "Page Up", "page_down": "Page Down",
    "left": "←", "up": "↑", "right": "→", "down": "↓", "grave": "反引号",
    "num_mul": "小键盘 ×", "num_add": "小键盘加号", "num_sub": "小键盘减号",
    "num_decimal": "小键盘小数点", "num_enter": "小键盘 Enter",
    "num_div": "小键盘 ÷", "num_separator": "小键盘分隔符",
    **{f"num{i}": f"小键盘 {i}" for i in range(10)},
    "minus": "-", "equal": "=", "comma": ",", "period": ".", "semicolon": ";",
    "slash": "/", "backslash": "\\", "bracket_l": "[", "bracket_r": "]", "quote": "'",
}
_ALIASES = {
    "cmd": "win", "alt_gr": "alt_r", "control": "ctrl", "escape": "esc", "return": "enter",
    "del": "delete", "ins": "insert", "pgup": "page_up", "pgdn": "page_down",
    "backtick": "grave", "`": "grave", "numpadenter": "num_enter",
}
for _modifier in MODIFIERS:
    for _index, (_side, _word, _prefix) in enumerate((("l", "left", "左"), ("r", "right", "右"))):
        _token = f"{_modifier}_{_side}"
        KEY_VK_MAP[_token] = (KEY_VK_MAP[_modifier][_index],)
        _LABELS[_token] = _prefix + " " + _LABELS[_modifier]
        _ALIASES[_word + "_" + _modifier] = _ALIASES[_side + _modifier] = _token

# Prefer explicit left/right names when Windows supplies a sided key.
VK_NAMES = {vk: name for name, values in KEY_VK_MAP.items() for vk in values}
for _name in KEY_VK_MAP:
    _LABELS.setdefault(_name, _name.upper() if len(_name) == 1 else _name.title())
    _ALIASES[_LABELS[_name].lower().replace(" ", "")] = _name
    if _name.startswith("num"):
        _ALIASES[_name.replace("num", "numpad").replace("_", "")] = _name


def _sort_key(name: str) -> int:
    base = name.split("_")[0]
    return MODIFIERS.index(base) if base in MODIFIERS else len(MODIFIERS)


def normalize_hotkey(spec: str) -> str:
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("请填写按住说话的快捷键。")
    tokens, seen = [], set()
    for part in spec.lower().replace(" ", "").split("+"):
        name = _ALIASES.get(part, part)
        if name not in KEY_VK_MAP:
            raise ValueError("无法识别此按键。可点击录制，或输入 F8、右 Alt、Ctrl+Shift+F8 等。")
        if not seen.isdisjoint(KEY_VK_MAP[name]):
            raise ValueError("组合键包含重复按键，请使用不同的按键。")
        seen.update(KEY_VK_MAP[name])
        tokens.append(name)
    return "+".join(sorted(tokens, key=_sort_key))


def parse_hotkey_spec(spec: str) -> list[frozenset[int]]:
    return [frozenset(KEY_VK_MAP[t]) for t in normalize_hotkey(spec or "alt_r").split("+")]


def display_hotkey(spec: str) -> str:
    return " + ".join(_LABELS[t] for t in normalize_hotkey(spec).split("+"))


def display_shortcuts(keyboard: str, mouse: str) -> str:
    label = display_hotkey(keyboard)
    return f"{label} / 鼠标 {3 - MOUSE_CODES[mouse]}" if mouse else label


def _generic(token: str) -> str:
    name = token.split("_")[0]
    return name if name in MODIFIERS else token


def reserved_shortcut(spec: str) -> bool:
    chord = {_generic(t) for t in normalize_hotkey(spec).split("+")}
    return {"ctrl", "alt", "delete"} <= chord or {"win", "l"} <= chord


def shortcut_warning(spec: str) -> str:
    parts = normalize_hotkey(spec).split("+")
    chord = {_generic(t) for t in parts}
    if reserved_shortcut(spec):
        return "Windows 保留此组合，无法可靠监听或拦截。请换一个快捷键。"
    if "win" in chord or chord in ({"alt", "tab"}, {"alt", "f4"}, {"ctrl", "shift", "esc"}):
        return "系统可能优先处理此快捷键，无法保证拦截或接收到松开事件。"
    if chord & {"pause", "print_screen"}:
        return "部分键盘无法报告 Pause 或截屏键的完整按下和松开，建议优先选用功能键。"
    if chord & {"num_lock", "caps_lock", "scroll_lock"}:
        return "锁定键还可能切换大小写、数字输入或滚动状态。建议使用单键并开启拦截。"
    if any(name.startswith("num") for name in parts):
        return "使用小键盘数字时请开启 Num Lock。关闭后部分按键会上报为导航或编辑键。"
    if len(parts) == 1 and not (parts[0].startswith("f") and parts[0][1:].isdigit()):
        return "常用单键会在打字或使用其他快捷键时启动录音，开启拦截还会禁用原按键功能。"
    if len(parts) > 1:
        return "组合键仍会交给前台应用，可能同时执行粘贴、切换输入法等操作。"
    return ""


@dataclass
class CaptureSession:
    """One simultaneous chord only. Mutated under the listener lock, never calls Tk."""
    foreground: Callable[[], bool]
    mouse: bool = False
    parts: list[str] = field(default_factory=list)
    held: set[tuple[int, bool]] = field(default_factory=set)
    complete: bool = False
    error: str = ""
    cancelled: bool = False

    def press(self, key: tuple[int, bool]) -> bool:
        try:
            active = self.foreground()
        except Exception:
            active = False
        if self.cancelled or not active:
            self.cancelled = True
            return False
        vk, _ = key
        if vk == 0x1B:
            self.cancelled = True
            return True
        if self.complete or self.mouse != (vk < 0):
            return False
        token = f"xbutton{-vk}" if self.mouse else VK_NAMES.get(vk)
        if not token:
            self.error = "此按键无法录制，请重新录制或手动输入。"
            self.complete = True
        elif token not in self.parts:
            self.parts.append(token)
        if self.mouse:
            self.complete = True
        self.held.add(key)
        return True

    def release(self, key: tuple[int, bool]) -> None:
        if key in self.held:
            self.complete = True
            self.held.remove(key)

    def preview(self, sided: bool) -> tuple[str, bool, str]:
        if not self.parts or self.error:
            return "", self.complete, self.error
        parts = self.parts
        if self.mouse:
            return parts[0], not self.held, ""
        if not sided and len(parts) > 1:
            generic = [_generic(t) for t in parts]
            parts = [g if generic.count(g) == 1 else t for g, t in zip(generic, parts)]
        try:
            return normalize_hotkey("+".join(parts)), self.complete and not self.held, ""
        except ValueError as exc:
            return "", True, str(exc)
