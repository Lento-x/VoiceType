"""Windows 全局按住说话。仅在钩子中处理匹配和拦截，录音由工作线程派发。"""

from __future__ import annotations

import logging
import queue
import threading
from typing import Callable

from pynput import keyboard, mouse

from input_origin import is_own_input
from hotkey_keys import CaptureSession, MOUSE_CODES, NUM_ENTER, normalize_mouse, parse_hotkey_spec

logger = logging.getLogger(__name__)

# Windows 键盘消息常量
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

# 低级键盘钩子标志：事件由 SendInput 等程序注入
LLKHF_INJECTED = 0x10
LLKHF_LOWER_IL_INJECTED = 0x02
WM_XBUTTONDOWN, WM_XBUTTONUP = 0x020B, 0x020C
LLMHF_INJECTED, LLMHF_LOWER_IL_INJECTED = 1, 2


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
        mouse_hotkey: str = "",
        suppress_mouse_hotkey: bool = True,
    ) -> None:
        self._hotkey_spec = hotkey
        self._vk_groups = parse_hotkey_spec(hotkey)
        self._suppress_hotkey = bool(suppress_hotkey) and len(self._vk_groups) == 1
        self._on_press = on_press
        self._on_release = on_release
        self._on_prepare = on_prepare

        self._lock = threading.Lock()
        # Never acquire this lock in either hook. Installing/joining a listener
        # while holding the state lock can deadlock a pending Windows callback.
        self._lifecycle = threading.RLock()
        self._allow_injected = allow_injected_hotkey
        self._mouse_code = MOUSE_CODES[normalize_mouse(mouse_hotkey)]
        self._suppress_mouse = suppress_mouse_hotkey
        # Only store matching keys. A physical and a remapped hold can overlap.
        # Remember suppression until key-up, even across a settings change.
        self._keys: dict[tuple[int, bool], bool] = {}
        self._retired: dict[tuple[int, bool], bool] = {}
        self._capture: CaptureSession | None = None
        self._is_active: bool = False
        self._running: bool = False
        self._queued_presses = 0

        self._event_queue: queue.Queue[str | None] = queue.Queue()
        self._dispatch_thread: threading.Thread | None = None
        self._listener: keyboard.Listener | None = None
        self._mouse_listener: mouse.Listener | None = None
        self._stopped = False

    @property
    def hotkey(self) -> str:
        return self._hotkey_spec

    @staticmethod
    def _close_hook(listener) -> None:
        if listener is not None:
            try:
                listener.stop()
                listener.join(timeout=1.0)
            except Exception:
                logger.warning("停止快捷键监听时遇到异常", exc_info=True)

    def _enable_mouse(self) -> None:
        if not self._running or self._mouse_listener is not None:
            return
        listener = mouse.Listener(win32_event_filter=self._mouse_filter)
        self._mouse_listener = listener
        try:
            listener.start()
            listener.wait()
        except Exception:
            self._mouse_listener = None
            self._close_hook(listener)
            raise

    def _reconcile_mouse(self) -> None:
        with self._lifecycle:
            with self._lock:
                # If down was swallowed, consume its matching up before detaching.
                needed = (self._mouse_code or (self._capture and self._capture.mouse)
                          or any(code < 0 for code, _ in self._retired))
            if needed:
                self._enable_mouse()
            elif self._mouse_listener is not None:
                listener, self._mouse_listener = self._mouse_listener, None
                self._close_hook(listener)

    def start(self) -> None:
        with self._lifecycle:
            if self._running:
                return
            if self._dispatch_thread and self._dispatch_thread.is_alive():
                raise RuntimeError("上一轮快捷键监听仍在退出。")
            with self._lock:
                self._stopped = False
                self._running = True
                self._keys.clear()
                self._retired.clear()
                self._queued_presses = 0
                self._is_active = False
                self._event_queue = queue.Queue()
            self.request_prepare()
            self._dispatch_thread = threading.Thread(
                target=self._dispatch_loop, name="HotkeyDispatcher", daemon=True)
            self._dispatch_thread.start()
            try:
                self._listener = keyboard.Listener(win32_event_filter=self._win32_event_filter)
                self._listener.start()
                self._listener.wait()
                self._reconcile_mouse()
            except Exception:
                self.stop()
                raise

    def stop(self) -> None:
        with self._lifecycle:
            if not self._running:
                return
            with self._lock:
                self._running = False
                self._stopped = True
                self._capture = None
                self._keys.clear()
                self._retired.clear()
                self._is_active = False
            self._close_hook(self._mouse_listener)
            self._close_hook(self._listener)
            self._mouse_listener = self._listener = None
            self._event_queue.put(None)
            worker = self._dispatch_thread
        if worker is not None and worker != threading.current_thread():
            worker.join(timeout=1.0)

    def update_hotkey(self, hotkey: str, suppress_hotkey: bool = True, *,
                      allow_injected_hotkey: bool = True, mouse_hotkey: str = "",
                      suppress_mouse_hotkey: bool = True) -> None:
        """Change only affected holds. A second device may still be recording."""
        groups = parse_hotkey_spec(hotkey)
        code = MOUSE_CODES[normalize_mouse(mouse_hotkey)]
        with self._lifecycle:
            if code:
                self._enable_mouse()
            with self._lock:
                keyboard_changed = set(groups) != set(self._vk_groups)
                for key in tuple(self._keys):
                    vk, injected = key
                    changed = code != self._mouse_code if vk < 0 else keyboard_changed
                    if changed or (injected and not allow_injected_hotkey):
                        self._retired[key] = self._keys.pop(key)
                self._allow_injected = allow_injected_hotkey
                self._mouse_code = code
                self._suppress_mouse = suppress_mouse_hotkey
                self._hotkey_spec = hotkey
                self._vk_groups = groups
                self._suppress_hotkey = bool(suppress_hotkey) and len(groups) == 1
                self._sync_hold()
            self._reconcile_mouse()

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
        active = self._mouse_code in pressed or all(not pressed.isdisjoint(group) for group in self._vk_groups)
        if active != self._is_active:
            self._is_active = active
            if active:
                self._queued_presses += 1
            self._event_queue.put("press" if active else "release")

    def begin_capture(self, foreground: Callable[[], bool], *, mouse: bool = False) -> None:
        """Divert one chord to the settings dialog without reinstalling the hook."""
        with self._lifecycle:
            with self._lock:
                if self._is_active or self._stopped:
                    raise RuntimeError("请先松开录音快捷键，再录制新按键。")
                self._retired.update(self._keys)
                self._keys.clear()
                self._capture = CaptureSession(foreground, mouse)
            try:
                self._reconcile_mouse()
            except Exception:
                self.end_capture()
                raise

    def capture_preview(self, sided: bool = False) -> tuple[str, bool, str] | None:
        with self._lock:
            if self._capture is None or self._capture.cancelled:
                return None
            return self._capture.preview(sided)

    def end_capture(self) -> None:
        with self._lifecycle:
            with self._lock:
                self._capture = None
            self._reconcile_mouse()

    def _input_event(self, vk: int, injected: bool, down: bool) -> bool:
        if self._stopped:
            return False
        key = (vk, injected)
        if key in self._retired:
            if not down and self._capture:
                self._capture.release(key)
            if not down and vk < 0 and not self._mouse_code and self._running:
                self._event_queue.put("mouse_idle")
            return self._retired[key] if down else self._retired.pop(key)
        if self._capture:
            if down and (not injected or self._allow_injected) and self._capture.press(key):
                self._retired[key] = True
                return True
            return False
        if key in self._keys:
            if down:
                return self._keys[key]
            block = self._keys.pop(key)
        elif not down or (injected and not self._allow_injected):
            return False
        elif vk < 0 and vk == self._mouse_code:
            block = self._keys[key] = self._suppress_mouse
        elif vk > 0 and any(vk in group for group in self._vk_groups):
            block = self._keys[key] = self._suppress_hotkey
        else:
            return False
        self._sync_hold()
        return block

    def _win32_event_filter(self, msg: int, data: object) -> bool:
        """Windows WH_KEYBOARD_LL 事件过滤入口（必须极快返回，不可阻塞）。"""
        flags = getattr(data, "flags", 0)
        if is_own_input(data):
            return False

        vk_code = int(getattr(data, "vkCode", 0))
        if vk_code == 0x0D and flags & 1:
            vk_code = NUM_ENTER
        is_down = msg in (WM_KEYDOWN, WM_SYSKEYDOWN)
        is_up = msg in (WM_KEYUP, WM_SYSKEYUP)
        if not is_down and not is_up:
            return False

        injected = bool(flags & (LLKHF_INJECTED | LLKHF_LOWER_IL_INJECTED))
        with self._lock:
            should_suppress = self._input_event(vk_code, injected, is_down)
            listener = self._listener
        if should_suppress and listener is not None:
            # 拦截系统默认行为（如右 Alt 聚焦菜单栏、F2 触发重命名）
            listener.suppress_event()

        # No high-level callbacks. Skip pynput's text translation of daily typing.
        return False

    def _mouse_filter(self, msg: int, data: object) -> bool:
        # False skips pynput's high-level callbacks only. suppress_event is
        # the sole operation that consumes an event on the Windows hook chain.
        if msg not in (WM_XBUTTONDOWN, WM_XBUTTONUP) or is_own_input(data):
            return False
        button = (data.mouseData >> 16) & 0xFFFF
        if button not in (1, 2):
            return False
        injected = bool(data.flags & (LLMHF_INJECTED | LLMHF_LOWER_IL_INJECTED))
        with self._lock:
            suppress = self._input_event(-button, injected, msg == WM_XBUTTONDOWN)
            listener = self._mouse_listener
        if suppress and listener is not None:
            listener.suppress_event()
        return False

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
                elif event == "mouse_idle":
                    self._reconcile_mouse()
                elif event == "prepare" and self._on_prepare is not None:
                    if self._running:
                        self._on_prepare()
            except Exception:
                logger.exception("处理快捷键事件 '%s' 时发生未捕获异常", event)
