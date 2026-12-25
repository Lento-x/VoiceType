package com.voicetype.android.service

import android.Manifest
import android.annotation.SuppressLint
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Rect
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import android.widget.Toast
import androidx.core.content.ContextCompat
import com.voicetype.android.MainActivity
import com.voicetype.android.audio.WavAudioRecorder
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.data.TranscriptionHistory
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.transcriber.TranscriberFactory
import com.voicetype.android.transcriber.TranscriptionException
import com.voicetype.android.transcriber.TranscriptionRequest
import com.voicetype.android.util.AppDiagnostics
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

/**
 * 归属于 VoiceType 软件自身的核心引擎（由应用进程与常驻前台服务持有，不绑定无障碍生命周期）：
 * 1. 统一管理悬浮窗（优先 TYPE_APPLICATION_OVERLAY）、麦克风录音（WavAudioRecorder）与大模型转写；
 * 2. 无障碍服务仅作为“输入框探针 + 文字写入通道”向本引擎汇报当前焦点，由软件本身决定何时弹出/收起悬浮球；
 * 3. 待命态内置 650ms 轻量巡检：一旦离开输入框、收起键盘或回到系统桌面，悬浮球必然自动收起；
 * 4. 长按悬浮球 0.5s 仅临时隐藏悬浮球本身，绝不触碰或关闭无障碍服务。
 */
@SuppressLint("StaticFieldLeak")
object VoiceTypeEngine {
    private const val TAG = "VoiceTypeEngine"

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val recorder = WavAudioRecorder()
    val sessionMemory = SessionContextMemory()

    @Volatile
    private var appCtx: Context? = null
    private var settingsRepo: SettingsRepository? = null
    private var overlay: FloatingOverlayManager? = null

    private var activePackageName: String = ""
    private var lastAnchorBounds: Rect? = null
    private var lastImeBounds: Rect? = null
    private var lastContextSnapshot: ScreenContextSnapshot? = null
    private var lastContextText: String = ""
    private var temporarilyDismissedKey: String? = null

    private var hideDebounceRunnable: Runnable? = null
    private var watchdogRunning = false

    @Volatile
    private var isTranscribing: Boolean = false

    private val _lastStatusNote = MutableStateFlow("")
    val lastStatusNote: StateFlow<String> = _lastStatusNote.asStateFlow()

    private val idleWatchdog = object : Runnable {
        override fun run() {
            val ov = overlay
            val repo = settingsRepo
            if (ov == null || repo == null || ov.currentState != CapsuleState.IDLE) {
                watchdogRunning = false
                return
            }
            if (!repo.current.keepFloatingAlwaysVisible) {
                val stillActive = VoiceTypeAccessibilityService.pollIsInputStillActive()
                if (!stillActive) {
                    hideOverlayImmediate("巡检：已离开输入框")
                    watchdogRunning = false
                    return
                }
            }
            mainHandler.postDelayed(this, 650L)
        }
    }

    fun init(context: Context) {
        if (appCtx != null) return
        synchronized(this) {
            if (appCtx != null) return
            val ctx = context.applicationContext
            appCtx = ctx
            AppDiagnostics.init(ctx)
            TranscriptionHistory.init(ctx)
            com.voicetype.android.util.AccessibilityAutoHealer.registerRealtimeGuard(ctx)
            val repo = SettingsRepository.getInstance(ctx)
            settingsRepo = repo

            val ov = FloatingOverlayManager(
                appContext = ctx,
                fallbackA11yContextProvider = { VoiceTypeAccessibilityService.currentContextOrNull() },
                onStartRecord = { startVoiceCapture() },
                onStopRecord = { stopAndTranscribe() },
                onCancelRecord = { cancelVoiceCapture() },
                onRetryLast = { retryLastRecording() },
                onLongPressDismiss = { dismissFloatingBallTemporarily() },
                onEdgeHandleTapped = { summonManually() },
            )
            overlay = ov

            scope.launch {
                repo.config.collect { cfg ->
                    try {
                        if (!cfg.masterEnabled) {
                            recorder.cancel()
                            ov.setEdgeHandleVisible(false)
                            hideOverlayImmediate("总开关已关闭")
                            return@collect
                        }
                        ov.setEdgeHandleVisible(cfg.showEdgeHandle)
                        if (cfg.keepFloatingAlwaysVisible) {
                            cancelPendingHide()
                            if (ov.currentState == CapsuleState.HIDDEN) {
                                ov.showIdleNear(lastAnchorBounds, lastImeBounds)
                            }
                        } else {
                            // 关闭“常驻”或未点进输入框时，若当前无活跃输入框则立即隐藏
                            if (ov.currentState == CapsuleState.IDLE &&
                                (!cfg.autoShowOnEditText || !VoiceTypeAccessibilityService.pollIsInputStillActive())
                            ) {
                                hideOverlayImmediate("配置切换收起")
                            }
                        }
                    } catch (t: Throwable) {
                        AppDiagnostics.logError("engineConfigCollect", t)
                    }
                }
            }
            AppDiagnostics.log("VoiceType 核心引擎已在软件自身进程初始化")
        }
    }

