package com.voicetype.android.service

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.text.TextUtils
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView
import androidx.core.view.isVisible
import androidx.core.view.updateLayoutParams
import com.voicetype.android.util.AppDiagnostics
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin

/** 先保留原屏幕上的相对位置，等实际控件完成测量后再避让键盘和系统边缘。 */
internal fun scaleOverlayOffset(offset: Int, before: Int, after: Int): Int {
    if (before <= 0 || after <= 0 || before == after) return offset
    return (offset.toDouble() * after / before).roundToInt()
}

enum class CapsuleState {
    HIDDEN,
    IDLE,
    RECORDING,
    TRANSCRIBING,
    SUCCESS,
    ERROR,
}

/** 自绘极简图标（纯白大麦克风 / 纯红呼吸点 / 银白细旋转环 / 翡翠对勾 / 琥珀点）。 */
private class CapsuleIndicatorView(context: Context) : View(context) {
    private val density get() = resources.displayMetrics.density
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val oval = RectF()
    private val tick = Path()
    private var state: CapsuleState = CapsuleState.IDLE
    private var phase: Float = 0f

    fun setState(newState: CapsuleState) {
        if (state == newState) return
        state = newState
        requestLayout()
        invalidate()
    }

    fun stepAnimation() {
        phase += 0.16f
        invalidate()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val szDp = if (state == CapsuleState.IDLE) 28f else 24f
        val sz = (szDp * density).toInt()
        setMeasuredDimension(resolveSize(sz, widthMeasureSpec), resolveSize(sz, heightMeasureSpec))
    }

    override fun onDraw(canvas: Canvas) {
        val cx = width / 2f
        val cy = height / 2f
        val d = if (state == CapsuleState.IDLE) width / 28f else density

        when (state) {
            CapsuleState.IDLE -> {
                paint.style = Paint.Style.FILL
                paint.color = 0xF8FFFFFF.toInt()
                val micW = 7.4f * d
                val micH = 12.2f * d
                val topY = cy - 9.2f * d
                canvas.drawRoundRect(
                    cx - micW / 2f, topY, cx + micW / 2f, topY + micH,
                    micW / 2f,
                    micW / 2f,
                    paint,
                )

                paint.style = Paint.Style.STROKE
                paint.strokeWidth = 2.0f * d
                paint.strokeCap = Paint.Cap.ROUND
                oval.set(cx - 7.2f * d, cy - 3.6f * d, cx + 7.2f * d, cy + 6.4f * d)
                canvas.drawArc(oval, 0f, 180f, false, paint)
                canvas.drawLine(cx, cy + 6.4f * d, cx, cy + 10.0f * d, paint)
                canvas.drawLine(cx - 4.2f * d, cy + 10.0f * d, cx + 4.2f * d, cy + 10.0f * d, paint)
            }
            CapsuleState.RECORDING -> {
                val pulse = 0.68f + 0.32f * sin(phase * 2.2).toFloat()
                paint.style = Paint.Style.FILL
                paint.color = Color.argb((255 * pulse).toInt(), 255, 109, 77)
                canvas.drawCircle(cx, cy, 5.2f * d, paint)
            }
            CapsuleState.TRANSCRIBING -> {
                val r = 7.8f * d
                oval.set(cx - r, cy - r, cx + r, cy + r)
                paint.style = Paint.Style.STROKE
                paint.strokeWidth = 2.0f * d
                paint.strokeCap = Paint.Cap.ROUND
                paint.color = Color.argb(46, 255, 255, 255)
                canvas.drawOval(oval, paint)

                paint.color = 0xF5FFFFFF.toInt()
                val startDeg = (phase * 145f) % 360f
                canvas.drawArc(oval, startDeg, 105f, false, paint)
            }
            CapsuleState.SUCCESS -> {
                paint.style = Paint.Style.STROKE
                paint.strokeWidth = 2.4f * d
                paint.strokeCap = Paint.Cap.ROUND
                paint.strokeJoin = Paint.Join.ROUND
                paint.color = 0xFF34D399.toInt()
                tick.apply {
                    rewind()
                    moveTo(cx - 5.8f * d, cy + 0.4f * d)
                    lineTo(cx - 1.5f * d, cy + 4.6f * d)
                    lineTo(cx + 6.4f * d, cy - 4.2f * d)
                }
                canvas.drawPath(tick, paint)
            }
            CapsuleState.ERROR -> {
                paint.style = Paint.Style.FILL
                paint.color = 0xFFF59E0B.toInt()
                canvas.drawCircle(cx, cy, 5.2f * d, paint)
            }
            CapsuleState.HIDDEN -> Unit
        }
    }
}

/** 五根音量条。 */
private class MiniWaveformView(context: Context) : View(context) {
    private val density get() = resources.displayMetrics.density
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val bars = FloatArray(5) { 0.2f }
    private val weights = floatArrayOf(0.52f, 0.85f, 1.0f, 0.85f, 0.52f)
    @Volatile private var targetLevel = 0f
    private var phase = 0f

    fun setAudioLevel(level: Float) {
        targetLevel = level.coerceIn(0f, 1f)
    }

