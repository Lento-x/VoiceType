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
import android.util.TypedValue
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView
import com.voicetype.android.util.AppDiagnostics
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sin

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
    private val density = resources.displayMetrics.density
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private var state: CapsuleState = CapsuleState.IDLE
    private var phase: Float = 0f

    fun setState(newState: CapsuleState) {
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
        setMeasuredDimension(sz, sz)
    }

    override fun onDraw(canvas: Canvas) {
        val cx = width / 2f
        val cy = height / 2f
        val d = density

        when (state) {
            CapsuleState.IDLE -> {
                paint.style = Paint.Style.FILL
                paint.color = Color.parseColor("#F8FFFFFF")
                val micW = 7.4f * d
                val micH = 12.2f * d
                val topY = cy - 9.2f * d
                canvas.drawRoundRect(
                    RectF(cx - micW / 2f, topY, cx + micW / 2f, topY + micH),
                    micW / 2f,
                    micW / 2f,
                    paint,
                )

                paint.style = Paint.Style.STROKE
                paint.strokeWidth = 2.0f * d
                paint.strokeCap = Paint.Cap.ROUND
                val arcRect = RectF(cx - 7.2f * d, cy - 3.6f * d, cx + 7.2f * d, cy + 6.4f * d)
                canvas.drawArc(arcRect, 0f, 180f, false, paint)
                canvas.drawLine(cx, cy + 6.4f * d, cx, cy + 10.0f * d, paint)
                canvas.drawLine(cx - 4.2f * d, cy + 10.0f * d, cx + 4.2f * d, cy + 10.0f * d, paint)
            }
            CapsuleState.RECORDING -> {
                val pulse = 0.68f + 0.32f * sin(phase * 2.2).toFloat()
                paint.style = Paint.Style.FILL
                paint.color = Color.argb((255 * pulse).toInt(), 239, 68, 68)
                canvas.drawCircle(cx, cy, 5.2f * d, paint)
            }
            CapsuleState.TRANSCRIBING -> {
                val r = 7.8f * d
                val oval = RectF(cx - r, cy - r, cx + r, cy + r)
                paint.style = Paint.Style.STROKE
                paint.strokeWidth = 2.0f * d
                paint.strokeCap = Paint.Cap.ROUND
                paint.color = Color.argb(46, 255, 255, 255)
                canvas.drawOval(oval, paint)

                paint.color = Color.parseColor("#F5FFFFFF")
                val startDeg = (phase * 145f) % 360f
                canvas.drawArc(oval, startDeg, 105f, false, paint)
            }
            CapsuleState.SUCCESS -> {
                paint.style = Paint.Style.STROKE
                paint.strokeWidth = 2.4f * d
                paint.strokeCap = Paint.Cap.ROUND
                paint.strokeJoin = Paint.Join.ROUND
                paint.color = Color.parseColor("#34D399")
                val path = Path().apply {
                    moveTo(cx - 5.8f * d, cy + 0.4f * d)
                    lineTo(cx - 1.5f * d, cy + 4.6f * d)
                    lineTo(cx + 6.4f * d, cy - 4.2f * d)
                }
                canvas.drawPath(path, paint)
            }
            CapsuleState.ERROR -> {
                paint.style = Paint.Style.FILL
                paint.color = Color.parseColor("#F59E0B")
                canvas.drawCircle(cx, cy, 5.2f * d, paint)
            }
            CapsuleState.HIDDEN -> Unit
        }
    }
}

