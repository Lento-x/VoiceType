"""Windows 上下文感知模块：基于原生 UI Automation 读取当前对话框/输入框文本 + 近期转写记忆 + 隐私黑名单。"""

from __future__ import annotations

import concurrent.futures
import ctypes
import ctypes.wintypes as wt
import logging
import queue
import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

# UI Automation Pattern & ControlType 常量
UIA_ValuePatternId = 10002
UIA_TextPatternId = 10014

UIA_ButtonControlTypeId = 50000
UIA_EditControlTypeId = 50004
UIA_ListItemControlTypeId = 50007
UIA_MenuItemControlTypeId = 50011
UIA_ScrollBarControlTypeId = 50014
UIA_TabItemControlTypeId = 50019
UIA_TextControlTypeId = 50020
UIA_ToolBarControlTypeId = 50021
UIA_CustomControlTypeId = 50025
UIA_GroupControlTypeId = 50026
UIA_DataItemControlTypeId = 50029
UIA_DocumentControlTypeId = 50030
UIA_PaneControlTypeId = 50033
UIA_HeaderControlTypeId = 50034
UIA_TitleBarControlTypeId = 50037

_SKIP_CONTROL_TYPES = {
    UIA_ButtonControlTypeId,
    UIA_MenuItemControlTypeId,
    UIA_ScrollBarControlTypeId,
    UIA_TabItemControlTypeId,
    UIA_ToolBarControlTypeId,
    UIA_HeaderControlTypeId,
    UIA_TitleBarControlTypeId,
}

_TEXT_BEARING_TYPES = {
    UIA_TextControlTypeId,
    UIA_EditControlTypeId,
    UIA_DocumentControlTypeId,
    UIA_ListItemControlTypeId,
    UIA_DataItemControlTypeId,
    UIA_CustomControlTypeId,
    UIA_GroupControlTypeId,
}

DEFAULT_PRIVACY_BLACKLIST: tuple[str, ...] = (
    "keepass",
    "1password",
    "bitwarden",
    "lastpass",
    "enpass",
    "dashlane",
    "roboform",
    "密码",
    "口令",
    "网银",
    "银行",
    "支付宝",
    "无痕",
    "inprivate",
    "incognito",
    "login",
    "sign in",
    "credential",
)

# 过滤纯时间/数字/极短噪声（如 "22:05"、"12"）
_NOISE_LINE_RE = re.compile(r"^[\d\s:：/\-.,·•]+$")
_MULTI_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")