    fun stepAnimation() {
        phase += 0.18f
        for (i in bars.indices) {
            val ripple = 0.16f + 0.08f * sin(phase * 2.5 + i * 1.05).toFloat()
            val target = max(ripple, min(1f, targetLevel * weights[i] * 1.22f))
            bars[i] = bars[i] * 0.50f + target * 0.50f
        }
        invalidate()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        setMeasuredDimension(resolveSize((38 * density).toInt(), widthMeasureSpec),
            resolveSize((24 * density).toInt(), heightMeasureSpec))
    }

    override fun onDraw(canvas: Canvas) {
        val d = density
        val barW = 3.0f * d
        val gap = 4.2f * d
        val totalW = bars.size * barW + (bars.size - 1) * gap
        val startX = (width - totalW) / 2f
        val cy = height / 2f

        for (i in bars.indices) {
            val v = bars[i]
            val h = (5f + v * 16f) * d
            val x = startX + i * (barW + gap)
            paint.color = Color.argb((190 + 65 * v).toInt(), 119, 230, 193)
            canvas.drawRoundRect(
                x, cy - h / 2f, x + barW, cy + h / 2f,
                barW / 2f,
                barW / 2f,
                paint,
            )
        }
    }
}

/**
 * 归属于软件自身（VoiceTypeEngine）的独立悬浮窗控制器：
 * - 优先使用应用级 TYPE_APPLICATION_OVERLAY（完全脱离无障碍服务的窗口生命周期，隐藏/显示/长按绝不影响无障碍开关）；
 *   若用户暂未授予悬浮窗权限，自动无感回退到无障碍上下文窗口。
 * - 支持轻触开始录音、拖动移位、以及待命态长按 0.5 秒安全临时收起悬浮球。
 */
