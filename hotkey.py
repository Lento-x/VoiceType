"""Windows 全局按住说话。仅在钩子中处理匹配和拦截，录音由工作线程派发。"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

from pynput import keyboard

from input_origin import is_own_input

logger = logging.getLogger(__name__)

# Windows 键盘消息常量
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

# 低级键盘钩子标志：事件由 SendInput 等程序注入
LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02

# 常用键名到 Windows Virtual-Key (VK) 码映射
# 数值支持 tuple，表示“任意一个 VK 均可匹配”（例如通用 ctrl 匹配左/右 Ctrl）
KEY_VK_MAP: dict[str, tuple[int, ...]] = {
    # 修饰键
    "alt_r": (0xA5,),       # VK_RMENU
    "right_alt": (0xA5,),
    "ralt": (0xA5,),
    "alt_gr": (0xA5,),
    "alt_l": (0xA4,),       # VK_LMENU
    "left_alt": (0xA4,),
    "lalt": (0xA4,),
    "alt": (0xA4, 0xA5, 0x12),
    "ctrl_r": (0xA3,),      # VK_RCONTROL
    "right_ctrl": (0xA3,),
    "rctrl": (0xA3,),
    "ctrl_l": (0xA2,),      # VK_LCONTROL
    "left_ctrl": (0xA2,),
    "lctrl": (0xA2,),
    "ctrl": (0xA2, 0xA3, 0x11),
    "shift_r": (0xA1,),     # VK_RSHIFT
    "right_shift": (0xA1,),
    "rshift": (0xA1,),
    "shift_l": (0xA0,),     # VK_LSHIFT
    "left_shift": (0xA0,),
    "lshift": (0xA0,),
    "shift": (0xA0, 0xA1, 0x10),
    "win_l": (0x5B,),       # VK_LWIN
    "win_r": (0x5C,),       # VK_RWIN
    "win": (0x5B, 0x5C),
    "cmd": (0x5B, 0x5C),
    # 功能键 F1 - F12
    **{f"f{i}": (0x6F + i,) for i in range(1, 13)},
    # 常用特殊键
    "caps_lock": (0x14,),
    "capslock": (0x14,),
    "scroll_lock": (0x91,),
    "pause": (0x13,),
    "insert": (0x2D,),
    "space": (0x20,),
    "tab": (0x09,),
    "esc": (0x1B,),
    "escape": (0x1B,),
    "backspace": (0x08,),
    "delete": (0x2E,),
    "home": (0x24,),
    "end": (0x23,),
    "page_up": (0x21,),
    "page_down": (0x22,),
    "grave": (0xC0,),       # `~ 键
    "backtick": (0xC0,),
    "`": (0xC0,),
}


def parse_hotkey_spec(spec: str) -> list[frozenset[int]]:
    """将快捷键字符串（如 'alt_r'、'f2'、'ctrl+alt'）解析为 VK 集合列表。"""
    cleaned = (spec or "alt_r").strip().lower().replace(" ", "")
    if not cleaned:
        cleaned = "alt_r"

    parts = cleaned.split("+")
    if not all(parts):
        raise ValueError(f"无效的快捷键配置: {spec!r}")

    groups: list[frozenset[int]] = []
    for part in parts:
        if part in KEY_VK_MAP:
            groups.append(frozenset(KEY_VK_MAP[part]))
        elif len(part) == 1 and ("a" <= part <= "z" or "0" <= part <= "9"):
            groups.append(frozenset((ord(part.upper()),)))
        else:
            raise ValueError(
                f"不支持的快捷键名称: {part!r}（支持 alt_r / f2 / f8 / ctrl_r / caps_lock / ctrl+alt 等）"
            )
        if any(groups[-1] & previous for previous in groups[:-1]):
            raise ValueError("组合键包含重复按键，请使用不同的按键。")
    return groups


class HoldHotkeyListener:
    """A hold lasts until the last matching input has been released."""

    def __init__(
        self,
        hotkey: str,
        on_press: Callable[[], None],
        on_release: Callable[[], None],
        suppress_hotkey: bool = True,
        on_prepare: Callable[[], None] | None = None,
        *,
        allow_injected_hotkey: bool = True,
    ) -> None:
        self._hotkey_spec = hotkey
        self._vk_groups = parse_hotkey_spec(hotkey)
        self._suppress_hotkey = bool(suppress_hotkey) and len(self._vk_groups) == 1
        self._on_press = on_press
        self._on_release = on_release
        self._on_prepare = on_prepare

        self._lock = threading.Lock()
        self._allow_injected = allow_injected_hotkey
        # Only store matching keys. A physical and a remapped hold can overlap.
        # Remember suppression until key-up, even across a settings change.
        self._keys: dict[tuple[int, bool], bool] = {}
        self._retired: dict[tuple[int, bool], bool] = {}
        self._is_active: bool = False
        self._running: bool = False
        self._queued_presses = 0

        self._event_queue: queue.Queue[str | None] = queue.Queue()
        self._dispatch_thread: threading.Thread | None = None
        self._listener: keyboard.Listener | None = None

    @property
    def hotkey(self) -> str:
        return self._hotkey_spec

    def start(self) -> None:
        """启动全局键盘监听。"""
        with self._lock:
            if self._running:
                return
            self._running = True
            self._keys.clear()
            self._retired.clear()
            self._is_active = False

        self.request_prepare()
        self._dispatch_thread = threading.Thread(
            target=self._dispatch_loop,
            name="HotkeyDispatcher",
            daemon=True,
        )
        self._dispatch_thread.start()

        self._listener = keyboard.Listener(
            win32_event_filter=self._win32_event_filter,
        )
        self._listener.start()
        logger.info(
            "全局快捷键监听已启动: hotkey=%s (suppress=%s)",
            self._hotkey_spec,
            self._suppress_hotkey,
        )

    def stop(self) -> None:
        """停止键盘监听并释放钩子。"""
        with self._lock:
            if not self._running:
                return
            self._running = False
            self._keys.clear()
            self._retired.clear()
            self._is_active = False

        listener = self._listener
        self._listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception as exc:
                logger.debug("停止 pynput Listener 异常: %s", exc)

        self._event_queue.put(None)
        if self._dispatch_thread is not None and self._dispatch_thread.is_alive():
            self._dispatch_thread.join(timeout=1.0)
        self._dispatch_thread = None

    def update_hotkey(self, hotkey: str, suppress_hotkey: bool = True, *,
                      allow_injected_hotkey: bool = True) -> None:
        """热更新快捷键配置。"""
        new_groups = parse_hotkey_spec(hotkey)
        with self._lock:
            if set(new_groups) != set(self._vk_groups):
                # 更新键位时结束已按下的旧组合；仅改其他设置时保留按键状态。
                self._retired.update(self._keys)
                self._keys.clear()
            elif not allow_injected_hotkey:
                for key in tuple(self._keys):
                    if key[1]:
                        self._retired[key] = self._keys.pop(key)
            self._allow_injected = allow_injected_hotkey
            self._hotkey_spec = hotkey
            self._vk_groups = new_groups
            self._suppress_hotkey = bool(suppress_hotkey) and len(new_groups) == 1
            self._sync_hold()
        logger.info("快捷键已更新为: %s (suppress=%s)", hotkey, self._suppress_hotkey)

    def request_prepare(self) -> None:
        # Preparation and capture start must share a worker. No driver calls
        # on the keyboard hook or the Tk thread.
        with self._lock:
            if self._running and self._on_prepare is not None:
                self._event_queue.put("prepare")

    def current_press_held(self) -> bool:
        """True only while the dispatched press still owns this hold."""
        with self._lock:
            # A slow driver may have seen release + a new press by now.
            return self._running and self._is_active and not self._queued_presses

    def _sync_hold(self) -> None:
        pressed = {vk for vk, _ in self._keys}
        active = all(not pressed.isdisjoint(group) for group in self._vk_groups)
        if active != self._is_active:
            self._is_active = active
            if active:
                self._queued_presses += 1
            self._event_queue.put("press" if active else "release")

    def _key_event(self, vk: int, injected: bool, down: bool) -> bool:
        key = (vk, injected)
        if key in self._retired:
            return self._retired[key] if down else self._retired.pop(key)
        if key in self._keys:
            if down:
                return self._keys[key]
            block = self._keys.pop(key)
        elif (down and (self._allow_injected or not injected)
              and any(vk in group for group in self._vk_groups)):
            block = self._keys[key] = self._suppress_hotkey
        else:
            return False
        self._sync_hold()
        return block

    def _win32_event_filter(self, msg: int, data: object) -> bool:
        """Windows WH_KEYBOARD_LL 事件过滤入口（必须极快返回，不可阻塞）。"""
        flags = getattr(data, "flags", 0)
        if is_own_input(data):
            return True

        vk_code = int(getattr(data, "vkCode", 0))
        is_down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
        is_up = msg in (WM_KEYUP, WM_SYSKEYUP)
        if not is_down and not is_up:
            return True

        injected = bool(flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))
        with self._lock:
            should_suppress = self._key_event(vk_code, injected, is_down)
            listener = self._listener
        if should_suppress and listener is not None:
            # 拦截系统默认行为（如右 Alt 聚焦菜单栏、F2 触发重命名）
            listener.suppress_event()

        return True

    def _dispatch_loop(self) -> None:
        while True:
            event = self._event_queue.get()
            if event is None:
                break
            try:
                if event == "press":
                    with self._lock:
                        self._queued_presses -= 1
                    self._on_press()
                elif event == "release":
                    try:
                        self._on_release()
                    finally:
                        self.request_prepare()
                elif event == "prepare" and self._on_prepare is not None:
                    if self._running:
                        self._on_prepare()
            except Exception:
                logger.exception("处理快捷键事件 '%s' 时发生未捕获异常", event)