    /** 首页最顶层「全局语音输入总开关」一键开启 / 彻底停用。 */
    fun setMasterEnabled(context: Context, enabled: Boolean) {
        val repo = settingsRepo ?: SettingsRepository.getInstance(context)
        repo.update { it.copy(masterEnabled = enabled) }
        if (enabled) {
            VoiceRecordingService.startKeepAliveFromForeground(context)
            com.voicetype.android.util.AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(
                context,
                forceNow = true,
            )
            AppDiagnostics.log("已打开全局总开关：常驻保活与自动自愈已启动")
        } else {
            try {
                recorder.cancel()
            } catch (_: Throwable) {
            }
            overlay?.setEdgeHandleVisible(false)
            hideOverlayImmediate("用户手动关闭总开关")
            VoiceRecordingService.stopAll(context)
            com.voicetype.android.util.AccessibilityAutoHealer.disableAccessibilityCleanly(context)
        }
    }

    /** 由无障碍探针汇报当前屏幕输入框状态，由软件本身统一裁决悬浮窗显示或隐藏。 */
    fun onInputStateReported(
        isInputActive: Boolean,
        packageName: String,
        anchorBounds: Rect?,
        imeBounds: Rect?,
        isPassword: Boolean,
        explicitTap: Boolean,
    ) {
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        if (!cfg.masterEnabled) return

        val st = ov.currentState
        // 同时检查 recorder.isRecording 与 isTranscribing，彻底封死异步状态竞态
        if (recorder.isRecording || isTranscribing || st == CapsuleState.RECORDING || st == CapsuleState.TRANSCRIBING) {
            if (anchorBounds != null && !anchorBounds.isEmpty) lastAnchorBounds = Rect(anchorBounds)
            if (imeBounds != null && !imeBounds.isEmpty) lastImeBounds = Rect(imeBounds)
            return
        }

        if (isPassword) {
            if (!cfg.keepFloatingAlwaysVisible) {
                hideOverlayImmediate("进入密码框自动避让")
            }
            return
        }

        if (packageName.isNotBlank()) {
            activePackageName = packageName
        }

        if (isInputActive) {
            val key = "$packageName:${anchorBounds?.centerY()?.div(60) ?: -1}"
            if (explicitTap) {
                temporarilyDismissedKey = null
            }
            if (!cfg.keepFloatingAlwaysVisible && temporarilyDismissedKey == key) {
                return
            }
            if (!cfg.autoShowOnEditText && !cfg.keepFloatingAlwaysVisible) {
                return
            }

            cancelPendingHide()
            if (anchorBounds != null && !anchorBounds.isEmpty) {
                lastAnchorBounds = Rect(anchorBounds)
            }
            lastImeBounds = imeBounds?.let { Rect(it) }
            ov.showIdleNear(anchorBounds ?: lastAnchorBounds, imeBounds)
            ensureIdleWatchdogStarted()
        } else {
            temporarilyDismissedKey = null
            if (!cfg.keepFloatingAlwaysVisible && st == CapsuleState.IDLE) {
                scheduleFastHide()
            }
        }
    }

    /** 进入桌面 Launcher、收起软键盘或无障碍断开时立即隐藏悬浮球（0 延迟）。 */
    fun onExitInputImmediate(reason: String) {
        temporarilyDismissedKey = null
        val cfg = settingsRepo?.current
        if (cfg?.keepFloatingAlwaysVisible == true) return
        val st = overlay?.currentState ?: return
        if (recorder.isRecording || isTranscribing || st == CapsuleState.RECORDING || st == CapsuleState.TRANSCRIBING) return
        hideOverlayImmediate(reason)
    }