/** 轻盈纯白 5 根圆角动感声波条。 */
private class MiniWaveformView(context: Context) : View(context) {
    private val density = resources.displayMetrics.density
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.FILL }
    private val bars = FloatArray(5) { 0.2f }
    private var targetLevel = 0f
    private var phase = 0f

    fun setAudioLevel(level: Float) {
        targetLevel = level.coerceIn(0f, 1f)
    }

    fun stepAnimation() {
        phase += 0.18f
        val weights = floatArrayOf(0.52f, 0.85f, 1.0f, 0.85f, 0.52f)
        for (i in bars.indices) {
            val ripple = 0.16f + 0.08f * sin(phase * 2.5 + i * 1.05).toFloat()
            val target = max(ripple, min(1f, targetLevel * weights[i] * 1.22f))
            bars[i] = bars[i] * 0.50f + target * 0.50f
        }
        invalidate()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        setMeasuredDimension((38 * density).toInt(), (24 * density).toInt())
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
            paint.color = Color.argb((165 + 88 * v).toInt(), 255, 255, 255)
            canvas.drawRoundRect(
                RectF(x, cy - h / 2f, x + barW, cy + h / 2f),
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
    private val onStartRecord: () -> Unit,
    private val onStopRecord: () -> Unit,
    private val onCancelRecord: () -> Unit,
    private val onRetryLast: () -> Unit,
    private val onLongPressDismiss: () -> Unit,
    private val onEdgeHandleTapped: () -> Unit,
) {
    private val mainHandler = Handler(Looper.getMainLooper())
    private val density: Float
        get() = appContext.resources.displayMetrics.density
    private val isTablet: Boolean
        get() = appContext.resources.configuration.smallestScreenWidthDp >= 600
    private val touchSlop = ViewConfiguration.get(appContext).scaledTouchSlop

    private var capsuleView: LinearLayout? = null
    private var capsuleBg: GradientDrawable? = null
    private var capsuleParams: WindowManager.LayoutParams? = null
    private var capsuleActiveWm: WindowManager? = null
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
    private var userDraggedPosition: Pair<Int, Int>? = null
    private var lastDraggedOrientation: Int = appContext.resources.configuration.orientation
    private var lastAnchorRect: Rect? = null
    private var lastImeRect: Rect? = null
    private var autoHideRunnable: Runnable? = null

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
            val curOri = appContext.resources.configuration.orientation
            if (curOri != lastDraggedOrientation) {
                userDraggedPosition = null
                lastDraggedOrientation = curOri
            }
            if (state != CapsuleState.HIDDEN) {
                keepInsideScreenBounds()
            }
        }
    }

    private val animTick = object : Runnable {
        override fun run() {
            if (state == CapsuleState.RECORDING || state == CapsuleState.TRANSCRIBING) {
                indicatorView?.stepAnimation()
                if (state == CapsuleState.RECORDING) {
                    waveformView?.stepAnimation()
                }
                mainHandler.postDelayed(this, 35L)
            }
        }
    }

    val currentState: CapsuleState
        get() = state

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
        if (capsuleView != null && capsuleWindowType == windowType) return

        // 若窗口类型发生切换（如刚授予了独立悬浮窗权限），先安全卸载旧视图再重建
        detachCapsuleViewOnly()
        capsuleView = null
        capsuleWindowType = windowType

        val bg = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = 28f * density
            setColor(Color.parseColor("#B8141417"))
            setStroke(max(1, dp(1f)), Color.parseColor("#4DFFFFFF"))
        }
        capsuleBg = bg

        val root = LinearLayout(hostCtx).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER
            background = bg
            elevation = 6f * density
            minimumWidth = dp(52f)
            minimumHeight = dp(52f)
            setPadding(dp(12f), dp(10f), dp(12f), dp(10f))
        }

        val indicator = CapsuleIndicatorView(hostCtx).also {
            root.addView(it, LinearLayout.LayoutParams(dp(28f), dp(28f)))
        }

        val title = TextView(hostCtx).apply {
            setTextColor(Color.parseColor("#F5FFFFFF"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            maxLines = 1
            visibility = View.GONE
        }.also {
            root.addView(
                it,
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply {
                    marginStart = dp(8f)
                }
            )
        }

        val wave = MiniWaveformView(hostCtx).apply {
            visibility = View.GONE
        }.also {
            root.addView(
                it,
                LinearLayout.LayoutParams(dp(38f), dp(24f)).apply {
                    marginStart = dp(10f)
                }
            )
        }

        val actionBg = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = 18f * density
            setColor(Color.parseColor("#EBF4F4F5"))
        }
        val actionBtn = TextView(hostCtx).apply {
            setTextColor(Color.parseColor("#09090B"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            gravity = Gravity.CENTER
            background = actionBg
            minHeight = dp(38f)
            minWidth = dp(68f)
            setPadding(dp(16f), dp(8f), dp(16f), dp(8f))
            visibility = View.GONE
            setOnClickListener {
                when (state) {
                    CapsuleState.RECORDING -> onStopRecord()
                    CapsuleState.ERROR -> onRetryLast()
                    else -> Unit
                }
            }
        }.also {
            root.addView(
                it,
                LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT,
                ).apply {
                    marginStart = dp(12f)
                }
            )
        }

        val cancelBtn = TextView(hostCtx).apply {
            text = "✕"
            setTextColor(Color.parseColor("#CCFFFFFF"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 15f)
            gravity = Gravity.CENTER
            minWidth = dp(34f)
            minHeight = dp(36f)
            setPadding(dp(6f), dp(4f), dp(4f), dp(4f))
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
                ).apply {
                    marginStart = dp(6f)
                }
            )
        }

        var downRawX = 0f
        var downRawY = 0f
        var startX = 0
        var startY = 0
        var dragging = false
        var longPressed = false

        val longPressRunnable = Runnable {
            if (!dragging && state == CapsuleState.IDLE) {
                longPressed = true
                onLongPressDismiss()
            }
        }

        root.setOnTouchListener { _, event ->
            val lp = capsuleParams ?: return@setOnTouchListener false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downRawX = event.rawX
                    downRawY = event.rawY
                    startX = lp.x
                    startY = lp.y
                    dragging = false
                    longPressed = false
                    if (state == CapsuleState.IDLE) {
                        mainHandler.removeCallbacks(longPressRunnable)
                        mainHandler.postDelayed(longPressRunnable, 520L)
                    }
                    true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = (event.rawX - downRawX).toInt()
                    val dy = (event.rawY - downRawY).toInt()
                    val dragSlop = max(touchSlop, dp(10f))
                    if (!dragging && (abs(dx) > dragSlop || abs(dy) > dragSlop)) {
                        dragging = true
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
                    if (!dragging && !longPressed) {
                        when (state) {
                            CapsuleState.IDLE -> onStartRecord()
                            CapsuleState.RECORDING -> onStopRecord()
                            CapsuleState.ERROR -> onRetryLast()
                            else -> Unit
                        }
                    }
                    true
                }
                MotionEvent.ACTION_CANCEL -> {
                    mainHandler.removeCallbacks(longPressRunnable)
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
    }

    private fun applyCompactCircleStyle(isCircle: Boolean) {
        val root = capsuleView ?: return
        val ind = indicatorView ?: return
        val tablet = isTablet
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
            val h = if (tablet) 56f else 50f
            root.minimumWidth = dp(if (tablet) 62f else 54f)
            root.minimumHeight = dp(h)
            root.setPadding(dp(if (tablet) 18f else 15f), dp(8f), dp(if (tablet) 14f else 12f), dp(8f))
            capsuleBg?.cornerRadius = (h / 2f) * density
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
            titleView?.apply {
                text = if (hasContext) "0:00 · 上下文" else "0:00"
                visibility = View.VISIBLE
            }
            waveformView?.visibility = View.VISIBLE
            actionButton?.apply {
                text = "■ 结束"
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
            val mm = totalSec / 60
            val ss = totalSec % 60
            val timeStr = String.format("%d:%02d", mm, ss)
            titleView?.text = if (hasContext) "$timeStr · 上下文" else timeStr
        }
    }

    fun updateAudioLevel(level: Float) {
        waveformView?.setAudioLevel(level)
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
                visibility = View.VISIBLE
            }
            waveformView?.visibility = View.GONE
            actionButton?.apply {
                text = "重试"
                visibility = if (canRetry) View.VISIBLE else View.GONE
            }
            cancelButton?.visibility = View.VISIBLE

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
        val v = capsuleView ?: return
        val wm = capsuleActiveWm
        if (v.isAttachedToWindow && wm != null) {
            try {
                wm.removeViewImmediate(v)
            } catch (_: Throwable) {
            }
        }
        capsuleActiveWm = null
    }

    @SuppressLint("ClickableViewAccessibility")
    fun setEdgeHandleVisible(visible: Boolean) {
        mainHandler.post {
            if (!visible) {
                val v = edgeHandleView
                val wm = edgeActiveWm
                if (v != null && v.isAttachedToWindow && wm != null) {
                    try {
                        wm.removeViewImmediate(v)
                    } catch (_: Throwable) {
                    }
                }
                edgeActiveWm = null
                return@post
            }

            val (hostCtx, winType) = resolveHostWindow() ?: return@post
            if (edgeHandleView == null) {
                val handle = View(hostCtx).apply {
                    background = GradientDrawable().apply {
                        shape = GradientDrawable.RECTANGLE
                        cornerRadii = floatArrayOf(
                            8f * density, 8f * density,
                            0f, 0f,
                            0f, 0f,
                            8f * density, 8f * density,
                        )
                        setColor(Color.parseColor("#8C141417"))
                        setStroke(max(1, dp(0.8f)), Color.parseColor("#55FFFFFF"))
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

            val v = edgeHandleView ?: return@post
            val lp = edgeHandleParams ?: return@post
            if (!v.isAttachedToWindow) {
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
        capsuleView = null
        edgeHandleView = null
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
