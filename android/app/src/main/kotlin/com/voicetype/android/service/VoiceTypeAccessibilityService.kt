package com.voicetype.android.service

import android.accessibilityservice.AccessibilityService
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.content.res.Configuration
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Rect
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.util.AccessibilityAutoHealer
import com.voicetype.android.util.AppDiagnostics
import com.voicetype.android.util.PermissionHelper
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.lang.ref.WeakReference
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlin.math.abs

/**
 * 输入框焦点探针与文字直填通道。持有透明锚点，可将自身提升为 specialUse 前台服务。
 * 录音和独立悬浮窗的生命周期交由 VoiceTypeEngine 管理。
 * - 只负责感知“用户当前是否真正点进了某个输入框”，并把状态汇报给软件自身的 VoiceTypeEngine；
 * - 严格过滤未聚焦输入框、桌面 Launcher 与键盘收起状态：没点进输入框绝不弹窗，收起键盘或回到桌面立即收起；
 * - 转写完成后受 VoiceTypeEngine 委托，将文字直接写入光标所在输入框。
 */
class VoiceTypeAccessibilityService : AccessibilityService() {

    private var launcherPackages: Set<String> = emptySet()

    private var savedEditNode: AccessibilityNodeInfo? = null
    private var lastValidEditableBounds: Rect? = null
    private var keepAlivePixelView: View? = null
    private var pendingClipboardRestore: Job? = null
    private var pendingClipLabel: String? = null
    private var pendingOriginalClip: ClipData? = null

    // 软键盘开合状态追踪：解决 Android 收起键盘后 EditText.isFocused 仍残留 true 导致悬浮球不消失的问题
    private var wasImeOpen: Boolean = false
    private var keyboardDismissedAfterFocus: Boolean = false
    private var justClickedEditableUntilMs: Long = 0L
    private var justClickedEditableBounds: Rect? = null
    private var lastFocusedPackage: String = ""

    override fun onServiceConnected() {
        try {
            super.onServiceConnected()
            VoiceTypeEngine.init(applicationContext)
            // 有些系统快速重绑会复用同一个 Service 实例，但旧窗口令牌已被收回。
            if (instance === this || keepAlivePixelView != null) releaseConnection()
            if (probes.coroutineContext[Job]?.isActive != true) probes = newProbeScope()
            if (!SettingsRepository.getInstance(applicationContext).current.masterEnabled) {
                disableSelfQuietly()
                return
            }
            launcherPackages = PermissionHelper.getLauncherPackages(applicationContext)
            instance = this
            _isConnected.value = true
            attachLiTiaotiaoKeepAlivePixel()
            promoteSelfToForegroundQuietly()
            VoiceTypeEngine.onAccessibilityHostAvailable()
            requestProbe()
            AppDiagnostics.log(if (keepAlivePixelView != null) "无障碍服务已连接，透明锚点已挂载" else "无障碍服务已连接，透明锚点不可用")
            Log.i(TAG, "VoiceTypeAccessibilityService 探针已连接")
        } catch (t: Throwable) {
            AppDiagnostics.logError("onServiceConnected", t)
        }
    }

    /**
     * 保留 OriginOS 适配采用的 1×1 透明、不可聚焦、不可触摸的无障碍锚点。
     * 它降低部分机型的冻结概率，实际调度由系统决定。输入按钮独立显示或隐藏。
     */
    private fun attachLiTiaotiaoKeepAlivePixel() {
        if (keepAlivePixelView != null) return
        try {
            val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
            val v = View(this).apply {
                setBackgroundColor(Color.TRANSPARENT)
            }
            val lp = WindowManager.LayoutParams(
                1,
                1,
                WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                    WindowManager.LayoutParams.FLAG_HARDWARE_ACCELERATED,
                PixelFormat.TRANSPARENT,
            ).apply {
                gravity = Gravity.BOTTOM or Gravity.START
                x = 0
                y = 0
            }
            wm.addView(v, lp)
            keepAlivePixelView = v
        } catch (t: Throwable) {
            Log.d(TAG, "挂载 1x1 保活锚点跳过: ${t.message}")
        }
    }

    private fun detachLiTiaotiaoKeepAlivePixel() {
        val v = keepAlivePixelView ?: return
        keepAlivePixelView = null
        try {
            val wm = getSystemService(Context.WINDOW_SERVICE) as WindowManager
            wm.removeViewImmediate(v)
        } catch (_: Throwable) {
        }
    }

    private fun disableSelfQuietly() {
        releaseConnection()
        try {
            stopForeground(STOP_FOREGROUND_REMOVE)
        } catch (_: Throwable) {
        }
        try {
            disableSelf()
        } catch (_: Throwable) {
        }
    }

