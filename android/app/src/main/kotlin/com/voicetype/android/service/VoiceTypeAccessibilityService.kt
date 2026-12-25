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
import android.os.Handler
import android.os.Looper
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
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlin.math.abs

/**
 * 纯粹、轻量的输入框焦点探针与文字直填通道（不持有悬浮窗、不持有录音线程、不拉起任何前台服务）：
 * - 只负责感知“用户当前是否真正点进了某个输入框”，并把状态汇报给软件自身的 VoiceTypeEngine；
 * - 严格过滤未聚焦输入框、桌面 Launcher 与键盘收起状态：没点进输入框绝不弹窗，收起键盘或回到桌面立即收起；
 * - 转写完成后受 VoiceTypeEngine 委托，将文字直接写入光标所在输入框。
 */
class VoiceTypeAccessibilityService : AccessibilityService() {

    private val mainHandler = Handler(Looper.getMainLooper())
    private var launcherPackages: Set<String> = emptySet()

    private var savedEditNode: AccessibilityNodeInfo? = null
    private var lastValidEditableBounds: Rect? = null
    private var keepAlivePixelView: View? = null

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
            if (!SettingsRepository.getInstance(applicationContext).current.masterEnabled) {
                disableSelfQuietly()
                return
            }
            launcherPackages = PermissionHelper.getLauncherPackages(applicationContext)
            instance = this
            _isConnected.value = true
            attachLiTiaotiaoKeepAlivePixel()
            promoteSelfToForegroundQuietly()
            AppDiagnostics.log("无障碍探针已连接（已挂载李跳跳同款防冻结透明锚点 + 前台提权）")
            Log.i(TAG, "VoiceTypeAccessibilityService 探针已连接")
        } catch (t: Throwable) {
            AppDiagnostics.logError("onServiceConnected", t)
        }
    }

    /**
     * 李跳跳（LttService）在 OriginOS 7 / Android 17 上连续存活数天的核心秘诀：
     * 挂载一个 1x1 全透明、不可聚焦、不可触摸（完全穿透不挡任何手势）的 TYPE_ACCESSIBILITY_OVERLAY 像素锚点，
     * 让 WindowProcessController.hasVisibleWindows() 恒为 true，将进程永久锁定在 vis (VISIBLE_APP_ADJ) 级别，
     * 从内核层面彻底免疫 OriginOS 墓碑冻结与后台查杀；真正的语音按钮仍由 VoiceTypeEngine 独立按需弹出/隐藏。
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
            if (v.isAttachedToWindow) {
                wm.removeViewImmediate(v)
            }
        } catch (_: Throwable) {
        }
    }

    private fun disableSelfQuietly() {
        detachLiTiaotiaoKeepAlivePixel()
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
            val notif = AccessibilityAutoHealer.buildResidentNotification(applicationContext)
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
        promoteSelfToForegroundQuietly()
        super.onTaskRemoved(rootIntent)
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        VoiceTypeEngine.onScreenConfigChanged()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event == null) return
        try {
            val eventPkg = event.packageName?.toString().orEmpty()
            if (eventPkg == "com.android.systemui") return

            val eventSource = try {
                event.source
            } catch (_: Throwable) {
                null
            }

            // 注意：在平板小窗模式（Freeform）下，桌面 Launcher 仍在底层，不能只凭单条事件包名就判为桌面，
            // 统一交由 evaluateActiveInput 结合多窗口焦点/层级来精准裁决。
            val evaluation = evaluateActiveInput(
                eventSource = eventSource,
                eventType = event.eventType,
                isPolling = false,
            )

            if (evaluation.onLauncherDesktop) {
                resetFocusTracking()
                VoiceTypeEngine.onExitInputImmediate("当前处于桌面 (${evaluation.activePackage})")
                return
            }

            if (evaluation.imeJustClosed) {
                VoiceTypeEngine.onExitInputImmediate("软键盘已收起")
                return
            }

            if (evaluation.editableNode != null) {
                saveEditNodeCopy(evaluation.editableNode)
                if (evaluation.editableBounds != null && !evaluation.editableBounds.isEmpty) {
                    lastValidEditableBounds = Rect(evaluation.editableBounds)
                }
            }

            VoiceTypeEngine.onInputStateReported(
                isInputActive = evaluation.isActive,
                packageName = evaluation.activePackage,
                anchorBounds = evaluation.editableBounds,
                imeBounds = evaluation.imeBounds,
                isPassword = evaluation.isPasswordFocused,
                explicitTap = evaluation.explicitTapOnEditable,
            )
        } catch (t: Throwable) {
            AppDiagnostics.logError("onAccessibilityEvent", t)
        }
    }

    override fun onInterrupt() {
        AppDiagnostics.log("无障碍探针收到系统中断回调")
    }

    override fun onDestroy() {
        try {
            if (instance === this) instance = null
            _isConnected.value = false
            detachLiTiaotiaoKeepAlivePixel()
            clearSavedEditNode()
            VoiceTypeEngine.onExitInputImmediate("无障碍探针已关闭")
        } catch (_: Throwable) {
        }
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

        val appRoots = appEntries.map { it.root }.toMutableList()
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
            if (imeBounds == null) {
                keyboardDismissedAfterFocus = false
                justClickedEditableUntilMs = 0L
            }
        }

        // 2. 检查本次是否是用户刚刚手指点中了一个可编辑输入框（专治 QQ / 微信自定义容器）
        var tappedEditable: AccessibilityNodeInfo? = null
        val sourceRect = Rect()
        if (!isPolling && eventType == AccessibilityEvent.TYPE_VIEW_CLICKED && eventSource != null) {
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
            val isPwd = try {
                tappedEditable.isPassword
            } catch (_: Throwable) {
                false
            }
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
                val isPwd = try {
                    candidate.isPassword
                } catch (_: Throwable) {
                    false
                }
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
                pickBestEditableFromList(collectVisibleEditableNodes(root), lastValidEditableBounds)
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
            if (node.isPassword) return false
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
            val isPwd = try {
                cur.isPassword
            } catch (_: Throwable) {
                false
            }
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
                val isPwd = try {
                    child.isPassword
                } catch (_: Throwable) {
                    false
                }
                if (isPwd) return child
                if (isNodeEditableCandidate(child)) return child
                findInChildren(child, depth + 1)?.let { return it }
            }
            return null
        }

        return findInChildren(node, 0)
    }

    private fun collectVisibleEditableNodes(root: AccessibilityNodeInfo?, maxNodes: Int = 240): List<AccessibilityNodeInfo> {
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
            val isPwd = try {
                node.isPassword
            } catch (_: Throwable) {
                false
            }
            if (isPwd) return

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
        val appRoots = allWindows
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
        val primaryRoot = appRoots.firstOrNull() ?: activeRootFallback

        // Tier 1: 当前 FOCUS_INPUT
        for (root in appRoots) {
            val focused = try {
                root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
            } catch (_: Throwable) {
                null
            }
            val editable = findEditableInAncestors(focused)
            if (editable != null && isNodeEditableCandidate(editable)) {
                return editable to root
            }
        }

        // Tier 2: 缓存节点刷新
        val cached = savedEditNode
        if (cached != null) {
            val refreshed = try {
                cached.refresh()
            } catch (_: Throwable) {
                false
            }
            if (refreshed && isNodeEditableCandidate(cached) && cached.isVisibleToUser) {
                return cached to primaryRoot
            }
        }

        // Tier 3: 可见可编辑框全树扫描（专治 QQ / 微信 / Compose）
        for (root in appRoots) {
            val pkg = root.packageName?.toString().orEmpty()
            if (launcherPackages.contains(pkg)) continue
            val candidates = collectVisibleEditableNodes(root)
            val picked = pickBestEditableFromList(candidates, lastValidEditableBounds)
            if (picked != null) {
                return picked to root
            }
        }

        // Tier 4: activeRoot 兜底
        if (activeRootFallback != null) {
            val pkg = activeRootFallback.packageName?.toString().orEmpty()
            if (!launcherPackages.contains(pkg)) {
                val focused = try {
                    activeRootFallback.findFocus(AccessibilityNodeInfo.FOCUS_INPUT)
                } catch (_: Throwable) {
                    null
                }
                val editable = findEditableInAncestors(focused)
                    ?: pickBestEditableFromList(collectVisibleEditableNodes(activeRootFallback), lastValidEditableBounds)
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

    private suspend fun insertTextDirectlyInternal(textToInsert: String): String? {
        val (target, _) = findBestTargetEditableNode()
        if (target == null || !isNodeEditableCandidate(target)) return null

        val isFocused = try {
            target.isFocused
        } catch (_: Throwable) {
            false
        }
        if (!isFocused) {
            val focused = try {
                target.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
            } catch (_: Throwable) {
                false
            }
            if (!focused) {
                try {
                    target.performAction(AccessibilityNodeInfo.ACTION_CLICK)
                } catch (_: Throwable) {
                }
            }
            delay(75L)
            try {
                target.refresh()
            } catch (_: Throwable) {
            }
        }

        try {
            val existing = ScreenContextExtractor.readNodeDraftText(target)
            val selStart = target.textSelectionStart
            val selEnd = target.textSelectionEnd
            val newText: String
            val newCursor: Int

            if (selStart in 0..existing.length && selEnd in selStart..existing.length) {
                newText = existing.substring(0, selStart) + textToInsert + existing.substring(selEnd)
                newCursor = selStart + textToInsert.length
            } else {
                newText = existing + textToInsert
                newCursor = newText.length
            }

            val setArgs = Bundle().apply {
                putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, newText)
            }
            if (target.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, setArgs)) {
                val selArgs = Bundle().apply {
                    putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, newCursor)
                    putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, newCursor)
                }
                try {
                    target.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, selArgs)
                } catch (_: Throwable) {
                }
                return "直接写入"
            }
        } catch (t: Throwable) {
            AppDiagnostics.logError("ACTION_SET_TEXT", t)
        }

        return try {
            val cm = getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            val prevClip = cm.primaryClip
            cm.setPrimaryClip(ClipData.newPlainText("VoiceType", textToInsert))
            delay(60L)
            val pasted = target.performAction(AccessibilityNodeInfo.ACTION_PASTE)
            if (pasted) {
                if (prevClip != null) {
                    mainHandler.postDelayed({
                        try {
                            cm.setPrimaryClip(prevClip)
                        } catch (_: Throwable) {
                        }
                    }, 600L)
                }
                "自动粘贴"
            } else {
                null
            }
        } catch (t: Throwable) {
            AppDiagnostics.logError("ACTION_PASTE", t)
            null
        }
    }

    companion object {
        private const val TAG = "VoiceTypeA11y"

        @Volatile
        private var instance: VoiceTypeAccessibilityService? = null

        private val _isConnected = MutableStateFlow(false)
        val isConnected: StateFlow<Boolean> = _isConnected.asStateFlow()

        fun currentContextOrNull(): Context? = instance

        fun requestDisableSelf() {
            instance?.disableSelfQuietly()
        }

        /** 供 VoiceTypeEngine 待命巡检：当前是否仍真正处于活跃输入框内。 */
        fun pollIsInputStillActive(): Boolean {
            val svc = instance ?: return false
            return try {
                val eval = svc.evaluateActiveInput(
                    eventSource = null,
                    eventType = AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED,
                    isPolling = true,
                )
                !eval.onLauncherDesktop && !eval.imeJustClosed && !eval.isPasswordFocused && eval.isActive
            } catch (_: Throwable) {
                false
            }
        }

        fun inspectCurrentFocusBounds(): Pair<Rect?, Rect?>? {
            val svc = instance ?: return null
            return try {
                val eval = svc.evaluateActiveInput(
                    eventSource = null,
                    eventType = AccessibilityEvent.TYPE_VIEW_FOCUSED,
                    isPolling = true,
                )
                if (eval.editableNode != null) {
                    svc.saveEditNodeCopy(eval.editableNode)
                }
                eval.editableBounds to eval.imeBounds
            } catch (_: Throwable) {
                null
            }
        }

        fun captureContextForRecording(
            cfg: VoiceTypeConfig,
            fallbackPkg: String,
        ): Pair<ScreenContextSnapshot, String> {
            val svc = instance ?: return ScreenContextSnapshot(packageName = fallbackPkg) to ""
            return try {
                val (targetEdit, appRoot) = svc.findBestTargetEditableNode()
                if (targetEdit != null) {
                    svc.saveEditNodeCopy(targetEdit)
                }
                val pkg = appRoot?.packageName?.toString()?.takeIf { it.isNotBlank() } ?: fallbackPkg
                val snapshot = if (cfg.contextEnabled) {
                    ScreenContextExtractor.capture(
                        root = appRoot,
                        focusedEdit = targetEdit,
                        packageName = pkg,
                        blacklist = cfg.privacyBlacklist,
                        memory = VoiceTypeEngine.sessionMemory,
                        maxChars = cfg.contextMaxChars,
                    )
                } else {
                    ScreenContextSnapshot(packageName = pkg)
                }
                snapshot to snapshot.formatForPrompt(cfg.contextMaxChars)
            } catch (t: Throwable) {
                AppDiagnostics.logError("captureContext", t)
                ScreenContextSnapshot(packageName = fallbackPkg) to ""
            }
        }

        suspend fun injectTextIfPossible(text: String): String? {
            val svc = instance ?: return null
            return try {
                svc.insertTextDirectlyInternal(text)
            } catch (t: Throwable) {
                AppDiagnostics.logError("injectText", t)
                null
            }
        }
    }
}