# Win32 API 签名（64 位安全）
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE,
    wt.DWORD,
    wt.LPWSTR,
    ctypes.POINTER(wt.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL


@dataclass
class ContextSnapshot:
    """一次录音开始瞬间采集到的上下文快照。"""

    window_title: str = ""
    process_name: str = ""
    draft_text: str = ""
    dialog_text: str = ""
    recent_history: list[str] = field(default_factory=list)
    blocked_by_privacy: bool = False
    elapsed_ms: float = 0.0
    # 仅用于本进程粘贴前的比较，绝不进入提示词、日志或持久化配置。
    focus_id: tuple[int, ...] = field(default=(), repr=False)
    password_field: bool = False

    @property
    def window_key(self) -> tuple[str, str]:
        return (self.process_name.lower(), self.window_title.strip())

    def format_for_prompt(self, max_chars: int = 600) -> str:
        """将上下文格式化为适合注入大模型 Prompt 的紧凑文本。"""
        if self.blocked_by_privacy:
            return ""

        sections: list[str] = []
        if self.window_title:
            header = self.window_title
            if self.process_name:
                header = f"{self.window_title} ({self.process_name})"
            sections.append(f"当前窗口：{header}")

        if self.dialog_text:
            sections.append(f"对话框近期内容：\n{self.dialog_text}")

        if self.draft_text:
            sections.append(f"输入框已有草稿：\n{self.draft_text}")

        if self.recent_history:
            hist_text = "\n".join(f"- {item}" for item in self.recent_history)
            sections.append(f"刚才说过的历史记录：\n{hist_text}")

        if not sections:
            return ""

        combined = "\n\n".join(sections).strip()
        if max_chars > 0 and len(combined) > max_chars:
            # 保留窗口头 + 末尾最新上下文
            if self.window_title and len(sections) > 1:
                head = sections[0][:max_chars // 3]
                budget = max(1, max_chars - len(head) - 3)
                tail = "\n\n".join(sections[1:])
                if len(tail) > budget:
                    tail = "…" + tail[-budget:]
                combined = f"{head}\n\n{tail}"
            else:
                combined = "…" + combined[-max(1, max_chars-1):]
            combined = combined[:max_chars]
        return combined


def get_foreground_window_info() -> tuple[int, str, str]:
    """通过 Win32 API 极速获取当前前台窗口的 (hwnd, 标题, 进程文件名)。"""
    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd:
        return 0, "", ""

    title = ""
    length = int(user32.GetWindowTextLengthW(hwnd))
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()

    proc_name = ""
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                size = wt.DWORD(1024)
                path_buf = ctypes.create_unicode_buffer(size.value)
                if kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(size)):
                    proc_name = Path(path_buf.value).name
            finally:
                kernel32.CloseHandle(handle)
    return hwnd, title, proc_name


def is_privacy_blocked(
    window_title: str,
    process_name: str,
    blacklist: list[str] | tuple[str, ...],
) -> bool:
    """检查当前窗口标题或进程名是否命中隐私跳过黑名单。"""
    haystack = f"{process_name} {window_title}".lower()
    for kw in blacklist:
        token = str(kw).strip().lower()
        if token and token in haystack:
            return True
    return False


def _clean_segment(text: str) -> str:
    if not text:
        return ""
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _MULTI_SPACE_RE.sub(" ", cleaned)
    cleaned = _MULTI_NEWLINE_RE.sub("\n\n", cleaned).strip()
    if len(cleaned) < 2 or _NOISE_LINE_RE.match(cleaned):
        return ""
    return cleaned


class SessionContextMemory:
    """进程内纯内存短期滚动语音记忆（按窗口隔离、带过期时间，永不落盘）。"""

    def __init__(self, max_items: int = 6, ttl_seconds: float = 300.0) -> None:
        self.max_items = max(1, int(max_items))
        self.ttl_seconds = max(10.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[tuple[float, str]]] = {}

    def update_limits(self, max_items: int, ttl_seconds: float) -> None:
        with self._lock:
            self.max_items = max(1, int(max_items))
            self.ttl_seconds = max(10.0, float(ttl_seconds))
            for key, bucket in self._buckets.items():
                self._buckets[key] = deque(bucket, maxlen=self.max_items)

    def clear(self):
        with self._lock:
            self._buckets.clear()

    def record(self, window_key: tuple[str, str], text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(window_key)
            if bucket is None:
                bucket = deque(maxlen=self.max_items)
                self._buckets[window_key] = bucket
            elif bucket.maxlen != self.max_items:
                bucket = deque(bucket, maxlen=self.max_items)
                self._buckets[window_key] = bucket
            # 清理过期项并写入最新记录
            self._prune_bucket(bucket, now)
            if not bucket or bucket[-1][1] != cleaned:
                bucket.append((now, cleaned))
            # 防止长时间运行累积过多旧窗口键
            if len(self._buckets) > 32:
                self._evict_stale_buckets(now)

    def get_recent(self, window_key: tuple[str, str]) -> list[str]:
        now = time.monotonic()
        with self._lock:
            bucket = self._buckets.get(window_key)
            if not bucket:
                return []
            self._prune_bucket(bucket, now)
            return [text for _, text in bucket]

    def _prune_bucket(self, bucket: deque[tuple[float, str]], now: float) -> None:
        while bucket and (now - bucket[0][0]) > self.ttl_seconds:
            bucket.popleft()

    def _evict_stale_buckets(self, now: float) -> None:
        stale_keys = []
        for k, b in self._buckets.items():
            self._prune_bucket(b, now)
            if not b:
                stale_keys.append(k)
        for k in stale_keys:
            self._buckets.pop(k, None)


@dataclass
class _FocusCheck:
    hwnd: int
    focus_id: tuple[int, ...]
    result: concurrent.futures.Future[bool] = field(default_factory=concurrent.futures.Future)


def _runtime_id(element: object) -> tuple[int, ...]:
    """UIA identifiers are opaque. Keep the integer array, never the COM object."""
    try:
        return tuple(int(n) for n in element.GetRuntimeId())  # type: ignore[attr-defined]
    except Exception:
        return ()


class ContextReader:
    """后台 COM 专线程 UIA 上下文采集器 + 滚动记忆管理器。"""

    def __init__(
        self,
        enabled: bool = True,
        read_uia: bool = True,
        use_session_memory: bool = True,
        max_chars: int = 600,
        session_memory_max_items: int = 6,
        session_memory_ttl_seconds: float = 300.0,
        privacy_blacklist: list[str] | tuple[str, ...] | None = None,
        uia_time_budget: float = 0.28,
        uia_max_nodes: int = 180,
    ) -> None:
        self.enabled = bool(enabled)
        self.read_uia = bool(read_uia)
        self.use_session_memory = bool(use_session_memory)
        self.max_chars = max(100, int(max_chars))
        self.privacy_blacklist: list[str] = (
            list(privacy_blacklist) if privacy_blacklist is not None else list(DEFAULT_PRIVACY_BLACKLIST)
        )
        self.uia_time_budget = max(0.08, float(uia_time_budget))
        self.uia_max_nodes = max(30, int(uia_max_nodes))

        self.memory = SessionContextMemory(
            max_items=session_memory_max_items,
            ttl_seconds=session_memory_ttl_seconds,
        )

        self._lock = threading.Lock()
        self._task_queue: queue.Queue[tuple[int, concurrent.futures.Future[ContextSnapshot]] | _FocusCheck | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._stopped = False

        if self.enabled and self.read_uia:
            self._ensure_worker_started()

    def update_settings(
        self,
        enabled: bool,
        read_uia: bool,
        use_session_memory: bool,
        max_chars: int,
        session_memory_max_items: int = 6,
        session_memory_ttl_seconds: float = 300.0,
        privacy_blacklist: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        with self._lock:
            privacy_changed = privacy_blacklist is not None and self.privacy_blacklist != list(privacy_blacklist)
            self.enabled = bool(enabled)
            self.read_uia = bool(read_uia)
            self.use_session_memory = bool(use_session_memory)
            self.max_chars = max(100, int(max_chars))
            if privacy_blacklist is not None:
                self.privacy_blacklist = list(privacy_blacklist)
        if not self.enabled or not self.use_session_memory or privacy_changed:
            self.memory.clear()
        self.memory.update_limits(session_memory_max_items, session_memory_ttl_seconds)
        if self.enabled and self.read_uia:
            self._ensure_worker_started()

    def _ensure_worker_started(self) -> None:
        with self._lock:
            if self._stopped or (self._worker is not None and self._worker.is_alive()):
                return
            self._worker = threading.Thread(
                target=self._uia_worker_loop,
                name="UIAContextWorker",
                daemon=True,
            )
            self._worker.start()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            worker = self._worker
        if worker is not None and worker.is_alive():
            self._task_queue.put(None)
            worker.join(timeout=1.0)

    def record_transcription(self, snapshot: ContextSnapshot | None, text: str) -> None:
        """将刚成功转写的文本写入对应窗口的短期内存记忆。"""
        if not self.enabled or not self.use_session_memory or not text:
            return
        if snapshot is None or snapshot.blocked_by_privacy or not any(snapshot.window_key):
            return
        if is_privacy_blocked(snapshot.window_title, snapshot.process_name, self.privacy_blacklist):
            return
        key = snapshot.window_key
        self.memory.record(key, text)

    def capture_async(self, expected_hwnd: int | None = None) -> concurrent.futures.Future[ContextSnapshot]:
        """在按下快捷键瞬间异步采集当前窗口上下文（不阻塞录音启动）。"""
        fut: concurrent.futures.Future[ContextSnapshot] = concurrent.futures.Future()
        if not self.enabled or self._stopped:
            fut.set_result(ContextSnapshot(blocked_by_privacy=True))
            return fut

        expected = int(user32.GetForegroundWindow() or 0) if expected_hwnd is None else expected_hwnd
        if not expected:
            fut.set_result(ContextSnapshot(blocked_by_privacy=True))
            return fut
        # 若未开启 UIA，则仅用前台窗口标题 + 近期语音记忆，微秒级返回
        if not self.read_uia:
            fut.set_result(self._capture_non_uia_snapshot(expected))
            return fut

        self._ensure_worker_started()
        with self._lock:
            if self._stopped:
                fut.set_result(ContextSnapshot(blocked_by_privacy=True))
            else:
                self._task_queue.put((expected, fut))
        return fut

    def _capture_non_uia_snapshot(self, expected: int) -> ContextSnapshot:
        t0 = time.monotonic()
        hwnd, title, proc_name = get_foreground_window_info()
        if hwnd != expected or not self.enabled:
            return ContextSnapshot(blocked_by_privacy=True)
        if is_privacy_blocked(title, proc_name, self.privacy_blacklist):
            return ContextSnapshot(
                window_title=title,
                process_name=proc_name,
                blocked_by_privacy=True,
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
            )
        snap = ContextSnapshot(window_title=title, process_name=proc_name)
        if self.use_session_memory:
            snap.recent_history = self.memory.get_recent(snap.window_key)
        snap.elapsed_ms = (time.monotonic() - t0) * 1000.0
        return snap

    def matches_capture(self, expected: int, snapshot: ContextSnapshot | None, timeout: float = 0.2) -> bool:
        """额外识别共用原生句柄的不同编辑框。缺少 UIA 标识时沿用原生窗口核对。"""
        if snapshot is None:
            return True
        if snapshot.password_field:
            return False
        if not snapshot.focus_id:
            return True
        check = _FocusCheck(expected, snapshot.focus_id)
        with self._lock:
            if (not expected or self._stopped or not self.enabled or not self.read_uia
                    or self._worker is None or not self._worker.is_alive()):
                return False
            self._task_queue.put(check)
        try:
            return check.result.result(timeout=timeout)
        except (concurrent.futures.TimeoutError, concurrent.futures.CancelledError):
            check.result.cancel()
            return False

    def _check_focus(self, uia: object | None, check: _FocusCheck) -> bool:
        # 只比较标识与密码属性，不再遍历文字，也不在打开系统剪贴板时等待 UIA。
        if (not self.enabled or not self.read_uia or self._stopped or uia is None
                or int(user32.GetForegroundWindow() or 0) != check.hwnd):
            return False
        try:
            element = uia.GetFocusedElement()  # type: ignore[attr-defined]
            return (element is not None and not element.CurrentIsPassword
                    and _runtime_id(element) == check.focus_id
                    and int(user32.GetForegroundWindow() or 0) == check.hwnd)
        except Exception:
            return False

    # ---- 专用 COM STA 线程（避免任何跨线程 COM 公寓错误） ----

    def _uia_worker_loop(self) -> None:
        uia = None
        uia_mod = None
        com_initialized = False

        try:
            import comtypes
            import comtypes.client

            comtypes.CoInitialize()
            com_initialized = True
            # 纯内存生成 UIA 类型库绑定，完全避免 PyInstaller 单文件只读目录问题
            comtypes.client.gen_dir = None
            uia_mod = comtypes.client.GetModule("UIAutomationCore.dll")
            uia = comtypes.client.CreateObject(
                "{ff48dba4-60ef-4201-aa87-54103eef594e}",
                interface=uia_mod.IUIAutomation,
            )
            logger.info("Windows UIA 上下文引擎已就绪")
        except Exception as exc:
            logger.warning("初始化 Windows UIA 失败，将自动降级为仅窗口标题 + 近期记忆模式: %s", exc)

        try:
            while True:
                task = self._task_queue.get()
                if task is None:
                    break
                if isinstance(task, _FocusCheck):
                    if task.result.set_running_or_notify_cancel():
                        task.result.set_result(self._check_focus(uia, task))
                    continue
                expected, fut = task
                if not fut.set_running_or_notify_cancel():
                    continue
                try:
                    snap = self._perform_capture(uia, uia_mod, expected)
                    if not self.enabled or expected != int(user32.GetForegroundWindow() or 0):
                        snap = ContextSnapshot(blocked_by_privacy=True)
                except Exception:
                    logger.debug("采集窗口上下文失败，本次不使用上下文")
                    snap = ContextSnapshot(blocked_by_privacy=True)
                fut.set_result(snap)
        finally:
            uia = None
            if com_initialized:
                try:
                    import comtypes

                    comtypes.CoUninitialize()
                except Exception:
                    pass

    def _perform_capture(self, uia: object | None, uia_mod: object | None, expected: int) -> ContextSnapshot:
        t0 = time.monotonic()
        hwnd, title, proc_name = get_foreground_window_info()

        if not self.enabled or self._stopped or hwnd != expected:
            return ContextSnapshot(blocked_by_privacy=True)
        if is_privacy_blocked(title, proc_name, self.privacy_blacklist):
            logger.info("当前窗口命中隐私黑名单，跳过上下文读取")
            return ContextSnapshot(
                window_title=title,
                process_name=proc_name,
                blocked_by_privacy=True,
                elapsed_ms=(time.monotonic() - t0) * 1000.0,
            )

        snap = ContextSnapshot(window_title=title, process_name=proc_name)

        if uia is not None and uia_mod is not None and self.read_uia:
            deadline = t0 + self.uia_time_budget
            focused = None
            try:
                focused = uia.GetFocusedElement()  # type: ignore[attr-defined]
            except Exception:
                focused = None

            if focused is not None:
                # 密码输入框立即跳过全部上下文采集
                try:
                    if bool(focused.CurrentIsPassword):
                        logger.info("检测到密码输入框，跳过上下文读取")
                        snap.blocked_by_privacy = True
                        snap.password_field = True
                        snap.elapsed_ms = (time.monotonic() - t0) * 1000.0
                        return snap
                except Exception:
                    # 无法确认是否为密码输入框时，不读取任何内容。
                    return ContextSnapshot(blocked_by_privacy=True)

                snap.focus_id = _runtime_id(focused)

                # 1. 读取当前焦点输入框草稿（光标附近或末尾）
                draft = self._read_element_text(focused, uia_mod, max_chars=260)
                if draft:
                    snap.draft_text = draft

                # 2. 逆序向上查找相邻对话框/聊天记录区文本（严格限时 + 限节点数）
                if time.monotonic() < deadline:
                    snap.dialog_text = self._read_nearby_dialog_text(
                        uia=uia,
                        uia_mod=uia_mod,
                        focused=focused,
                        hwnd=hwnd,
                        exclude_texts={title, snap.draft_text},
                        deadline=deadline,
                        max_chars=max(200, int(self.max_chars * 0.72)),
                    )

        if self.use_session_memory:
            snap.recent_history = self.memory.get_recent(snap.window_key)

        snap.elapsed_ms = (time.monotonic() - t0) * 1000.0
        logger.debug(
            "上下文采集完成 (%.1fms): draft=%d字 dialog=%d字 history=%d条",
            snap.elapsed_ms,
            len(snap.draft_text),
            len(snap.dialog_text),
            len(snap.recent_history),
        )
        return snap

    def _read_element_text(self, elem: object, uia_mod: object, max_chars: int = 260) -> str:
        """读取焦点编辑控件中的草稿文本（优先 TextPattern 光标附近，回退 ValuePattern）。"""
        # 1. TextPattern（Chrome/Edge/VS Code/Word/Electron 等）
        try:
            pat = elem.GetCurrentPattern(UIA_TextPatternId)  # type: ignore[attr-defined]
            if pat:
                tp = pat.QueryInterface(uia_mod.IUIAutomationTextPattern)  # type: ignore[attr-defined]
                # 优先取当前光标前后的局部段落，避免大型文档耗时
                try:
                    selections = tp.GetSelection()
                    if selections and selections.Length > 0:
                        sel = selections.GetElement(0).Clone()
                        # TextPatternRangeEndpoint_Start = 0, TextUnit_Character = 0
                        try:
                            sel.MoveEndpointByUnit(0, 0, -max_chars)
                        except Exception:
                            pass
                        raw = sel.GetText(max_chars + 40) or ""
                        cleaned = _clean_segment(raw)
                        if cleaned:
                            return cleaned[-max_chars:]
                except Exception:
                    pass

                doc = tp.DocumentRange
                if doc:
                    raw = doc.GetText(max(1200, max_chars * 4)) or ""
                    cleaned = _clean_segment(raw)
                    if cleaned:
                        return cleaned[-max_chars:]
        except Exception:
            pass

        # 2. ValuePattern（传统 Edit、记事本、微信/QQ 输入框等）
        try:
            pat = elem.GetCurrentPattern(UIA_ValuePatternId)  # type: ignore[attr-defined]
            if pat:
                vp = pat.QueryInterface(uia_mod.IUIAutomationValuePattern)  # type: ignore[attr-defined]
                raw = vp.CurrentValue or ""
                cleaned = _clean_segment(raw)
                if cleaned:
                    return cleaned[-max_chars:]
        except Exception:
            pass

        return ""

    def _read_nearby_dialog_text(
        self,
        uia: object,
        uia_mod: object,
        focused: object,
        hwnd: int,
        exclude_texts: set[str],
        deadline: float,
        max_chars: int,
    ) -> str:
        """从焦点控件逐层向上回溯，逆序扫描兄弟/父容器末尾文本，快速捕获最新对话消息。"""
        walker = uia.ControlViewWalker  # type: ignore[attr-defined]
        focused_runtime_id: tuple[int, ...] = ()
        try:
            rid = focused.GetRuntimeId()  # type: ignore[attr-defined]
            if rid:
                focused_runtime_id = tuple(rid)
        except Exception:
            pass

        # 收集从最新（最底部）到较早的文本片段
        collected_rev: list[str] = []
        seen: set[str] = {t.strip() for t in exclude_texts if t and t.strip()}
        total_chars = 0
        visited_nodes = 0

        def _same_runtime_id(node: object, target_rid: tuple[int, ...]) -> bool:
            if not target_rid:
                return False
            try:
                rid = node.GetRuntimeId()  # type: ignore[attr-defined]
                return bool(rid) and tuple(rid) == target_rid
            except Exception:
                return False

        def _extract_node_snippet(node: object) -> str:
            try:
                if bool(node.CurrentIsPassword) or bool(node.CurrentIsOffscreen):  # type: ignore[attr-defined]
                    return ""
                ctype = int(node.CurrentControlType)  # type: ignore[attr-defined]
            except Exception:
                return ""

            if ctype in _SKIP_CONTROL_TYPES:
                return ""

            # 对 Text / ListItem / DataItem 直接读取 Name（极快）
            if ctype in (UIA_TextControlTypeId, UIA_ListItemControlTypeId, UIA_DataItemControlTypeId):
                try:
                    name = _clean_segment(str(node.CurrentName or ""))  # type: ignore[attr-defined]
                    if name:
                        return name
                except Exception:
                    pass

            # 对 Document / Edit 尝试读取末尾文本（例如聊天网页的对话容器）
            if ctype in (UIA_DocumentControlTypeId, UIA_EditControlTypeId):
                txt = self._read_element_text(node, uia_mod, max_chars=max_chars)
                if txt:
                    return txt

            return ""

        def _scan_subtree_reverse(root_node: object, skip_rid: tuple[int, ...], depth: int) -> None:
            nonlocal total_chars, visited_nodes
            if (
                depth > 7
                or visited_nodes >= self.uia_max_nodes
                or total_chars >= max_chars
                or time.monotonic() >= deadline
            ):
                return

            if _same_runtime_id(root_node, skip_rid) or _same_runtime_id(root_node, focused_runtime_id):
                return

            visited_nodes += 1
            try:
                if bool(root_node.CurrentIsPassword) or bool(root_node.CurrentIsOffscreen):  # type: ignore[attr-defined]
                    return
                ctype = int(root_node.CurrentControlType)  # type: ignore[attr-defined]
                if ctype in _SKIP_CONTROL_TYPES:
                    return
            except Exception:
                return

            # 先向最底部（最新消息）子节点深入
            child = None
            try:
                child = walker.GetLastChildElement(root_node)
            except Exception:
                child = None

            if child is not None:
                sibling_budget = 24
                cur = child
                while (
                    cur is not None
                    and sibling_budget > 0
                    and visited_nodes < self.uia_max_nodes
                    and total_chars < max_chars
                    and time.monotonic() < deadline
                ):
                    sibling_budget -= 1
                    _scan_subtree_reverse(cur, skip_rid, depth + 1)
                    try:
                        cur = walker.GetPreviousSiblingElement(cur)
                    except Exception:
                        break
                # 若当前是 ListItem 且子节点未提取到任何内容，兜底读自身 Name（如微信聊天项）
                if ctype == UIA_ListItemControlTypeId and total_chars < max_chars:
                    snippet = _extract_node_snippet(root_node)
                    if snippet and snippet not in seen:
                        seen.add(snippet)
                        collected_rev.append(snippet)
                        total_chars += len(snippet) + 1
                return

            # 叶子节点提取文本
            if ctype in _TEXT_BEARING_TYPES:
                snippet = _extract_node_snippet(root_node)
                if snippet and snippet not in seen:
                    seen.add(snippet)
                    collected_rev.append(snippet)
                    total_chars += len(snippet) + 1

        # 从焦点控件向上爬最多 4 层，扫描每一层的兄弟子树（优先紧邻输入框上方的聊天区）
        current = focused
        prev_rid = focused_runtime_id
        for _level in range(4):
            if total_chars >= max_chars or visited_nodes >= self.uia_max_nodes or time.monotonic() >= deadline:
                break
            try:
                parent = walker.GetParentElement(current)
            except Exception:
                break
            if parent is None:
                break
            try:
                # 不要越界爬到整个桌面 Root（pid == 0）
                if int(parent.CurrentProcessId) == 0:
                    break
            except Exception:
                break

            # 先扫描紧邻当前节点之前的兄弟节点（通常是位于输入框上方的消息区）
            sib = None
            try:
                sib = walker.GetPreviousSiblingElement(current)
            except Exception:
                sib = None
            sib_limit = 10
            while (
                sib is not None
                and sib_limit > 0
                and total_chars < max_chars
                and visited_nodes < self.uia_max_nodes
                and time.monotonic() < deadline
            ):
                sib_limit -= 1
                _scan_subtree_reverse(sib, prev_rid, depth=0)
                try:
                    sib = walker.GetPreviousSiblingElement(sib)
                except Exception:
                    break

            try:
                prid = parent.GetRuntimeId()
                prev_rid = tuple(prid) if prid else ()
            except Exception:
                prev_rid = ()
            current = parent

        # 如果向上爬未拿到内容（例如聚焦在顶级文档窗口），尝试从前台窗口句柄轻量扫描一次
        if not collected_rev and hwnd and time.monotonic() < deadline:
            try:
                win_elem = uia.ElementFromHandle(hwnd)  # type: ignore[attr-defined]
                if win_elem is not None:
                    _scan_subtree_reverse(win_elem, focused_runtime_id, depth=0)
            except Exception:
                pass

        if not collected_rev:
            return ""

        # 反转回时间先后顺序（从早到晚）
        collected_rev.reverse()
        joined = "\n".join(collected_rev).strip()
        if len(joined) > max_chars:
            joined = "…" + joined[-max_chars:]
        return joined