    fun onScreenConfigChanged() {
        overlay?.onScreenMetricsChanged()
    }

    fun summonManually(): Boolean {
        val ctx = appCtx ?: return false
        val ov = overlay ?: return false
        mainHandler.post {
            temporarilyDismissedKey = null
            cancelPendingHide()
            val snap = VoiceTypeAccessibilityService.inspectCurrentFocusBounds()
            ov.showIdleNear(snap?.first ?: lastAnchorBounds, snap?.second ?: lastImeBounds)
            Toast.makeText(ctx, "已临时唤出语音球（长按 0.5 秒可收起）", Toast.LENGTH_SHORT).show()
        }
        return true
    }

    private fun dismissFloatingBallTemporarily() {
        val ctx = appCtx ?: return
        val key = "$activePackageName:${lastAnchorBounds?.centerY()?.div(60) ?: -1}"
        temporarilyDismissedKey = key
        vibrateClick(settingsRepo?.current?.hapticFeedback == true)
        hideOverlayImmediate("用户长按临时收起悬浮球")
        Toast.makeText(ctx, "已收起语音球，再次点击输入框即会弹出", Toast.LENGTH_SHORT).show()
        AppDiagnostics.log("用户长按临时收起了悬浮球（无障碍与后台服务继续常驻）")
    }

    private fun hideOverlayImmediate(reason: String) {
        cancelPendingHide()
        lastAnchorBounds = null
        lastImeBounds = null
        val ov = overlay ?: return
        if (ov.currentState != CapsuleState.HIDDEN) {
            ov.hide()
            Log.d(TAG, "隐藏悬浮球: $reason")
        }
    }

    private fun cancelPendingHide() {
        hideDebounceRunnable?.let { mainHandler.removeCallbacks(it) }
        hideDebounceRunnable = null
    }

    private fun scheduleFastHide() {
        cancelPendingHide()
        val r = Runnable {
            val cfg = settingsRepo?.current ?: return@Runnable
            if (cfg.keepFloatingAlwaysVisible) return@Runnable
            val ov = overlay ?: return@Runnable
            if (ov.currentState == CapsuleState.IDLE && !VoiceTypeAccessibilityService.pollIsInputStillActive()) {
                hideOverlayImmediate("焦点离开输入框")
            }
        }
        hideDebounceRunnable = r
        mainHandler.postDelayed(r, 220L)
    }

    private fun ensureIdleWatchdogStarted() {
        if (watchdogRunning) return
        watchdogRunning = true
        mainHandler.removeCallbacks(idleWatchdog)
        mainHandler.postDelayed(idleWatchdog, 650L)
    }

    // ---- 录音与大模型转写（完全在软件自身引擎中执行） ----

    private fun lastRecordingFile(ctx: Context): File = File(ctx.cacheDir, "last_recording.wav")

    private fun startVoiceCapture() {
        val ctx = appCtx ?: return
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        try {
            if (isTranscribing) return
            // 自愈兜底：若底层录音标志意外处于活跃态但界面不在录音态，先安全取消残留会话再重新启动，绝不死锁
            if (recorder.isRecording) {
                if (ov.currentState == CapsuleState.RECORDING) return
                AppDiagnostics.log("检测到残留录音状态，已自动重置后重新开始录音")
                recorder.cancel()
            }

            val hasMic = ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
            if (!hasMic) {
                ov.showError("需开麦克风权限", canRetry = false) { shouldStayIdleAfterAction(cfg) }
                Toast.makeText(ctx, "尚未授予麦克风权限，请打开 VoiceType 开启", Toast.LENGTH_LONG).show()
                openMainApp(ctx)
                return
            }

            if (!cfg.hasApiKey()) {
                ov.showError("请先填 API Key", canRetry = false) { shouldStayIdleAfterAction(cfg) }
                Toast.makeText(ctx, "尚未填写 ${cfg.provider.displayName} 的 API Key，请先配置", Toast.LENGTH_LONG).show()
                openMainApp(ctx)
                return
            }

            vibrateClick(cfg.hapticFeedback)

            val captured = VoiceTypeAccessibilityService.captureContextForRecording(cfg, activePackageName)
            val snapshot = captured.first
            val ctxText = captured.second
            lastContextSnapshot = snapshot
            lastContextText = ctxText

            VoiceRecordingService.updateNotificationIfRunning(ctx, "正在聆听，点击悬浮条“■ 结束”完成输入")

            val hasContext = ctxText.isNotBlank()
            // 先同步切换到 RECORDING 状态（杜绝并发事件覆盖回 IDLE），再启动底层麦克风采集
            ov.showRecording(hasContext = hasContext)
            AppDiagnostics.log("开始录音 (pkg=${snapshot.packageName.ifBlank { activePackageName }}, ctx=${ctxText.length}字)")

            recorder.start(
                onLevel = { level -> ov.updateAudioLevel(level) },
                onDurationTick = { elapsed -> ov.updateRecordingProgress(elapsed, hasContext) },
                onMaxDurationReached = { mainHandler.post { stopAndTranscribe() } },
                onCaptureInterrupted = {
                    mainHandler.post {
                        VoiceRecordingService.updateNotificationIfRunning(ctx)
                        ov.showError("麦克风被中断", canRetry = false) { shouldStayIdleAfterAction(cfg) }
                    }
                },
            )
        } catch (t: Throwable) {
            recorder.cancel()
            VoiceRecordingService.updateNotificationIfRunning(ctx)
            AppDiagnostics.logError("startVoiceCapture", t)
            ov.showError("麦克风启动失败", canRetry = false) { shouldStayIdleAfterAction(cfg) }
        }
    }