class FloatingOverlayManager(
    private val appContext: Context,
    private val fallbackA11yContextProvider: () -> Context?,
    private val onPrepareRecord: () -> Unit,
    private val onDiscardTouch: () -> Unit,
    private val onStartRecord: () -> Unit,
    private val onStopRecord: () -> Unit,
    private val onCancelRecord: () -> Unit,
    private val onControlsLost: () -> Unit,
    private val onRetryLast: () -> Unit,
    private val onLongPressDismiss: () -> Unit,
    private val onEdgeHandleTapped: () -> Unit,
    private val onStateChanged: (CapsuleState) -> Unit,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val density: Float
        get() = appContext.resources.displayMetrics.density
    private val isTablet: Boolean
        get() = appContext.resources.configuration.smallestScreenWidthDp >= 600
    private var touchSlop = ViewConfiguration.get(appContext).scaledTouchSlop
    private var controlDensity = 0f
    private var controlFontScale = 0f

    private var capsuleView: LinearLayout? = null
    private var capsuleBg: GradientDrawable? = null
    private var capsuleParams: WindowManager.LayoutParams? = null
    private var capsuleActiveWm: WindowManager? = null
    private var attachedScreenSize: Pair<Int, Int>? = null
    private var capsuleWindowType: Int = WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY

    private var indicatorView: CapsuleIndicatorView? = null
    private var titleView: TextView? = null
    private var waveformView: MiniWaveformView? = null
    private var actionButton: TextView? = null
    private var cancelButton: TextView? = null

    private var edgeHandleView: View? = null
    private var edgeHandleParams: WindowManager.LayoutParams? = null
    private var edgeActiveWm: WindowManager? = null

    @Volatile
    private var state: CapsuleState = CapsuleState.HIDDEN
        set(value) {
            if (field == value) return
            field = value
            onStateChanged(value)
        }
    private var userDraggedPosition: Pair<Int, Int>? = null
    private var lastDraggedOrientation: Int = appContext.resources.configuration.orientation
    private var lastAnchorRect: Rect? = null
    private var lastImeRect: Rect? = null
    private var idleLayoutValid = false
    private var autoHideRunnable: Runnable? = null
    private var recordingSeconds = 0
    private var recordingWithContext = false
    private var pendingLongPress: Runnable? = null

    private inline fun runOnMainImmediate(crossinline block: () -> Unit) {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            block()
        } else {
            mainHandler.post { block() }
        }
    }

    /** 获取当前真实屏幕宽高（兼容平板横竖屏旋转、分屏与小窗模式，避免旧版 displayMetrics 过期）。 */
    private fun liveScreenSize(): Pair<Int, Int> {
        val wm = capsuleActiveWm ?: (appContext.getSystemService(Context.WINDOW_SERVICE) as WindowManager)
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            try {
                val b = wm.currentWindowMetrics.bounds
                if (b.width() > 0 && b.height() > 0) b.width() to b.height()
                else appContext.resources.displayMetrics.let { it.widthPixels to it.heightPixels }
            } catch (_: Throwable) {
                appContext.resources.displayMetrics.let { it.widthPixels to it.heightPixels }
            }
        } else {
            appContext.resources.displayMetrics.let { it.widthPixels to it.heightPixels }
        }
    }

    /** 区分底部全宽停靠键盘 vs 平板常见的浮动小键盘（悬浮键盘不应强行把语音球顶到屏幕顶部）。 */
    private fun isDockedBottomIme(ime: Rect?, screenW: Int, screenH: Int): Boolean {
        if (ime == null || ime.isEmpty) return false
        return ime.bottom >= screenH - dp(90f) && ime.width() >= (screenW * 0.60f).toInt()
    }

    /** 平板旋转横竖屏或分屏尺寸变化时自动重置旧方向拖拽坐标并重新校正边界。 */
    fun onScreenMetricsChanged() {
        mainHandler.post {
            idleLayoutValid = false
            if (edgeHandleView != null) {
                releaseEdgeHandle()
                setEdgeHandleVisible(true)
            }
            val curOri = appContext.resources.configuration.orientation
            if (curOri != lastDraggedOrientation || controlDensity != density) {
                userDraggedPosition = null
                lastDraggedOrientation = curOri
            }
            if (state != CapsuleState.HIDDEN) {
                val previous = attachedScreenSize
                val current = liveScreenSize()
                val params = capsuleParams
                if (previous != null && previous != current && params != null) {
                    params.x = scaleOverlayOffset(params.x, previous.first, current.first)
                    params.y = scaleOverlayOffset(params.y, previous.second, current.second)
                    lastAnchorRect = null
                    lastImeRect = null
                    if (userDraggedPosition != null) userDraggedPosition = params.x to params.y
                    capsuleView?.let { safeUpdateView(it, params) }
                }
                attachedScreenSize = current
                applyCompactCircleStyle(state == CapsuleState.IDLE)
                if (state == CapsuleState.RECORDING) updateRecordingLabel()
                keepInsideScreenBounds()
            }
        }
    }

    private val animTick = object : Runnable {
        override fun run() {
            if (state == CapsuleState.RECORDING || state == CapsuleState.TRANSCRIBING) {
                indicatorView?.stepAnimation()
                if (state == CapsuleState.RECORDING && waveformView?.isVisible == true) {
                    waveformView?.stepAnimation()
                }
                mainHandler.postDelayed(this, 35L)
            }
        }
    }

    val currentState: CapsuleState
        get() = state

    fun hasHostWindow(): Boolean = resolveHostWindow() != null

    val recordingControlsAvailable: Boolean
        get() = state == CapsuleState.RECORDING && capsuleActiveWm != null

    private fun stillOwnsRecordingWindow(): Boolean {
        val view = capsuleView ?: return false
        if (!view.isAttachedToWindow || capsuleActiveWm == null) return false
        return when (capsuleWindowType) {
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY -> Settings.canDrawOverlays(appContext)
            else -> view.context === fallbackA11yContextProvider()
        }
    }

    private fun dp(v: Float): Int = (v * density).toInt()

    /** 选择窗口宿主：优先使用软件自身的 TYPE_APPLICATION_OVERLAY，彻底与无障碍开关解耦。 */
    private fun resolveHostWindow(): Pair<Context, Int>? {
        if (Settings.canDrawOverlays(appContext)) {
            return appContext to WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        }
        val a11yCtx = fallbackA11yContextProvider()
        if (a11yCtx != null) {
            return a11yCtx to WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY
        }
        return null
    }

    private fun createOverlayParams(
        windowType: Int,
        x: Int,
        y: Int,
        gravity: Int = Gravity.TOP or Gravity.START,
    ): WindowManager.LayoutParams {
        return WindowManager.LayoutParams(
            WindowManager.LayoutParams.WRAP_CONTENT,
            WindowManager.LayoutParams.WRAP_CONTENT,
            windowType,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
                WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            this.gravity = gravity
            this.x = x
            this.y = y
        }
    }

    @SuppressLint("ClickableViewAccessibility")
    private fun ensureCapsuleCreated(hostCtx: Context, windowType: Int) {
        if (capsuleView?.context === hostCtx && capsuleWindowType == windowType) return

        // 若窗口类型发生切换（如刚授予了独立悬浮窗权限），先安全卸载旧视图再重建
        detachCapsuleViewOnly()
        capsuleView = null
        capsuleWindowType = windowType

        val bg = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = 28f * density
            setColor(0xED121B1F.toInt())
        }
        capsuleBg = bg

        val root = LinearLayout(hostCtx).apply {
            isSoundEffectsEnabled = false
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            background = bg
            minimumWidth = dp(52f)
            minimumHeight = dp(52f)
            setPadding(dp(12f), dp(10f), dp(12f), dp(10f))
            addOnLayoutChangeListener { _, l, t, r, b, oldL, oldT, oldR, oldB ->
                if (r - l != oldR - oldL || b - t != oldB - oldT) keepInsideScreenBounds()
            }
        }

        val indicator = CapsuleIndicatorView(hostCtx).also {
            root.addView(it, LinearLayout.LayoutParams(dp(28f), dp(28f)))
        }

        val title = TextView(hostCtx).apply {
            setTextColor(0xF5FFFFFF.toInt())
            maxLines = 1
            ellipsize = TextUtils.TruncateAt.END
            fontFeatureSettings = "tnum"
            visibility = View.GONE
        }.also {
            root.addView(
                it,
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply {
                    weight = 1f
                }
            )
        }

        val wave = MiniWaveformView(hostCtx).apply {
            visibility = View.GONE
        }.also {
            root.addView(
                it,
                LinearLayout.LayoutParams(dp(38f), dp(24f))
            )
        }

        val actionBg = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            setColor(0xFF83EBC7.toInt())
        }
        val actionBtn = TextView(hostCtx).apply {
            isSoundEffectsEnabled = false
            setTextColor(0xFF09090B.toInt())
            gravity = Gravity.CENTER
            background = actionBg
            maxLines = 1
            visibility = View.GONE
            setOnClickListener {
                when (state) {
                    CapsuleState.RECORDING -> onStopRecord()
                    CapsuleState.ERROR -> if (isVisible) onRetryLast()
                    else -> Unit
                }
            }
        }.also {
            root.addView(
                it,
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                )
            )
        }

        val cancelBtn = TextView(hostCtx).apply {
            isSoundEffectsEnabled = false
            text = "✕"
            setTextColor(0xCCFFFFFF.toInt())
            gravity = Gravity.CENTER
            visibility = View.GONE
            setOnClickListener {
                when (state) {
                    CapsuleState.RECORDING -> onCancelRecord()
                    CapsuleState.ERROR -> hide()
                    else -> Unit
                }
            }
        }.also {
            root.addView(
                it,
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                )
            )
        }

        var downRawX = 0f
        var downRawY = 0f
        var startX = 0
        var startY = 0
        var dragging = false
        var longPressed = false
        var downState = CapsuleState.HIDDEN

        root.setOnClickListener {
            when (state) {
                CapsuleState.IDLE -> onStartRecord()
                CapsuleState.RECORDING -> onStopRecord()
                CapsuleState.ERROR -> if (actionBtn.isVisible) onRetryLast()
                else -> Unit
            }
        }
        root.setOnLongClickListener {
            if (state != CapsuleState.IDLE) false else {
                onLongPressDismiss()
                true
            }
        }

        val longPressRunnable = Runnable {
            if (!dragging && state == CapsuleState.IDLE) {
                onDiscardTouch()
                longPressed = true
                root.performLongClick()
            }
        }
        pendingLongPress = longPressRunnable

        root.setOnTouchListener { _, event ->
            val lp = capsuleParams ?: return@setOnTouchListener false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downState = state
                    downRawX = event.rawX
                    downRawY = event.rawY
                    startX = lp.x
                    startY = lp.y
                    dragging = false
                    longPressed = false
                    if (state == CapsuleState.IDLE) {
                        mainHandler.removeCallbacks(longPressRunnable)
                        mainHandler.postDelayed(longPressRunnable, 520L)
                        onPrepareRecord()
                    }
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (event.rawX - downRawX).toInt()
                    val dy = (event.rawY - downRawY).toInt()
                    val dragSlop = max(touchSlop, dp(10f))
                    if (!dragging && (abs(dx) > dragSlop || abs(dy) > dragSlop)) {
                        dragging = true
                        onDiscardTouch()
                        mainHandler.removeCallbacks(longPressRunnable)
                    }
                    if (dragging && !longPressed) {
                        val (screenW, screenH) = liveScreenSize()
                        lp.x = (startX + dx).coerceIn(dp(8f), max(dp(8f), screenW - root.width - dp(8f)))
                        lp.y = (startY + dy).coerceIn(dp(44f), max(dp(44f), screenH - root.height - dp(24f)))
                        userDraggedPosition = lp.x to lp.y
                        lastDraggedOrientation = appContext.resources.configuration.orientation
                        safeUpdateView(root, lp)
                    }
                    true
                }
                MotionEvent.ACTION_UP -> {
                    mainHandler.removeCallbacks(longPressRunnable)
                    if (!dragging && !longPressed && downState == state) root.performClick()
                    onDiscardTouch()
                    true
                }
                MotionEvent.ACTION_CANCEL -> {
                    mainHandler.removeCallbacks(longPressRunnable)
                    onDiscardTouch()
                    true
                }
                else -> false
            }
        }

        val (screenW, screenH) = liveScreenSize()
        val defaultX = max(dp(12f), screenW - dp(if (isTablet) 82f else 72f))
        val defaultY = (screenH * 0.45f).toInt()
        val params = createOverlayParams(windowType, defaultX, defaultY)

        capsuleView = root
        capsuleParams = params
        indicatorView = indicator
        titleView = title
        waveformView = wave
        actionButton = actionBtn
        cancelButton = cancelBtn
        controlDensity = 0f
    }

    /** 系统调整显示大小或字体时，原生 View 里存的 px 不会跟着 dp/sp 更新。
     * 保留原窗口、触摸监听和正在进行的录音，只更新尺寸，不重挂无障碍锚点。 */
    private fun updateControlMetrics(root: LinearLayout) {
        val fontScale = appContext.resources.configuration.fontScale
        if (controlDensity == density && controlFontScale == fontScale) return
        controlDensity = density
        controlFontScale = fontScale
        touchSlop = ViewConfiguration.get(root.context).scaledTouchSlop
        root.elevation = 6f * density
        capsuleBg?.setStroke(max(1, dp(1f)), 0x45FFFFFF)
        titleView?.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            updateLayoutParams<LinearLayout.LayoutParams> { marginStart = dp(6f) }
        }
        waveformView?.updateLayoutParams<LinearLayout.LayoutParams> {
            width = dp(38f)
            height = dp(24f)
            marginStart = dp(10f)
        }
        actionButton?.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            minHeight = dp(48f)
            minWidth = dp(72f)
            setPadding(dp(14f), dp(6f), dp(14f), dp(6f))
            (background as? GradientDrawable)?.cornerRadius = 26f * density
            updateLayoutParams<LinearLayout.LayoutParams> { marginStart = dp(10f) }
        }
        cancelButton?.apply {
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            minWidth = dp(48f)
            minHeight = dp(48f)
            updateLayoutParams<LinearLayout.LayoutParams> { marginStart = dp(2f) }
        }
    }

    private fun applyCompactCircleStyle(isCircle: Boolean) {
        val root = capsuleView ?: return
        val ind = indicatorView ?: return
        updateControlMetrics(root)
        val tablet = isTablet
        root.contentDescription = when (state) {
            CapsuleState.IDLE -> "开始语音输入，长按暂时收起"
            CapsuleState.RECORDING -> "正在录音，点按结束"
            else -> null
        }
        root.isClickable = isCircle || state == CapsuleState.RECORDING
        root.isLongClickable = isCircle
        cancelButton?.contentDescription = if (state == CapsuleState.RECORDING) "取消录音" else "关闭提示"
        if (isCircle) {
            val sz = if (tablet) 58f else 52f
            val pad = if (tablet) 13f else 12f
            val iconSz = if (tablet) 32f else 28f
            root.minimumWidth = dp(sz)
            root.minimumHeight = dp(sz)
            root.setPadding(dp(pad), dp(pad), dp(pad), dp(pad))
            capsuleBg?.cornerRadius = (sz / 2f) * density
            ind.layoutParams = LinearLayout.LayoutParams(dp(iconSz), dp(iconSz))
        } else {
            val controls = state == CapsuleState.RECORDING || state == CapsuleState.ERROR
            val h = if (controls) 60f else 52f
            root.minimumWidth = dp(if (tablet) 62f else 54f)
            root.minimumHeight = dp(h)
            root.setPadding(dp(if (tablet) 16f else 12f), dp(6f), dp(if (controls) 4f else 18f), dp(6f))
            capsuleBg?.cornerRadius = 60f * density
            ind.layoutParams = LinearLayout.LayoutParams(dp(if (tablet) 26f else 24f), dp(if (tablet) 26f else 24f))
        }
    }

    fun showIdleNear(anchorRect: Rect?, imeRect: Rect? = null, forceFromActive: Boolean = false) {
        runOnMainImmediate {
            // 绝对防御：录音或转写期间，任何来自无障碍事件的 showIdleNear 都严禁把胶囊覆盖回待命圆球！
            if (!forceFromActive && (state == CapsuleState.RECORDING || state == CapsuleState.TRANSCRIBING)) {
                if (anchorRect != null && !anchorRect.isEmpty) lastAnchorRect = Rect(anchorRect)
                if (imeRect != null && !imeRect.isEmpty) lastImeRect = Rect(imeRect)
                return@runOnMainImmediate
            }
            val (hostCtx, winType) = resolveHostWindow() ?: return@runOnMainImmediate
            // 650ms 巡检和窗口事件会反复报告相同位置，不重复布局引发下一轮窗口事件。
            if (idleLayoutValid && state == CapsuleState.IDLE && capsuleView?.isAttachedToWindow == true &&
                capsuleView?.context === hostCtx && capsuleWindowType == winType &&
                anchorRect == lastAnchorRect && imeRect == lastImeRect) return@runOnMainImmediate
            cancelAutoHide()
            if (anchorRect != null && !anchorRect.isEmpty) {
                lastAnchorRect = Rect(anchorRect)
            }
            if (imeRect != null && !imeRect.isEmpty) {
                lastImeRect = Rect(imeRect)
            } else if (imeRect == null) {
                lastImeRect = null
            }

            val wasHidden = state == CapsuleState.HIDDEN
            ensureCapsuleCreated(hostCtx, winType)
            state = CapsuleState.IDLE
            applyCompactCircleStyle(isCircle = true)
            indicatorView?.setState(CapsuleState.IDLE)
            titleView?.visibility = View.GONE
            waveformView?.visibility = View.GONE
            actionButton?.visibility = View.GONE
            cancelButton?.visibility = View.GONE

            positionSmart(anchorRect ?: lastAnchorRect, imeRect ?: lastImeRect, estWidthDp = 54f, estHeightDp = 54f)
            attachCapsuleIfNeeded(hostCtx, animatePopIn = wasHidden)
            idleLayoutValid = true
            keepInsideScreenBounds()
        }
    }

    fun showRecording(hasContext: Boolean = false) {
        runOnMainImmediate {
            val (hostCtx, winType) = resolveHostWindow() ?: return@runOnMainImmediate
            cancelAutoHide()
            ensureCapsuleCreated(hostCtx, winType)
            state = CapsuleState.RECORDING
            applyCompactCircleStyle(isCircle = false)
            indicatorView?.setState(CapsuleState.RECORDING)
            recordingSeconds = 0
            recordingWithContext = hasContext
            waveformView?.setAudioLevel(0f)
            updateRecordingLabel()
            actionButton?.apply {
                text = "结束"
                visibility = View.VISIBLE
            }
            cancelButton?.visibility = View.VISIBLE

            attachCapsuleIfNeeded(hostCtx, animatePopIn = false)
            keepInsideScreenBounds()
            mainHandler.removeCallbacks(animTick)
            mainHandler.post(animTick)
        }
    }

    fun updateRecordingProgress(elapsedMs: Long, hasContext: Boolean) {
        runOnMainImmediate {
            if (state != CapsuleState.RECORDING) return@runOnMainImmediate
            val totalSec = (elapsedMs / 1000L).toInt().coerceAtLeast(0)
            if (totalSec == recordingSeconds && hasContext == recordingWithContext) return@runOnMainImmediate
            if (totalSec > 0 && !stillOwnsRecordingWindow()) {
                hide()
                onControlsLost()
                return@runOnMainImmediate
            }
            recordingSeconds = totalSec
            recordingWithContext = hasContext
            updateRecordingLabel()
        }
    }

    private fun updateRecordingLabel() {
        val title = titleView ?: return
        val size = liveScreenSize().first / density
        val scale = appContext.resources.configuration.fontScale.coerceAtLeast(1f)
        val time = "${recordingSeconds / 60}:${(recordingSeconds % 60).toString().padStart(2, '0')}"
        // 窄屏先收起辅助信息和音量条，保证计时、结束与取消可见。
        val showContext = recordingWithContext && size >= 265f + 110f * scale
        title.text = if (showContext) "$time · 上下文" else time
        title.contentDescription = if (recordingWithContext) "$time，已带上下文" else time
        title.visibility = View.VISIBLE
        waveformView?.isVisible = size >= 296f + 72f * scale
    }

    fun updateAudioLevel(level: Float) {
        waveformView?.setAudioLevel(level)
    }

    fun updateTranscriptionProgress(index: Int, total: Int) {
        runOnMainImmediate {
            if (state == CapsuleState.TRANSCRIBING) titleView?.text = appContext.getString(com.voicetype.android.R.string.transcription_progress, index, total)
        }
    }

    fun showTranscribing(hasContext: Boolean) {
        runOnMainImmediate {
            val (hostCtx, winType) = resolveHostWindow() ?: return@runOnMainImmediate
            cancelAutoHide()
            ensureCapsuleCreated(hostCtx, winType)
            state = CapsuleState.TRANSCRIBING
            applyCompactCircleStyle(isCircle = false)
            indicatorView?.setState(CapsuleState.TRANSCRIBING)
            titleView?.apply {
                text = if (hasContext) "转写中 · 上下文" else "转写中"
                contentDescription = null
                visibility = View.VISIBLE
            }
            waveformView?.visibility = View.GONE
            actionButton?.visibility = View.GONE
            cancelButton?.visibility = View.GONE

            attachCapsuleIfNeeded(hostCtx, animatePopIn = false)
            keepInsideScreenBounds()
            mainHandler.removeCallbacks(animTick)
            mainHandler.post(animTick)
        }
    }

    fun showSuccess(message: String = "已输入", shouldStayIdleCheck: () -> Boolean) {
        runOnMainImmediate {
            val (hostCtx, winType) = resolveHostWindow() ?: return@runOnMainImmediate
            cancelAutoHide()
            ensureCapsuleCreated(hostCtx, winType)
            state = CapsuleState.SUCCESS
            mainHandler.removeCallbacks(animTick)
            applyCompactCircleStyle(isCircle = false)
            indicatorView?.setState(CapsuleState.SUCCESS)
            titleView?.apply {
                text = message
                contentDescription = null
                visibility = View.VISIBLE
            }
            waveformView?.visibility = View.GONE
            actionButton?.visibility = View.GONE
            cancelButton?.visibility = View.GONE

            attachCapsuleIfNeeded(hostCtx, animatePopIn = false)
            keepInsideScreenBounds()
            scheduleAutoHide(900L) {
                if (state == CapsuleState.SUCCESS) {
                    if (shouldStayIdleCheck()) {
                        showIdleNear(lastAnchorRect, lastImeRect, forceFromActive = true)
                    } else {
                        hide()
                    }
                }
            }
        }
    }

    fun showError(shortMessage: String = "转写失败", canRetry: Boolean = true, shouldStayIdleCheck: () -> Boolean) {
        runOnMainImmediate {
            val (hostCtx, winType) = resolveHostWindow() ?: return@runOnMainImmediate
            cancelAutoHide()
            ensureCapsuleCreated(hostCtx, winType)
            state = CapsuleState.ERROR
            mainHandler.removeCallbacks(animTick)
            applyCompactCircleStyle(isCircle = false)
            indicatorView?.setState(CapsuleState.ERROR)
            titleView?.apply {
                text = shortMessage
                contentDescription = null
                visibility = View.VISIBLE
            }
            waveformView?.visibility = View.GONE
            actionButton?.apply {
                text = "重试"
                visibility = if (canRetry) View.VISIBLE else View.GONE
            }
            cancelButton?.visibility = View.VISIBLE
            capsuleView?.isClickable = canRetry
            attachCapsuleIfNeeded(hostCtx, animatePopIn = false)
            keepInsideScreenBounds()
            scheduleAutoHide(5000L) {
                if (state == CapsuleState.ERROR) {
                    if (shouldStayIdleCheck()) {
                        showIdleNear(lastAnchorRect, lastImeRect, forceFromActive = true)
                    } else {
                        hide()
                    }
                }
            }
        }
    }

    fun hide() {
        runOnMainImmediate {
            cancelAutoHide()
            state = CapsuleState.HIDDEN
            lastImeRect = null
            mainHandler.removeCallbacks(animTick)
            detachCapsuleViewOnly()
        }
    }

    private fun detachCapsuleViewOnly() {
        onDiscardTouch()
        idleLayoutValid = false
        attachedScreenSize = null
        pendingLongPress?.let { mainHandler.removeCallbacks(it) }
        val v = capsuleView ?: return
        val wm = capsuleActiveWm
        if (wm != null) {
            try {
                v.animate().cancel()
                wm.removeViewImmediate(v)
            } catch (_: Throwable) {
            }
        }
        capsuleActiveWm = null
    }

    private fun releaseEdgeHandle() {
        val v = edgeHandleView
        if (v != null) {
            try {
                edgeActiveWm?.removeViewImmediate(v)
            } catch (_: Throwable) {
            }
        }
        edgeHandleView = null
        edgeActiveWm = null
        edgeHandleParams = null
    }

    /** 只释放依赖旧无障碍窗口的视图，主悬浮窗用应用上下文，服务重绑时不动它。 */
    fun releaseServiceWindow(service: Context): Boolean {
        if (edgeHandleView?.context === service) releaseEdgeHandle()
        if (capsuleView?.context !== service) return false
        val interrupt = state == CapsuleState.RECORDING
        hide()
        capsuleView = null
        capsuleParams = null
        capsuleBg = null
        indicatorView = null
        titleView = null
        waveformView = null
        actionButton = null
        cancelButton = null
        pendingLongPress = null
        return interrupt
    }

    @SuppressLint("ClickableViewAccessibility")
    fun setEdgeHandleVisible(visible: Boolean) {
        runOnMainImmediate {
            val host = if (visible) resolveHostWindow() else null
            if (host == null) {
                releaseEdgeHandle()
                return@runOnMainImmediate
            }
            val (hostCtx, winType) = host
            if (edgeHandleView?.context !== hostCtx) releaseEdgeHandle()
            if (edgeHandleView == null) {
                val handle = View(hostCtx).apply {
                    contentDescription = "唤出语音球"
                    background = GradientDrawable().apply {
                        shape = GradientDrawable.RECTANGLE
                        cornerRadii = floatArrayOf(
                            8f * density, 8f * density,
                            0f, 0f,
                            0f, 0f,
                            8f * density, 8f * density,
                        )
                        setColor(0x8C141417.toInt())
                        setStroke(max(1, dp(0.8f)), 0x55FFFFFF)
                    }
                    setOnClickListener { onEdgeHandleTapped() }
                }
                val metrics = appContext.resources.displayMetrics
                val params = createOverlayParams(
                    windowType = winType,
                    x = 0,
                    y = (metrics.heightPixels * 0.42f).toInt(),
                    gravity = Gravity.TOP or Gravity.END,
                ).apply {
                    width = dp(12f)
                    height = dp(60f)
                }
                edgeHandleView = handle
                edgeHandleParams = params
            }

            val v = edgeHandleView ?: return@runOnMainImmediate
            val lp = edgeHandleParams ?: return@runOnMainImmediate
            if (edgeActiveWm == null) {
                try {
                    val wm = hostCtx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
                    wm.addView(v, lp)
                    edgeActiveWm = wm
                } catch (t: Throwable) {
                    AppDiagnostics.logError("addEdgeHandle", t)
                }
            }
        }
    }

    fun destroy() {
        hide()
        setEdgeHandleVisible(false)
        mainHandler.post {
            capsuleView = null
            edgeHandleView = null
        }
    }

    private fun positionSmart(anchor: Rect?, ime: Rect?, estWidthDp: Float, estHeightDp: Float) {
        val lp = capsuleParams ?: return
        val (screenW, screenH) = liveScreenSize()
        val scaleBoost = if (isTablet) 6f else 0f
        val estW = dp(estWidthDp + scaleBoost)
        val estH = dp(estHeightDp + scaleBoost)
        val minY = dp(56f)
        val dockedIme = isDockedBottomIme(ime, screenW, screenH)
        val imeLimitY = if (dockedIme && ime != null && ime.top > minY + estH + dp(20f)) {
            ime.top - estH - dp(14f)
        } else {
            screenH - estH - dp(40f)
        }

        val curOri = appContext.resources.configuration.orientation
        if (curOri != lastDraggedOrientation) {
            userDraggedPosition = null
            lastDraggedOrientation = curOri
        }

        val dragged = userDraggedPosition
        if (dragged != null) {
            lp.x = dragged.first.coerceIn(dp(10f), max(dp(10f), screenW - estW - dp(10f)))
            lp.y = dragged.second.coerceIn(minY, max(minY, imeLimitY))
            return
        }

        if (anchor != null && !anchor.isEmpty) {
            val targetX = (anchor.right - estW).coerceIn(dp(14f), max(dp(14f), screenW - estW - dp(14f)))
            val aboveAnchor = anchor.top - estH - dp(12f)
            val candidateY = if (aboveAnchor >= minY) aboveAnchor else (anchor.bottom + dp(12f))
            lp.x = targetX
            lp.y = candidateY.coerceIn(minY, max(minY, imeLimitY))
            // 若平板启用了浮动小键盘且恰好与悬浮球重叠，优先挪到浮动小键盘上方或左侧避让
            if (!dockedIme && ime != null && !ime.isEmpty) {
                val ballRect = Rect(lp.x, lp.y, lp.x + estW, lp.y + estH)
                if (Rect.intersects(ballRect, ime)) {
                    val aboveFloatIme = ime.top - estH - dp(12f)
                    if (aboveFloatIme >= minY) {
                        lp.y = aboveFloatIme
                    }
                }
            }
        } else if (ime != null && !ime.isEmpty) {
            lp.x = if (dockedIme) {
                max(dp(14f), screenW - estW - dp(16f))
            } else {
                (ime.right - estW).coerceIn(dp(14f), max(dp(14f), screenW - estW - dp(14f)))
            }
            lp.y = if (dockedIme) {
                max(minY, imeLimitY)
            } else {
                (ime.top - estH - dp(12f)).coerceIn(minY, max(minY, screenH - estH - dp(40f)))
            }
        } else {
            lp.x = max(dp(14f), screenW - estW - dp(16f))
            lp.y = (screenH * 0.44f).toInt().coerceIn(minY, max(minY, imeLimitY))
        }
    }

    private fun keepInsideScreenBounds() {
        val v = capsuleView ?: return
        val lp = capsuleParams ?: return
        if (!v.isAttachedToWindow) return
        v.post {
            if (capsuleView !== v || !v.isAttachedToWindow) return@post
            val (screenW, screenH) = liveScreenSize()
            val w = if (v.width > 0) v.width else dp(62f)
            val h = if (v.height > 0) v.height else dp(56f)
            val minY = dp(48f)
            val ime = lastImeRect
            val dockedIme = isDockedBottomIme(ime, screenW, screenH)
            val maxY = if (dockedIme && ime != null && ime.top > minY + h + dp(20f)) {
                ime.top - h - dp(12f)
            } else {
                screenH - h - dp(24f)
            }
            val maxX = max(dp(10f), screenW - w - dp(10f))
            val clampedX = lp.x.coerceIn(dp(10f), maxX)
            val clampedY = lp.y.coerceIn(minY, max(minY, maxY))
            if (clampedX != lp.x || clampedY != lp.y) {
                lp.x = clampedX
                lp.y = clampedY
                safeUpdateView(v, lp)
            }
        }
    }

    private fun attachCapsuleIfNeeded(hostCtx: Context, animatePopIn: Boolean) {
        val v = capsuleView ?: return
        val lp = capsuleParams ?: return
        if (!v.isAttachedToWindow) {
            try {
                if (animatePopIn) {
                    v.alpha = 0f
                    v.scaleX = 0.85f
                    v.scaleY = 0.85f
                } else {
                    v.alpha = 1f
                    v.scaleX = 1f
                    v.scaleY = 1f
                }
                val wm = hostCtx.getSystemService(Context.WINDOW_SERVICE) as WindowManager
                wm.addView(v, lp)
                capsuleActiveWm = wm
                attachedScreenSize = liveScreenSize()
                if (animatePopIn) {
                    v.animate()
                        .alpha(1f)
                        .scaleX(1f)
                        .scaleY(1f)
                        .setDuration(150L)
                        .start()
                }
            } catch (t: Throwable) {
                AppDiagnostics.logError("attachCapsule", t)
            }
        } else {
            safeUpdateView(v, lp)
        }
    }

    private fun safeUpdateView(view: View, lp: WindowManager.LayoutParams) {
        val wm = capsuleActiveWm ?: return
        if (view.isAttachedToWindow) {
            try {
                wm.updateViewLayout(view, lp)
            } catch (_: Throwable) {
            }
        }
    }

    private fun cancelAutoHide() {
        autoHideRunnable?.let { mainHandler.removeCallbacks(it) }
        autoHideRunnable = null
    }

    private fun scheduleAutoHide(delayMs: Long, action: () -> Unit) {
        cancelAutoHide()
        val r = Runnable { action() }
        autoHideRunnable = r
        mainHandler.postDelayed(r, delayMs)
    }
}