    /** 参照李跳跳做法：直接将 AccessibilityService 自身提升为 Foreground Service，脱离 Cached 冻结队列。 */
    private fun promoteSelfToForegroundQuietly() {
        try {
            val notif = AccessibilityAutoHealer.buildResidentNotification(applicationContext, VoiceRecordingService.statusText)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                startForeground(
                    AccessibilityAutoHealer.NOTIFICATION_ID,
                    notif,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
                )
            } else {
                startForeground(AccessibilityAutoHealer.NOTIFICATION_ID, notif)
            }
        } catch (t: Throwable) {
            // Android 15 若在纯后台重连瞬间限制 FGS 升级，静默忽略绝不崩溃，交由主进程 VoiceRecordingService 维持
            Log.d(TAG, "无障碍自身前台化跳过: ${t.message}")
        }
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // 阻止最近任务移除时系统连带注销无障碍服务
        if (SettingsRepository.getInstance(this).current.masterEnabled) {
            promoteSelfToForegroundQuietly()
        }
        super.onTaskRemoved(rootIntent)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        VoiceTypeEngine.onScreenConfigChanged()
    }

    // Android 的节点查询是同步 Binder 调用，失效节点可能阻塞约 5 秒。
    // 读取、匹配和写入节点串行执行。主线程只排队、更新缓存的几何信息和操作悬浮窗。
    private val nodeDispatcher = Dispatchers.IO.limitedParallelism(1)
    private fun newProbeScope() = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var probes = newProbeScope()
    private var lastInput = InputEvaluation()
    private var processing = false
    private var refreshPending = false
    private var pendingClick: AccessibilityEvent? = null

    @Suppress("DEPRECATION")
    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null || instance !== this) return
        try {
            if (event.packageName?.toString() == "com.android.systemui") return
            if (event.eventType == AccessibilityEvent.TYPE_VIEW_CLICKED) {
                // 仅点击事件需要 source 来适配非标准输入框。框架会在回调返回后复用原事件。
                pendingClick?.recycle()
                pendingClick = AccessibilityEvent.obtain(event)
            }
            requestProbe()
        } catch (t: Throwable) {
            AppDiagnostics.logError("onAccessibilityEvent", t)
        }
    }

    @Suppress("DEPRECATION")
    private fun requestProbe() {
        refreshPending = true
        if (processing || instance !== this) return
        processing = true
        val connection = probes
        connection.launch {
            try {
                while (refreshPending && instance === this@VoiceTypeAccessibilityService) {
                    refreshPending = false
                    val click = pendingClick
                    pendingClick = null
                    try {
                        val result = withContext(nodeDispatcher) {
                            try {
                                probeFocus(click)
                            } finally {
                                click?.recycle()
                            }
                        }
                        if (instance !== this@VoiceTypeAccessibilityService ||
                            !SettingsRepository.getInstance(applicationContext).current.masterEnabled) break
                        lastInput = result
                        when {
                            result.onLauncherDesktop -> VoiceTypeEngine.onExitInputImmediate("当前处于桌面")
                            result.imeJustClosed -> VoiceTypeEngine.onExitInputImmediate("软键盘已收起")
                            else -> VoiceTypeEngine.onInputStateReported(
                                isInputActive = result.isActive,
                                packageName = result.activePackage,
                                anchorBounds = result.editableBounds,
                                imeBounds = result.imeBounds,
                                isPassword = result.isPasswordFocused,
                                explicitTap = result.explicitTapOnEditable,
                            )
                        }
                    } catch (cancelled: CancellationException) {
                        throw cancelled
                    } catch (t: Throwable) {
                        AppDiagnostics.logError("focusProbe", t)
                    }
                }
            } finally {
                if (probes === connection) processing = false
            }
        }
    }

    private fun probeFocus(click: AccessibilityEvent?): InputEvaluation {
        // 小窗和分屏中 Launcher 可能始终在底层，仍按真实窗口焦点和层级判断桌面。
        val result = evaluateActiveInput(
            eventSource = try { click?.source } catch (_: Exception) { null },
            eventType = click?.eventType ?: AccessibilityEvent.TYPE_WINDOWS_CHANGED,
            isPolling = click == null,
        )
        if (result.onLauncherDesktop || result.isPasswordFocused) resetFocusTracking()
        else if (result.editableNode != null) {
            saveEditNodeCopy(result.editableNode)
            result.editableBounds?.takeUnless { it.isEmpty }?.let { lastValidEditableBounds = Rect(it) }
        }
        return result.copy(editableNode = null, identity = result.editableNode?.identity())
    }

    override fun onInterrupt() {
        AppDiagnostics.log("无障碍探针收到系统中断回调")
    }

    @Suppress("DEPRECATION")
    private fun releaseConnection() {
        if (probes.coroutineContext[Job]?.isActive != true) return
        try {
            detachLiTiaotiaoKeepAlivePixel()
            probes.cancel()
            processing = false
            refreshPending = false
            lastInput = InputEvaluation()
            pendingClick?.recycle()
            pendingClick = null
            CoroutineScope(nodeDispatcher).launch {
                lastFocusedPackage = ""
                lastValidEditableBounds = null
                resetFocusTracking()
            }
            val current = instance === this
            if (current) {
                instance = null
                _isConnected.value = false
            }
            VoiceTypeEngine.onAccessibilityHostDestroyed(this)
            if (current) VoiceTypeEngine.onExitInputImmediate("无障碍探针已关闭")
        } catch (t: Throwable) {
            AppDiagnostics.logError("releaseConnection", t)
        }
    }

    override fun onUnbind(intent: Intent?): Boolean {
        releaseConnection()
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        releaseConnection()
        super.onDestroy()
    }

    private fun resetFocusTracking() {
        wasImeOpen = false
        keyboardDismissedAfterFocus = false
        justClickedEditableUntilMs = 0L
        justClickedEditableBounds = null
        clearSavedEditNode()
    }

    // ---- 严格输入态判定（未点击输入框不弹、收起键盘必收、回桌面必收、兼容 QQ/微信） ----

    private data class InputEvaluation(
        val isActive: Boolean = false,
        val editableNode: AccessibilityNodeInfo? = null,
        val identity: InputIdentity? = null,
        val editableBounds: Rect? = null,
        val imeBounds: Rect? = null,
        val activePackage: String = "",
        val isPasswordFocused: Boolean = false,
        val explicitTapOnEditable: Boolean = false,
        val onLauncherDesktop: Boolean = false,
        val imeJustClosed: Boolean = false,
    )

    private fun evaluateActiveInput(
        eventSource: AccessibilityNodeInfo?,
        eventType: Int,
        isPolling: Boolean,
    ): InputEvaluation {
        if (VoiceTypeEngine.editingApiKey) return InputEvaluation(isPasswordFocused = true, activePackage = packageName)
        val density = resources.displayMetrics.density
        val minImeHeightPx = (110f * density).toInt()

        var imeBounds: Rect? = null
        data class AppWinEntry(
            val root: AccessibilityNodeInfo,
            val pkg: String,
            val focused: Boolean,
            val active: Boolean,
            val layer: Int,
            val isLauncher: Boolean,
        )
        val appEntries = mutableListOf<AppWinEntry>()

        val allWindows = try {
            windows ?: emptyList()
        } catch (_: Throwable) {
            emptyList()
        }

        for (win in allWindows) {
            val wType = try {
                win.type
            } catch (_: Throwable) {
                continue
            }
            when (wType) {
                AccessibilityWindowInfo.TYPE_INPUT_METHOD -> {
                    val r = Rect()
                    try {
                        win.getBoundsInScreen(r)
                    } catch (_: Throwable) {
                    }
                    if (!r.isEmpty && r.height() >= minImeHeightPx) {
                        imeBounds = r
                    }
                }
                AccessibilityWindowInfo.TYPE_APPLICATION -> {
                    val root = try {
                        win.root
                    } catch (_: Throwable) {
                        null
                    } ?: continue
                    val pkg = root.packageName?.toString().orEmpty()
                    val focused = try {
                        win.isFocused
                    } catch (_: Throwable) {
                        false
                    }
                    val active = try {
                        win.isActive
                    } catch (_: Throwable) {
                        false
                    }
                    val layer = try {
                        win.layer
                    } catch (_: Throwable) {
                        0
                    }
                    appEntries.add(
                        AppWinEntry(
                            root = root,
                            pkg = pkg,
                            focused = focused,
                            active = active,
                            layer = layer,
                            isLauncher = pkg.isNotBlank() && launcherPackages.contains(pkg),
                        )
                    )
                }
            }
        }

        // 平板分屏 / 自由小窗兼容：按 聚焦 > 活跃 > 非桌面 > 图层高度 排序，确保始终先命中当前交互的小窗/分屏
        appEntries.sortWith(
            compareByDescending<AppWinEntry> { it.focused }
                .thenByDescending { it.active }
                .thenByDescending { !it.isLauncher }
                .thenByDescending { it.layer }
        )

        val appRoots = appEntries.take(1).map { it.root }.toMutableList()
        var topAppPackage = appEntries.firstOrNull()?.pkg.orEmpty()

        if (appRoots.isEmpty()) {
            val fallbackRoot = try {
                rootInActiveWindow
            } catch (_: Throwable) {
                null
            }
            if (fallbackRoot != null) {
                appRoots.add(fallbackRoot)
                topAppPackage = fallbackRoot.packageName?.toString().orEmpty()
            }
        }

        // 1. 仅当最前聚焦的活跃窗口就是桌面 Launcher（且没有正在交互的非桌面小窗）时，才判定为系统桌面
        val topEntry = appEntries.firstOrNull()
        val isTrulyOnDesktop = if (topEntry != null) {
            topEntry.isLauncher && (topEntry.focused || topEntry.active || appEntries.all { it.isLauncher })
        } else {
            topAppPackage.isNotBlank() && launcherPackages.contains(topAppPackage)
        }
        if (isTrulyOnDesktop && imeBounds == null) {
            return InputEvaluation(
                isActive = false,
                activePackage = topAppPackage,
                onLauncherDesktop = true,
            )
        }

        // 若切换到了另一个 App，重置上一次的键盘收起标记
        if (topAppPackage.isNotBlank() && topAppPackage != lastFocusedPackage) {
            lastFocusedPackage = topAppPackage
            clearSavedEditNode()
            lastValidEditableBounds = null
            justClickedEditableBounds = null
            justClickedEditableUntilMs = 0L
            if (imeBounds == null) {
                keyboardDismissedAfterFocus = false
                justClickedEditableUntilMs = 0L
            }
        }

        // 2. 检查本次是否是用户刚刚手指点中了一个可编辑输入框（专治 QQ / 微信自定义容器）
        var tappedEditable: AccessibilityNodeInfo? = null
        val sourceRect = Rect()
        if (!isPolling && eventType == AccessibilityEvent.TYPE_VIEW_CLICKED && eventSource != null &&
            eventSource.windowId == appRoots.firstOrNull()?.windowId) {
            try {
                eventSource.getBoundsInScreen(sourceRect)
            } catch (_: Throwable) {
            }
            tappedEditable = findEditableNearSource(eventSource)
            if (tappedEditable == null && !sourceRect.isEmpty) {
                for (root in appRoots) {
                    val match = collectVisibleEditableNodes(root).firstOrNull { node ->
                        val nr = Rect()
                        try {
                            node.getBoundsInScreen(nr)
                        } catch (_: Throwable) {
                        }
                        !nr.isEmpty && Rect.intersects(sourceRect, nr)
                    }
                    if (match != null) {
                        tappedEditable = match
                        break
                    }
                }
            }
        }

        if (tappedEditable != null) {
            val isPwd = tappedEditable.protectedField
            if (isPwd) {
                return InputEvaluation(isPasswordFocused = true, activePackage = topAppPackage)
            }
            val r = Rect()
            try {
                tappedEditable.getBoundsInScreen(r)
            } catch (_: Throwable) {
            }
            keyboardDismissedAfterFocus = false
            justClickedEditableUntilMs = SystemClock.elapsedRealtime() + 2600L
            justClickedEditableBounds = if (!r.isEmpty) Rect(r) else null
            if (imeBounds != null) wasImeOpen = true
            return InputEvaluation(
                isActive = true,
                editableNode = tappedEditable,
                editableBounds = r.takeIf { !it.isEmpty },
                imeBounds = imeBounds,
                activePackage = tappedEditable.packageName?.toString()?.ifBlank { topAppPackage } ?: topAppPackage,
                explicitTapOnEditable = true,
            )
        }

        // 3. 追踪软键盘开合跃迁：一旦软键盘从“打开”变为“关闭”，判定用户退出了输入态
        if (imeBounds != null) {
            wasImeOpen = true
            keyboardDismissedAfterFocus = false
        } else if (wasImeOpen) {
            wasImeOpen = false
            keyboardDismissedAfterFocus = true
            justClickedEditableUntilMs = 0L
            return InputEvaluation(
                isActive = false,
                activePackage = topAppPackage,
                imeJustClosed = true,
            )
        }

        // 4. 查找真正持有输入焦点（FOCUS_INPUT / isFocused == true）的可编辑节点
        var focusedEditable: AccessibilityNodeInfo? = null
        var passwordFocused = false
        for (root in appRoots) {
            val focused = try {
                root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            } catch (_: Throwable) {
                null
            }
            val candidate = findEditableInAncestors(focused)
            if (candidate != null) {
                val isPwd = candidate.protectedField
                if (isPwd) {
                    passwordFocused = true
                    break
                }
                focusedEditable = candidate
                break
            }
        }

        if (passwordFocused) {
            return InputEvaluation(isPasswordFocused = true, activePackage = topAppPackage)
        }

        // 5. 若软键盘当前明确打开（imeBounds != null），即使 QQ 未上报 FOCUS_INPUT，也可从可见输入框定位
        if (imeBounds != null) {
            val target = focusedEditable ?: appRoots.firstNotNullOfOrNull { root ->
                inferVisibleInput(root)
            }
            if (target?.protectedField == true) {
                return InputEvaluation(isPasswordFocused = true, activePackage = topAppPackage)
            }
            if (target != null) {
                val r = Rect()
                try {
                    target.getBoundsInScreen(r)
                } catch (_: Throwable) {
                }
                return InputEvaluation(
                    isActive = true,
                    editableNode = target,
                    editableBounds = r.takeIf { !it.isEmpty },
                    imeBounds = imeBounds,
                    activePackage = target.packageName?.toString()?.ifBlank { topAppPackage } ?: topAppPackage,
                )
            }
            // 软键盘开着但界面是自绘/WebView 输入区，仍允许在键盘上方显示待命球
            return InputEvaluation(
                isActive = true,
                editableBounds = lastValidEditableBounds,
                imeBounds = imeBounds,
                activePackage = topAppPackage,
            )
        }

        // 6. 软键盘未打开（或系统未上报 IME 窗口）时：
        //    - 若刚刚收起过键盘（keyboardDismissedAfterFocus == true），绝不再因残留 isFocused 弹窗！
        //    - 仅当存在真正聚焦的输入框，或处于用户刚点击输入框的 2.6 秒缓冲期内，才视为活跃！
        if (keyboardDismissedAfterFocus) {
            return InputEvaluation(isActive = false, activePackage = topAppPackage)
        }

        if (focusedEditable != null) {
            val reallyFocused = try {
                focusedEditable.isFocused && focusedEditable.isVisibleToUser
            } catch (_: Throwable) {
                false
            }
            if (reallyFocused) {
                val r = Rect()
                try {
                    focusedEditable.getBoundsInScreen(r)
                } catch (_: Throwable) {
                }
                return InputEvaluation(
                    isActive = true,
                    editableNode = focusedEditable,
                    editableBounds = r.takeIf { !it.isEmpty },
                    imeBounds = null,
                    activePackage = focusedEditable.packageName?.toString()?.ifBlank { topAppPackage } ?: topAppPackage,
                )
            }
        }

        if (SystemClock.elapsedRealtime() < justClickedEditableUntilMs) {
            return InputEvaluation(
                isActive = true,
                editableBounds = justClickedEditableBounds ?: lastValidEditableBounds,
                activePackage = topAppPackage,
            )
        }

        return InputEvaluation(isActive = false, activePackage = topAppPackage)
    }

    // ---- 节点检索与直接写入辅助 ----

    private fun isNodeEditableCandidate(node: AccessibilityNodeInfo?): Boolean {
        if (node == null) return false
        return try {
            if (node.protectedField) return false
            if (node.isEditable) return true
            val cls = node.className?.toString().orEmpty()
            if (cls.contains("EditText", ignoreCase = true)) return true
            node.actionList.any { it.id == AccessibilityNodeInfo.ACTION_SET_TEXT }
        } catch (_: Throwable) {
            false
        }
    }

    private fun findEditableInAncestors(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
        var cur = node
        var depth = 0
        while (cur != null && depth <= 4) {
            val isPwd = cur.protectedField
            if (isPwd) return cur
            if (isNodeEditableCandidate(cur)) return cur
            cur = try {
                cur.parent
            } catch (_: Throwable) {
                null
            }
            depth++
        }
        return null
    }

    private fun findEditableNearSource(node: AccessibilityNodeInfo?): AccessibilityNodeInfo? {
        if (node == null) return null
        findEditableInAncestors(node)?.let { return it }

        fun findInChildren(cur: AccessibilityNodeInfo?, depth: Int): AccessibilityNodeInfo? {
            if (cur == null || depth > 2) return null
            val cnt = try {
                cur.childCount
            } catch (_: Throwable) {
                0
            }
            for (i in 0 until cnt) {
                val child = try {
                    cur.getChild(i)
                } catch (_: Throwable) {
                    null
                } ?: continue
                val isPwd = child.protectedField
                if (isPwd) return child
                if (isNodeEditableCandidate(child)) return child
                findInChildren(child, depth + 1)?.let { return it }
            }
            return null
        }

        return findInChildren(node, 0)
    }

    private fun collectVisibleEditableNodes(
        root: AccessibilityNodeInfo?,
        maxNodes: Int = 240,
        onProtected: (AccessibilityNodeInfo) -> Unit = {},
    ): List<AccessibilityNodeInfo> {
        if (root == null) return emptyList()
        val result = mutableListOf<AccessibilityNodeInfo>()
        var visited = 0

        fun walk(node: AccessibilityNodeInfo?, depth: Int) {
            if (node == null || depth > 20 || visited >= maxNodes) return
            visited++
            val visible = try {
                node.isVisibleToUser
            } catch (_: Throwable) {
                false
            }
            if (!visible) return
            val isPwd = node.protectedField
            if (isPwd) {
                onProtected(node)
                return
            }

            if (isNodeEditableCandidate(node)) {
                val r = Rect()
                try {
                    node.getBoundsInScreen(r)
                } catch (_: Throwable) {
                }
                if (!r.isEmpty && r.width() > 20 && r.height() > 16) {
                    result.add(node)
                }
            }

            val count = try {
                node.childCount
            } catch (_: Throwable) {
                0
            }
            for (i in 0 until count) {
                if (visited >= maxNodes) break
                val child = try {
                    node.getChild(i)
                } catch (_: Throwable) {
                    null
                }
                walk(child, depth + 1)
            }
        }

        walk(root, 0)
        return result
    }

    // 密码节点只用于否决不明确的推断。不能把它当成自绘输入框，也不访问它的内容。
    private fun inferVisibleInput(root: AccessibilityNodeInfo): AccessibilityNodeInfo? {
        var sensitive: AccessibilityNodeInfo? = null
        val candidates = collectVisibleEditableNodes(root) { node ->
            if (sensitive == null || node.isFocused) sensitive = node
        }
        return inferInput(pickBestEditableFromList(candidates, lastValidEditableBounds), sensitive) { it.isFocused }
    }

    private fun pickBestEditableFromList(
        candidates: List<AccessibilityNodeInfo>,
        preferredBounds: Rect?,
    ): AccessibilityNodeInfo? {
        if (candidates.isEmpty()) return null
        candidates.firstOrNull {
            try {
                it.isFocused
            } catch (_: Throwable) {
                false
            }
        }?.let { return it }

        if (preferredBounds != null && !preferredBounds.isEmpty) {
            val best = candidates.minByOrNull { node ->
                val r = Rect()
                try {
                    node.getBoundsInScreen(r)
                } catch (_: Throwable) {
                }
                abs(r.centerX() - preferredBounds.centerX()) + abs(r.centerY() - preferredBounds.centerY())
            }
            if (best != null) return best
        }
        return candidates.maxByOrNull { node ->
            val r = Rect()
            try {
                node.getBoundsInScreen(r)
            } catch (_: Throwable) {
            }
            r.bottom
        }
    }

    private fun findBestTargetEditableNode(): Pair<AccessibilityNodeInfo?, AccessibilityNodeInfo?> {
        val allWindows = try {
            windows ?: emptyList()
        } catch (_: Throwable) {
            emptyList()
        }
        val sortedApps = allWindows
            .filter {
                try {
                    it.type == AccessibilityWindowInfo.TYPE_APPLICATION
                } catch (_: Throwable) {
                    false
                }
            }
            .sortedWith(
                compareByDescending<AccessibilityWindowInfo> {
                    try {
                        it.isFocused
                    } catch (_: Throwable) {
                        false
                    }
                }.thenByDescending {
                    try {
                        it.isActive
                    } catch (_: Throwable) {
                        false
                    }
                }.thenByDescending {
                    try {
                        it.layer
                    } catch (_: Throwable) {
                        0
                    }
                }
            )
            .take(1)
            .mapNotNull {
                try {
                    it.root
                } catch (_: Throwable) {
                    null
                }
            }
        val activeRootFallback = try {
            rootInActiveWindow
        } catch (_: Throwable) {
            null
        }
        val primaryRoot = sortedApps.firstOrNull() ?: activeRootFallback
        // 只在最前应用中做四级回退，分屏时另一侧可能仍保留一个“聚焦”的编辑框。
        val appRoots = listOfNotNull(primaryRoot)
        val activePkg = primaryRoot?.packageName?.toString().orEmpty()
        if (launcherPackages.contains(activePkg)) return null to primaryRoot

        // Tier 1: 当前 FOCUS_INPUT
        for (root in appRoots) {
            val focused = try {
                root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            } catch (_: Throwable) {
                null
            }
            val editable = findEditableInAncestors(focused)
            if (editable?.protectedField == true) return editable to primaryRoot
            if (editable != null && isNodeEditableCandidate(editable)) {
                return editable to root
            }
        }

        // Tier 2: 缓存节点刷新。没有明确焦点时，先排除当前窗口里的密码框，再使用缓存。
        var cachedCandidate: AccessibilityNodeInfo? = null
        val cached = savedEditNode
        if (cached != null) {
            val refreshed = try {
                cached.refresh()
            } catch (_: Throwable) {
                false
            }
            if (refreshed && cached.windowId == primaryRoot?.windowId &&
                cached.packageName?.toString() == activePkg && isNodeEditableCandidate(cached) && cached.isVisibleToUser) {
                if (cached.isFocused) {
                    @Suppress("DEPRECATION")
                    return AccessibilityNodeInfo.obtain(cached) to primaryRoot
                }
                cachedCandidate = cached
            }
        }

        // Tier 3: 可见可编辑框全树扫描（专治 QQ / 微信 / Compose）
        for (root in appRoots) {
            val pkg = root.packageName?.toString().orEmpty()
            if (launcherPackages.contains(pkg)) continue
            val picked = inferVisibleInput(root)
            if (picked != null && (picked.protectedField || picked.isFocused)) return picked to root
            if (cachedCandidate != null) {
                @Suppress("DEPRECATION")
                return AccessibilityNodeInfo.obtain(cachedCandidate) to root
            }
            if (picked != null) return picked to root
        }

        // Tier 4: activeRoot 兜底
        if (activeRootFallback != null && activeRootFallback.windowId == primaryRoot?.windowId) {
            val pkg = activeRootFallback.packageName?.toString().orEmpty()
            if (!launcherPackages.contains(pkg)) {
                val focused = try {
                    activeRootFallback.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
                } catch (_: Throwable) {
                    null
                }
                val editable = findEditableInAncestors(focused) ?: inferVisibleInput(activeRootFallback)
                if (editable?.protectedField == true) return editable to activeRootFallback
                if (editable != null && isNodeEditableCandidate(editable)) {
                    return editable to activeRootFallback
                }
            }
        }

        return null to primaryRoot
    }

    private fun saveEditNodeCopy(node: AccessibilityNodeInfo) {
        try {
            val copy = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                AccessibilityNodeInfo(node)
            } else {
                @Suppress("DEPRECATION")
                AccessibilityNodeInfo.obtain(node)
            }
            clearSavedEditNode()
            savedEditNode = copy
        } catch (_: Throwable) {
        }
    }

    private fun clearSavedEditNode() {
        try {
            @Suppress("DEPRECATION")
            savedEditNode?.recycle()
        } catch (_: Throwable) {
        }
        savedEditNode = null
    }

    /**
     * 纯光标处无损插入（彻底禁用会覆盖整篇文档的 ACTION_SET_TEXT！）：
     * - 核对目标应用包名：若用户在转写期间切换了别的 App，拒绝跨应用乱粘，交由引擎安全留在剪贴板；
     * - 只使用 ACTION_PASTE 在当前光标处纯追加/插入文字，绝不读取、绝不替换原文档中的任何既有段落、空行或 Markdown 格式；
     * - 防护意外全文全选（selectAllOnFocus），粘贴完成后 0.8s 安全还原纯文本剪贴板。
     */
    private suspend fun insertTextDirectlyInternal(textToInsert: String, expected: ScreenContextSnapshot): InsertResult {
        val expectedPackage = expected.packageName
        val (target, root) = findBestTargetEditableNode()
        if (VoiceTypeEngine.editingApiKey || target?.protectedField == true) return InsertResult.TARGET_CHANGED
        if (target == null || !isNodeEditableCandidate(target)) return InsertResult.NEEDS_COPY
        if (!sameInputApp(expectedPackage, target.packageName?.toString().orEmpty()) ||
            !sameInputApp(expectedPackage, root?.packageName?.toString().orEmpty())) {
            return InsertResult.WRONG_APP
        }
        if (expected.inputIdentity != null && target.identity() != expected.inputIdentity) {
            return InsertResult.TARGET_CHANGED
        }

        // 重新聚焦、收拢选区、等剪贴板生效都会挂起。恢复时不能再信任旧的目标和选区。
        fun stillTarget(): Boolean {
            if (VoiceTypeEngine.editingApiKey || instance !== this ||
                !SettingsRepository.getInstance(this).current.masterEnabled) return false
            if (!target.refresh() || !target.isVisibleToUser || !isNodeEditableCandidate(target)) return false
            val active = windows.firstOrNull {
                it.type == AccessibilityWindowInfo.TYPE_APPLICATION && it.isFocused
            }?.root ?: rootInActiveWindow ?: return false
            if (active.windowId != target.windowId ||
                !sameInputApp(expectedPackage, active.packageName?.toString().orEmpty())) return false
            val focus = findEditableInAncestors(active.findFocus(AccessibilityNodeInfo.FOCUS_INPUT))
            return focus == null || focus == target
        }

        currentCoroutineContext().ensureActive()
        if (!target.isFocused) {
            target.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
            delay(75L)
        }
        if (!stillTarget()) return InsertResult.TARGET_CHANGED

        val cursor = selectionEndToCollapse(target.textSelectionStart, target.textSelectionEnd)
        if (cursor != null) {
            val args = Bundle().apply {
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, cursor)
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, cursor)
            }
            if (!target.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, args)) return InsertResult.NEEDS_COPY
            delay(30L)
            if (!stillTarget()) return InsertResult.TARGET_CHANGED
            if (target.textSelectionStart != cursor || target.textSelectionEnd != cursor) {
                return InsertResult.NEEDS_COPY
            }
        }

        val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        fun readClip(): ClipData? = try { cm.primaryClip } catch (_: Exception) { null }
        val previous = readClip()
        // 连续两次粘贴时沿用第一次的原始剪贴板，避免把上一段临时转写当成用户原文。
        val original = if (pendingClipLabel != null && previous?.description?.label == pendingClipLabel) {
            pendingOriginalClip
        } else {
            previous?.takeIf { clip ->
                clip.itemCount > 0 && (0 until clip.itemCount).all {
                    clip.getItemAt(it).uri == null && clip.getItemAt(it).intent == null
                }
            }
        }
        val label = "VoiceType-" + SystemClock.elapsedRealtimeNanos()
        currentCoroutineContext().ensureActive()
        if (VoiceTypeEngine.editingApiKey) return InsertResult.TARGET_CHANGED
        cm.setPrimaryClip(ClipData.newPlainText(label, textToInsert))
        pendingClipboardRestore?.cancel()
        pendingClipboardRestore = null
        pendingClipLabel = null
        pendingOriginalClip = null

        fun restoreIfUnchanged() {
            try {
                if (readClip()?.description?.label == label) {
                    if (original != null) cm.setPrimaryClip(original)
                    else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) cm.clearPrimaryClip()
                }
            } catch (_: Exception) { }
        }
        try {
            delay(75L)
            val current = readClip()
            if (current != null && current.description.label != label) return InsertResult.CLIP_CHANGED
            if (!stillTarget() || selectionEndToCollapse(target.textSelectionStart, target.textSelectionEnd) != null) {
                restoreIfUnchanged()
                return InsertResult.TARGET_CHANGED
            }
            currentCoroutineContext().ensureActive()
            if (!target.performAction(AccessibilityNodeInfo.ACTION_PASTE)) return InsertResult.COPIED
            if (original != null) {
                pendingClipLabel = label
                pendingOriginalClip = original
                pendingClipboardRestore = CoroutineScope(nodeDispatcher).launch {
                    delay(800L)
                    restoreIfUnchanged()
                    pendingClipLabel = null
                    pendingOriginalClip = null
                    pendingClipboardRestore = null
                }
            }
            return InsertResult.INSERTED
        } catch (e: CancellationException) {
            restoreIfUnchanged()
            throw e
        } catch (e: Exception) {
            AppDiagnostics.logError("ACTION_PASTE", e)
            return InsertResult.COPIED
        }
    }

    companion object {
        private const val TAG = "VoiceTypeA11y"

        @Volatile
        private var reference = WeakReference<VoiceTypeAccessibilityService>(null)
        private var instance: VoiceTypeAccessibilityService?
            get() = reference.get()
            set(value) { reference = WeakReference(value) }

        private val _isConnected = MutableStateFlow(false)
        val isConnected: StateFlow<Boolean> = _isConnected.asStateFlow()

        fun currentContextOrNull(): Context? = instance

        fun requestDisableSelf() {
            instance?.disableSelfQuietly()
        }

        /** 巡检不在主线程等待远端窗口。事件和 650ms 巡检共用一个串行队列。 */
        fun refreshInput() {
            instance?.requestProbe()
        }

        fun isInputStillActive(): Boolean = instance?.lastInput?.isActive == true

        fun inspectCurrentFocusBounds(): Pair<Rect?, Rect?>? =
            instance?.lastInput?.let { it.editableBounds to it.imeBounds }

        fun currentInputTarget(): ScreenContextSnapshot {
            val input = instance?.lastInput
            return ScreenContextSnapshot(
                packageName = input?.takeIf { !it.isPasswordFocused && !it.onLauncherDesktop }?.activePackage.orEmpty(),
                blockedByPrivacy = true,
                inputIdentity = input?.identity,
            )
        }

        suspend fun captureContextForRecording(
            cfg: VoiceTypeConfig, fallback: ScreenContextSnapshot,
        ): ScreenContextSnapshot {
            val expectedPackage = fallback.packageName
            val svc = instance ?: return fallback
            return withContext(svc.nodeDispatcher) {
                try {
                    if (instance !== svc || !cfg.contextEnabled) return@withContext fallback
                    val (target, root) = svc.findBestTargetEditableNode()
                    val pkg = root?.packageName?.toString().orEmpty()
                    if (pkg == svc.packageName || !sameInputApp(expectedPackage, pkg) ||
                        target?.protectedField == true || instance !== svc) return@withContext fallback
                    if (fallback.inputIdentity != null && target?.identity() != fallback.inputIdentity) return@withContext fallback
                    if (target != null) svc.saveEditNodeCopy(target)
                    ScreenContextExtractor.capture(
                        root = root, focusedEdit = target, packageName = pkg,
                        blacklist = cfg.privacyBlacklist, memory = VoiceTypeEngine.sessionMemory,
                        maxChars = cfg.contextMaxChars,
                    ).copy(inputIdentity = fallback.inputIdentity ?: target?.identity())
                } catch (e: CancellationException) {
                    throw e
                } catch (t: Throwable) {
                    AppDiagnostics.logError("captureContext", t)
                    fallback
                }
            }
        }

        internal suspend fun injectTextIfPossible(text: String, expected: ScreenContextSnapshot?): InsertResult {
            if (VoiceTypeEngine.editingApiKey) return InsertResult.TARGET_CHANGED
            if (expected == null || expected.packageName.isBlank()) return InsertResult.NEEDS_COPY
            val svc = instance ?: return InsertResult.NEEDS_COPY
            return try {
                withContext(svc.nodeDispatcher) {
                    if (instance !== svc) InsertResult.NEEDS_COPY
                    else svc.insertTextDirectlyInternal(text, expected)
                }
            } catch (e: CancellationException) {
                throw e
            } catch (t: Throwable) {
                AppDiagnostics.logError("injectText", t)
                InsertResult.NEEDS_COPY
            }
        }
    }
}