    private fun stopAndTranscribe() {
        val ctx = appCtx ?: return
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        try {
            if (!recorder.isRecording) {
                if (ov.currentState == CapsuleState.RECORDING) {
                    ov.showIdleNear(lastAnchorBounds, lastImeBounds, forceFromActive = true)
                }
                return
            }
            vibrateClick(cfg.hapticFeedback)

            val outFile = lastRecordingFile(ctx)
            val res = recorder.stop(outputFile = outFile, minDurationSec = 0.4)
            VoiceRecordingService.updateNotificationIfRunning(ctx)
            if (!res.saved || res.file == null) {
                if (res.reason == "too_short") {
                    if (shouldStayIdleAfterAction(cfg)) {
                        ov.showIdleNear(lastAnchorBounds, lastImeBounds, forceFromActive = true)
                        ensureIdleWatchdogStarted()
                    } else {
                        hideOverlayImmediate("录音过短且已离开输入框")
                    }
                } else {
                    ov.showError("录音无效", canRetry = false) { shouldStayIdleAfterAction(cfg) }
                }
                return
            }

            transcribeAndDeliver(ctx, res.file, lastContextText, lastContextSnapshot)
        } catch (t: Throwable) {
            AppDiagnostics.logError("stopAndTranscribe", t)
            ov.showError("停止录音异常", canRetry = false) { shouldStayIdleAfterAction(cfg) }
        }
    }

    private fun cancelVoiceCapture() {
        val ctx = appCtx ?: return
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        try {
            recorder.cancel()
            VoiceRecordingService.updateNotificationIfRunning(ctx)
            vibrateClick(cfg.hapticFeedback)
            if (shouldStayIdleAfterAction(cfg)) {
                ov.showIdleNear(lastAnchorBounds, lastImeBounds, forceFromActive = true)
                ensureIdleWatchdogStarted()
            } else {
                hideOverlayImmediate("取消录音且已不在输入框")
            }
        } catch (t: Throwable) {
            AppDiagnostics.logError("cancelVoiceCapture", t)
        }
    }

    private fun retryLastRecording() {
        val ctx = appCtx ?: return
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        val file = lastRecordingFile(ctx)
        if (!file.exists() || file.length() <= 44L) {
            ov.showError("无录音缓存", canRetry = false) { shouldStayIdleAfterAction(cfg) }
            return
        }
        transcribeAndDeliver(ctx, file, lastContextText, lastContextSnapshot)
    }

    private fun shouldStayIdleAfterAction(cfg: VoiceTypeConfig): Boolean {
        return cfg.keepFloatingAlwaysVisible || VoiceTypeAccessibilityService.pollIsInputStillActive()
    }

    private fun transcribeAndDeliver(
        ctx: Context,
        audioFile: File,
        contextText: String,
        snapshot: ScreenContextSnapshot?,
    ) {
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        isTranscribing = true
        ov.showTranscribing(hasContext = contextText.isNotBlank())

        scope.launch {
            try {
                val text = withContext(Dispatchers.IO) {
                    val transcriber = TranscriberFactory.create(cfg)
                    transcriber.transcribe(
                        TranscriptionRequest(
                            audioFile = audioFile,
                            mode = cfg.mode,
                            systemPrompt = cfg.systemPrompt,
                            verbatimPrompt = cfg.verbatimPrompt,
                            customVocabulary = cfg.customVocabulary,
                            contextText = if (cfg.contextEnabled) contextText else "",
                            alwaysPolishWithContext = cfg.alwaysPolishWithContext,
                        )
                    )
                }

                if (text.isBlank()) {
                    isTranscribing = false
                    if (shouldStayIdleAfterAction(cfg)) {
                        ov.showIdleNear(lastAnchorBounds, lastImeBounds, forceFromActive = true)
                        ensureIdleWatchdogStarted()
                    } else {
                        hideOverlayImmediate("空白语音收起")
                    }
                    return@launch
                }

                // 先落盘保存到本地防丢失历史记录，再纯光标插入目标框（绝不丢稿）
                TranscriptionHistory.record(ctx, text)

                val insertMethod = VoiceTypeAccessibilityService.injectTextIfPossible(text)
                if (cfg.contextEnabled && snapshot?.blockedByPrivacy != true) {
                    val pkg = snapshot?.packageName?.ifBlank { activePackageName }.orEmpty()
                    sessionMemory.record(pkg, text)
                }

                isTranscribing = false
                if (insertMethod != null) {
                    val msg = "已直接填入输入框（$insertMethod，${text.length} 字）"
                    _lastStatusNote.value = msg
                    AppDiagnostics.log(msg)
                    ov.showSuccess("已输入") {
                        val stay = shouldStayIdleAfterAction(settingsRepo?.current ?: cfg)
                        if (stay) ensureIdleWatchdogStarted()
                        stay
                    }
                } else {
                    copyToClipboard(ctx, text)
                    val msg = "未命中可写输入框，已复制到剪贴板（${text.length} 字）"
                    _lastStatusNote.value = msg
                    AppDiagnostics.log(msg)
                    ov.showSuccess("已复制，可粘贴") {
                        val stay = shouldStayIdleAfterAction(settingsRepo?.current ?: cfg)
                        if (stay) ensureIdleWatchdogStarted()
                        stay
                    }
                }
            } catch (e: TranscriptionException) {
                isTranscribing = false
                Log.e(TAG, "转写失败: ${e.message}", e)
                _lastStatusNote.value = "转写失败：${e.message}"
                AppDiagnostics.logError("transcribe", e)
                Toast.makeText(ctx, e.message, Toast.LENGTH_SHORT).show()
                ov.showError("转写失败", canRetry = true) {
                    val stay = shouldStayIdleAfterAction(settingsRepo?.current ?: cfg)
                    if (stay) ensureIdleWatchdogStarted()
                    stay
                }
            } catch (t: Throwable) {
                isTranscribing = false
                Log.e(TAG, "转写异常", t)
                _lastStatusNote.value = "处理异常：${t.message}"
                AppDiagnostics.logError("transcribeThrowable", t)
                ov.showError("网络异常", canRetry = true) {
                    val stay = shouldStayIdleAfterAction(settingsRepo?.current ?: cfg)
                    if (stay) ensureIdleWatchdogStarted()
                    stay
                }
            } finally {
                isTranscribing = false
            }
        }
    }

    private fun copyToClipboard(ctx: Context, text: String) {
        try {
            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("VoiceType", text))
        } catch (_: Throwable) {
        }
    }

    private fun openMainApp(ctx: Context) {
        try {
            val intent = Intent(ctx, MainActivity::class.java).apply {
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
            }
            ctx.startActivity(intent)
        } catch (_: Throwable) {
        }
    }

    private fun vibrateClick(enabled: Boolean) {
        val ctx = appCtx ?: return
        if (!enabled) return
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                val vm = ctx.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager
                vm.defaultVibrator.vibrate(VibrationEffect.createOneShot(14L, VibrationEffect.DEFAULT_AMPLITUDE))
            } else {
                @Suppress("DEPRECATION")
                val v = ctx.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
                v.vibrate(VibrationEffect.createOneShot(14L, VibrationEffect.DEFAULT_AMPLITUDE))
            }
        } catch (_: Throwable) {
        }
    }
}
