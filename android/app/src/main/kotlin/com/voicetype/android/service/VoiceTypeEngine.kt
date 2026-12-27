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
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Log
import android.widget.Toast
import androidx.core.content.ContextCompat
import com.voicetype.android.MainActivity
import com.voicetype.android.audio.TapPreparation
import com.voicetype.android.audio.WavAudioRecorder
import com.voicetype.android.data.AudioClip
import com.voicetype.android.data.RecordingLibrary
import com.voicetype.android.data.RecordingState
import com.voicetype.android.transcriber.networkHint
import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.data.TranscriptionHistory
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.transcriber.TranscriberFactory
import com.voicetype.android.transcriber.TranscriptionException
import com.voicetype.android.transcriber.TranscriptionRequest
import com.voicetype.android.util.AppDiagnostics
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.util.concurrent.atomic.AtomicBoolean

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
    private val pendingInput = TapPreparation(scope, recorder::prepareInput, { runCatching { it.release() } })
    private val capturing get() = recorder.isRecording || pendingInput.starting
    val sessionMemory = SessionContextMemory()

    @Volatile
    private var appCtx: Context? = null
    private var settingsRepo: SettingsRepository? = null
    private var overlay: FloatingOverlayManager? = null

    private var activePackageName: String = ""
    @Volatile private var captureSerial = 0L
    private var lastAnchorBounds: Rect? = null
    private var lastImeBounds: Rect? = null
    private var recordingSnapshot: ScreenContextSnapshot? = null
    private var contextJob: Job? = null
    private var cachedSnapshot: ScreenContextSnapshot? = null
    private var recordingRevision = -1L
    private var cachedRevision = -1L
    private var temporarilyDismissedKey: String? = null
    @Volatile
    internal var editingApiKey = false
        private set

    private var hideDebounceRunnable: Runnable? = null
    private var watchdogRunning = false

    @Volatile
    private var deliveryJob: Job? = null
    private var storageBusy = false
    private val isTranscribing get() = deliveryJob != null || storageBusy

    private val _lastStatusNote = MutableStateFlow("")
    val lastStatusNote: StateFlow<String> = _lastStatusNote.asStateFlow()
    private val _capsuleState = MutableStateFlow(CapsuleState.HIDDEN)
    internal val capsuleState = _capsuleState.asStateFlow()
    internal lateinit var recordings: RecordingLibrary
        private set
    private lateinit var libraryReady: Job
    private var cachedClip: AudioClip? = null
    private val _deletePrompt = MutableStateFlow<AudioClip?>(null)
    internal val deletePrompt = _deletePrompt.asStateFlow()
    internal fun dismissDeletePrompt(clip: AudioClip) { _deletePrompt.compareAndSet(clip, null) }
    private val _replaying = MutableStateFlow(false)
    internal val replaying = _replaying.asStateFlow()

    private val idleWatchdog = object : Runnable {
        override fun run() {
            val ov = overlay
            val repo = settingsRepo
            if (ov == null || repo == null || ov.currentState != CapsuleState.IDLE) {
                watchdogRunning = false
                return
            }
            if (repo.current.keepFloatingAlwaysVisible) {
                watchdogRunning = false
                return
            } else {
                VoiceTypeAccessibilityService.refreshInput()
                val stillActive = VoiceTypeAccessibilityService.isInputStillActive()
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
            recordings = RecordingLibrary(File(ctx.noBackupFilesDir, "recordings"))
            libraryReady = scope.launch(Dispatchers.IO) {
                try {
                    recordings.initialize(File(ctx.cacheDir, "last_recording.wav"))
                } catch (e: Exception) {
                    AppDiagnostics.logError("recordingLibrary", e)
                }
            }
            com.voicetype.android.util.AccessibilityAutoHealer.registerRealtimeGuard(ctx)
            val repo = SettingsRepository.getInstance(ctx)
            settingsRepo = repo

            val ov = FloatingOverlayManager(
                appContext = ctx,
                fallbackA11yContextProvider = { VoiceTypeAccessibilityService.currentContextOrNull() },
                onPrepareRecord = { prepareTap(ctx) },
                onDiscardTouch = pendingInput::discardTouch,
                onStartRecord = { scope.launch { startVoiceCapture() } },
                onStopRecord = { stopAndTranscribe() },
                onCancelRecord = { cancelVoiceCapture() },
                onControlsLost = { onRecordingControlsLost() },
                onRetryLast = { retryLastRecording() },
                onLongPressDismiss = { dismissFloatingBallTemporarily() },
                onEdgeHandleTapped = { summonManually() },
                onStateChanged = { _capsuleState.value = it },
            )
            overlay = ov

            scope.launch {
                var previous = repo.current
                repo.config.collect { cfg ->
                    try {
                        if (!cfg.contextEnabled || !cfg.sameDestination(previous) ||
                            cfg.privacyBlacklist != previous.privacyBlacklist ||
                            cfg.contextMaxChars != previous.contextMaxChars) {
                            contextJob?.cancel()
                            sessionMemory.clear()
                            recordingSnapshot = recordingSnapshot?.withoutContext()
                            cachedSnapshot = cachedSnapshot?.withoutContext()
                        }
                        previous = cfg
                        if (!cfg.masterEnabled) {
                            cancelWork()
                            ov.setEdgeHandleVisible(false)
                            hideOverlayImmediate("总开关已关闭")
                            return@collect
                        }
                        ov.setEdgeHandleVisible(cfg.showEdgeHandle)
                        if (cfg.keepFloatingAlwaysVisible && !editingApiKey) {
                            cancelPendingHide()
                            if (ov.currentState == CapsuleState.HIDDEN) {
                                ov.showIdleNear(lastAnchorBounds, lastImeBounds)
                            }
                        } else {
                            // 关闭“常驻”或未点进输入框时，若当前无活跃输入框则立即隐藏
                            if (ov.currentState == CapsuleState.IDLE &&
                                (!cfg.autoShowOnEditText || !VoiceTypeAccessibilityService.isInputStillActive())
                            ) {
                                hideOverlayImmediate("配置切换收起")
                            } else if (ov.currentState == CapsuleState.IDLE) {
                                ensureIdleWatchdogStarted()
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
            AppDiagnostics.log("已打开总开关，已请求启动常驻服务")
        } else {
            cancelWork()
            overlay?.setEdgeHandleVisible(false)
            hideOverlayImmediate("用户手动关闭总开关")
            VoiceRecordingService.stopAll(context)
            com.voicetype.android.util.AccessibilityAutoHealer.disableAccessibilityCleanly(context)
        }
    }

    private fun ScreenContextSnapshot.withoutContext() =
        ScreenContextSnapshot(packageName = packageName, blockedByPrivacy = true, inputIdentity = inputIdentity)

    private fun cancelWork() {
        captureSerial++
        pendingInput.cancel()
        contextJob?.cancel()
        recordingSnapshot = null
        cachedSnapshot = cachedSnapshot?.withoutContext()
        sessionMemory.clear()
        temporarilyDismissedKey = null
        if (deliveryJob != null) {
            deliveryJob?.cancel()
            TranscriberFactory.cancelOngoingRequests()
        }
        try {
            recorder.cancel()
        } catch (e: Exception) {
            AppDiagnostics.logError("cancel", e)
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
        if (!cfg.masterEnabled || editingApiKey) return

        val st = ov.currentState
        // 同时检查 recorder.isRecording 与 isTranscribing，彻底封死异步状态竞态
        if (capturing || isTranscribing || st == CapsuleState.RECORDING || st == CapsuleState.TRANSCRIBING) {
            if (anchorBounds != null && !anchorBounds.isEmpty) lastAnchorBounds = Rect(anchorBounds)
            if (imeBounds != null && !imeBounds.isEmpty) lastImeBounds = Rect(imeBounds)
            return
        }

        // 窗口更新本身也会触发无障碍回调，不能把重试按钮瞬间刷回待命球。
        if ((st == CapsuleState.ERROR || st == CapsuleState.SUCCESS) && !explicitTap && !isPassword) return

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
        if (capturing || isTranscribing || st == CapsuleState.RECORDING || st == CapsuleState.TRANSCRIBING) return
        hideOverlayImmediate(reason)
    }

    fun onScreenConfigChanged() {
        overlay?.onScreenMetricsChanged()
    }

    fun onAccessibilityHostAvailable() {
        val cfg = settingsRepo?.current ?: return
        if (!cfg.masterEnabled) return
        val ov = overlay ?: return
        if (cfg.showEdgeHandle) ov.setEdgeHandleVisible(true)
        if (cfg.keepFloatingAlwaysVisible && !editingApiKey && ov.currentState == CapsuleState.HIDDEN &&
            temporarilyDismissedKey == null && !isTranscribing && !capturing) {
            ov.showIdleNear(lastAnchorBounds, lastImeBounds)
        }
    }

    fun onAccessibilityHostDestroyed(service: Context) {
        if (overlay?.releaseServiceWindow(service) == true) onRecordingControlsLost()
    }

    private fun onRecordingControlsLost() {
        if (capturing) {
            // 无独立悬浮窗且系统收回唯一的停止按钮，不能在没有操作入口时继续拾音。
            cancelVoiceCapture()
            _lastStatusNote.value = "悬浮窗连接中断，已取消录音"
            AppDiagnostics.log(_lastStatusNote.value)
        }
    }

    private val providerEditors = mutableSetOf<Any>()

    /** 配置窗口和模型弹窗的焦点变化顺序不固定。最后一个窗口失焦后马上恢复待命。 */
    internal fun setEditingApiKey(token: Any, active: Boolean) {
        if (active) providerEditors.add(token) else providerEditors.remove(token)
        val focused = providerEditors.isNotEmpty()
        if (editingApiKey == focused) return
        editingApiKey = focused
        if (focused) {
            val state = overlay?.currentState
            if (!capturing && !isTranscribing &&
                state != CapsuleState.RECORDING && state != CapsuleState.TRANSCRIBING) {
                hideOverlayImmediate("正在编辑接口密钥")
            }
        } else if (settingsRepo?.current?.keepFloatingAlwaysVisible == true) {
            onAccessibilityHostAvailable()
        }
        VoiceTypeAccessibilityService.refreshInput()
    }

    fun onSampleTouched() {
        val cfg = settingsRepo?.current ?: return
        if (!cfg.masterEnabled || !cfg.autoShowOnEditText || temporarilyDismissedKey == null) return
        temporarilyDismissedKey = null
        VoiceTypeAccessibilityService.refreshInput()
    }

    fun summonManually(): Boolean {
        val ctx = appCtx ?: return false
        val ov = overlay ?: return false
        if (editingApiKey || settingsRepo?.current?.masterEnabled != true || !ov.hasHostWindow()) return false
        mainHandler.post {
            if (editingApiKey || settingsRepo?.current?.masterEnabled != true || isTranscribing || capturing) return@post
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
            if (ov.currentState == CapsuleState.IDLE && !VoiceTypeAccessibilityService.isInputStillActive()) {
                hideOverlayImmediate("焦点离开输入框")
            }
        }
        hideDebounceRunnable = r
        mainHandler.postDelayed(r, 220L)
    }

    private fun ensureIdleWatchdogStarted() {
        if (watchdogRunning || settingsRepo?.current?.keepFloatingAlwaysVisible == true) return
        watchdogRunning = true
        mainHandler.removeCallbacks(idleWatchdog)
        mainHandler.postDelayed(idleWatchdog, 650L)
    }

    // ---- 录音与大模型转写（完全在软件自身引擎中执行） ----

    /** A history retry always needs explicit confirmation and never targets the active editor. */
    internal fun retryToHistory(clip: AudioClip, confirmed: VoiceTypeConfig): Boolean {
        val ctx = appCtx ?: return false
        val cfg = settingsRepo?.current ?: return false
        if (!cfg.masterEnabled || !cfg.hasApiKey() || editingApiKey || isTranscribing || capturing ||
            _deletePrompt.value != null || cfg != confirmed || !cfg.sameDestination(confirmed) ||
            clip !in recordings.clips.value || !clip.matches()) return false
        transcribeAndDeliver(ctx, clip.file, null, historyOnly = true)
        return true
    }

    internal fun deleteRecording(clip: AudioClip, result: (Boolean) -> Unit) {
        if (isTranscribing || capturing) {
            result(false)
            return
        }
        storageBusy = true
        scope.launch {
            val deleted = try {
                withContext(Dispatchers.IO) { recordings.delete(clip) }
            } catch (_: Exception) {
                false
            } finally {
                storageBusy = false
            }
            if (deleted && cachedClip?.file == clip.file) {
                cachedClip = null
                cachedSnapshot = null
                cachedRevision = -1L
            }
            result(deleted)
        }
    }

    private fun prepareTap(ctx: Context) {
        // Optional acceleration. A transient permission query failure must not
        // take down the accessibility service or suppress the normal click.
        try {
            val cfg = settingsRepo?.current ?: return
            if (!cfg.masterEnabled || editingApiKey || !cfg.hasApiKey() || isTranscribing || capturing) return
            if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED) pendingInput.prepare()
        } catch (e: Exception) {
            AppDiagnostics.logError("prepareTap", e)
        }
    }

    private suspend fun startVoiceCapture() {
        val clickedAt = SystemClock.elapsedRealtime()
        if (editingApiKey) return
        val ctx = appCtx ?: return
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        try {
            if (!cfg.masterEnabled || isTranscribing || pendingInput.starting) return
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
                val message = if (cfg.provider == ProviderType.CUSTOM && cfg.activeCustom == null)
                    "请在模型页重新选择供应商" else "请先填写 ${cfg.providerName} 的 API 密钥"
                Toast.makeText(ctx, message, Toast.LENGTH_LONG).show()
                openMainApp(ctx)
                return
            }

            val expected = VoiceTypeAccessibilityService.currentInputTarget()
            recordingRevision = settingsRepo?.destinationRevision ?: -1L
            recordingSnapshot = expected
            contextJob?.cancel()
            val serial = ++captureSerial

            val hasContext = AtomicBoolean(false)
            // 先同步切换到 RECORDING 状态（杜绝并发事件覆盖回 IDLE），再启动底层麦克风采集
            ov.showRecording()
            if (!ov.recordingControlsAvailable) {
                pendingInput.discardTouch()
                recordingSnapshot = null
                VoiceRecordingService.updateNotificationIfRunning(ctx)
                ov.hide()
                _lastStatusNote.value = "请重新授权悬浮窗或连接无障碍服务"
                Toast.makeText(ctx, _lastStatusNote.value, Toast.LENGTH_SHORT).show()
                return
            }
            val input = pendingInput.take()
            // The window, permission or destination might have changed during
            // a slow device open. Never start a now-unowned microphone.
            if (serial != captureSerial || editingApiKey || !ov.recordingControlsAvailable ||
                settingsRepo?.current?.masterEnabled != true || settingsRepo?.destinationRevision != recordingRevision ||
                ContextCompat.checkSelfPermission(ctx, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                runCatching { input.release() }
                if (serial == captureSerial) cancelVoiceCapture()
                return
            }
            var firstLevel = true
            val started = recorder.start(
                recorder = input,
                onLevel = { level ->
                    if (serial == captureSerial) {
                        if (firstLevel) {
                            firstLevel = false
                            val latency = SystemClock.elapsedRealtime() - clickedAt
                            Log.d(TAG, "First audio frame after click: ${latency}ms")
                        }
                        ov.updateAudioLevel(level)
                    }
                },
                onDurationTick = { elapsed ->
                    if (serial == captureSerial) ov.updateRecordingProgress(elapsed, hasContext.get())
                },
                onMaxDurationReached = { mainHandler.post { if (serial == captureSerial) stopAndTranscribe() } },
                onCaptureInterrupted = {
                    mainHandler.post {
                        if (serial != captureSerial || settingsRepo?.current?.masterEnabled != true) return@post
                        VoiceRecordingService.updateNotificationIfRunning(ctx)
                        ov.showError("麦克风被中断", canRetry = false) { shouldStayIdleAfterAction(cfg) }
                    }
                },
            )
            check(started) { "正在使用麦克风" }
            val latency = SystemClock.elapsedRealtime() - clickedAt
            vibrateClick(cfg.hapticFeedback)
            VoiceRecordingService.updateNotificationIfRunning(ctx, "正在聆听，点击悬浮条“结束”完成输入")
            AppDiagnostics.log("开始录音 · 启动用时 ${latency}ms")
            // 读取远端内容绝不能延迟开麦。过期、跨窗口或已关闭的读取直接丢弃。
            if (cfg.contextEnabled && expected.packageName.isNotBlank() && expected.packageName != ctx.packageName) {
                contextJob = scope.launch {
                    val snap = VoiceTypeAccessibilityService.captureContextForRecording(cfg, expected)
                    if (captureSerial != serial || !recorder.isRecording ||
                        settingsRepo?.current?.contextEnabled != true) return@launch
                    recordingSnapshot = snap
                    hasContext.set(snap.formatForPrompt(cfg.contextMaxChars).isNotBlank())
                }
            }
        } catch (_: CancellationException) {
            // Stop, cancel, master-off and a lost control window all revoke
            // the pending tap. Their handlers already own the next UI state.
            return
        } catch (t: Throwable) {
            captureSerial++
            pendingInput.cancel()
            contextJob?.cancel()
            recordingSnapshot = null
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
            if (pendingInput.starting) {
                cancelVoiceCapture()
                return
            }
            if (!recorder.isRecording) {
                if (ov.currentState == CapsuleState.RECORDING) {
                    ov.showIdleNear(lastAnchorBounds, lastImeBounds, forceFromActive = true)
                }
                return
            }
            captureSerial++
            contextJob?.cancel()
            val pcm = recorder.finish()
            vibrateClick(cfg.hapticFeedback)
            VoiceRecordingService.updateNotificationIfRunning(ctx)
            if (pcm == null) {
                recordingSnapshot = null
                if (shouldStayIdleAfterAction(cfg)) {
                    ov.showIdleNear(lastAnchorBounds, lastImeBounds, forceFromActive = true)
                    ensureIdleWatchdogStarted()
                } else hideOverlayImmediate("录音过短且已离开输入框")
                return
            }

            // Once the user finishes a valid clip, persist it even if master-off cancels delivery.
            val serial = captureSerial
            val file = recordings.newFile()
            storageBusy = true
            ov.showTranscribing(hasContext = false)
            scope.launch {
                try {
                    libraryReady.join()
                    withContext(Dispatchers.IO) {
                        pcm.save(file)
                        recordings.refresh()
                    }
                } catch (e: Exception) {
                    AppDiagnostics.logError("saveRecording", e)
                    _lastStatusNote.value = "录音未能保存，请检查手机可用空间"
                    if (serial == captureSerial) {
                        recordingSnapshot = null
                        ov.showError("录音保存失败", canRetry = false) { shouldStayIdleAfterAction(cfg) }
                        Toast.makeText(ctx, _lastStatusNote.value, Toast.LENGTH_LONG).show()
                    }
                    return@launch
                } finally {
                    storageBusy = false
                }
                if (serial != captureSerial || settingsRepo?.current?.masterEnabled != true) return@launch
                cachedClip = recordings.clips.value.firstOrNull { it.file == file }
                cachedSnapshot = recordingSnapshot
                recordingSnapshot = null
                cachedRevision = recordingRevision
                if (cachedRevision != settingsRepo?.destinationRevision) {
                    requestRetryConfirmation(ctx, cfg, ov)
                    return@launch
                }
                transcribeAndDeliver(ctx, file, cachedSnapshot)
            }
        } catch (t: Throwable) {
            AppDiagnostics.logError("stopAndTranscribe", t)
            ov.showError("停止录音异常", canRetry = false) { shouldStayIdleAfterAction(cfg) }
        }
    }

    private fun cancelVoiceCapture() {
        captureSerial++
        pendingInput.cancel()
        contextJob?.cancel()
        recordingSnapshot = null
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

    private fun requestRetryConfirmation(ctx: Context, cfg: VoiceTypeConfig, ov: FloatingOverlayManager) {
        cachedSnapshot = null
        _lastStatusNote.value = "供应商或接口已更改，请到首页的本地记录确认重试。"
        Toast.makeText(ctx, _lastStatusNote.value, Toast.LENGTH_LONG).show()
        ov.showError("请到首页重试", canRetry = false) { shouldStayIdleAfterAction(cfg) }
    }

    private fun retryLastRecording() {
        if (editingApiKey) return
        val ctx = appCtx ?: return
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        if (!cfg.masterEnabled || isTranscribing || capturing) return
        val clip = cachedClip
        if (clip == null || !clip.matches()) {
            ov.showError("无录音缓存", canRetry = false) { shouldStayIdleAfterAction(cfg) }
            return
        }
        if (cachedRevision != settingsRepo?.destinationRevision) {
            requestRetryConfirmation(ctx, cfg, ov)
            return
        }
        transcribeAndDeliver(ctx, clip.file, cachedSnapshot)
    }

    private fun shouldStayIdleAfterAction(cfg: VoiceTypeConfig): Boolean {
        val current = settingsRepo?.current ?: cfg
        val stay = current.masterEnabled && !editingApiKey && (current.keepFloatingAlwaysVisible ||
            (current.autoShowOnEditText && VoiceTypeAccessibilityService.isInputStillActive()))
        if (stay && !current.keepFloatingAlwaysVisible) ensureIdleWatchdogStarted()
        return stay
    }

    private fun transcribeAndDeliver(
        ctx: Context,
        audioFile: File,
        snapshot: ScreenContextSnapshot?,
        historyOnly: Boolean = false,
    ) {
        val ov = overlay ?: return
        val cfg = settingsRepo?.current ?: return
        if (!cfg.masterEnabled || isTranscribing) return
        val contextText = if (cfg.contextEnabled) snapshot?.formatForPrompt(cfg.contextMaxChars).orEmpty() else ""
        if (historyOnly) {
            _replaying.value = true
            _lastStatusNote.value = "正在重新转写所选录音…"
            hideOverlayImmediate("首页手动重试")
        } else ov.showTranscribing(hasContext = contextText.isNotBlank())

        // 对转写任务保留所有权，用户关闭总开关时取消网络、挂起中的聚焦和剪贴板操作。
        val revision = settingsRepo?.destinationRevision
        val job = scope.launch(start = CoroutineStart.LAZY) {
            var completed = false
            suspend fun mark(state: RecordingState, detail: String = ""): Boolean = withContext(Dispatchers.IO) {
                val saved = recordings.update(audioFile, state, detail)
                if (!saved) AppDiagnostics.log("⚠ 录音状态未保存，请检查可用空间")
                saved
            }
            try {
                if (!mark(RecordingState.PENDING)) {
                    throw TranscriptionException("无法更新录音记录，请检查可用空间后重试")
                }
                val owner = coroutineContext[Job]
                val text = withContext(Dispatchers.IO) {
                    val transcriber = TranscriberFactory.create(cfg, owner = owner)
                    transcriber.transcribe(
                        TranscriptionRequest(
                            audioFile = audioFile,
                            mode = cfg.mode,
                            systemPrompt = cfg.systemPrompt,
                            verbatimPrompt = cfg.verbatimPrompt,
                            customVocabulary = cfg.customVocabulary,
                            contextText = if (cfg.contextEnabled) contextText else "",
                            alwaysPolishWithContext = cfg.alwaysPolishWithContext,
                            progress = { index, total ->
                                owner?.ensureActive()
                                if (revision != settingsRepo?.destinationRevision) {
                                    throw TranscriptionException("供应商已更改，分段上传已停止，请确认后重试")
                                }
                                mainHandler.post {
                                    if (owner?.isActive == true && deliveryJob === owner) {
                                        _lastStatusNote.value = "正在转写第 $index / $total 段"
                                        if (!historyOnly) ov.updateTranscriptionProgress(index, total)
                                    }
                                }
                            },
                        )
                    )
                }

                ensureActive()
                if (settingsRepo?.current?.masterEnabled != true) return@launch
                if (text.isBlank()) {
                    mark(RecordingState.EMPTY, "未识别出文字，请试听录音并检查麦克风")
                    _lastStatusNote.value = "没有识别到文字，原音已保留"
                    if (historyOnly) return@launch
                    if (shouldStayIdleAfterAction(cfg)) {
                        ov.showIdleNear(lastAnchorBounds, lastImeBounds, forceFromActive = true)
                        ensureIdleWatchdogStarted()
                    } else {
                        hideOverlayImmediate("空白语音收起")
                    }
                    return@launch
                }

                // 先落盘保存到本地防丢失历史记录，再纯光标插入目标框（绝不丢稿）
                val backedUp = withContext(Dispatchers.IO) { TranscriptionHistory.record(ctx, text) }
                completed = true
                ensureActive()
                if (settingsRepo?.current?.masterEnabled != true) return@launch
                if (historyOnly) {
                    val copied = copyToClipboard(ctx, text)
                    val detail = when {
                        !backedUp -> "文字备份未能存盘，请在关闭应用前复制"
                        !copied -> "复制失败，请从转写备份复制"
                        else -> ""
                    }
                    if (detail.isEmpty() && mark(RecordingState.SUCCESS)) {
                        _lastStatusNote.value = "已复制到剪贴板（${text.length} 字）"
                        _deletePrompt.value = recordings.clips.value.firstOrNull {
                            it.file == audioFile && it.state == RecordingState.SUCCESS && it.matches()
                        }
                    } else {
                        val note = detail.ifEmpty { "已复制，录音状态未能保存" }
                        mark(RecordingState.PENDING, note)
                        _lastStatusNote.value = "$note · 原音已保留"
                        Toast.makeText(ctx, _lastStatusNote.value, Toast.LENGTH_LONG).show()
                    }
                    return@launch
                }
                if (backedUp) mark(RecordingState.SUCCESS)
                else mark(RecordingState.FAILED, "文字备份未存盘，请在关闭应用前复制")
                ensureActive()
                if (settingsRepo?.current?.masterEnabled != true) return@launch

                val expectedPkg = snapshot?.packageName.orEmpty()
                val insertResult = VoiceTypeAccessibilityService.injectTextIfPossible(text, snapshot)
                ensureActive()
                if (settingsRepo?.current?.masterEnabled != true) return@launch
                val settings = settingsRepo?.current
                if (settings?.contextEnabled == true && settings.sameDestination(cfg) && snapshot?.blockedByPrivacy == false &&
                    expectedPkg.isNotBlank() && cfg.privacyBlacklist == settings.privacyBlacklist &&
                    cfg.contextMaxChars == settings.contextMaxChars && insertResult == InsertResult.INSERTED) {
                    sessionMemory.record(expectedPkg, text)
                }
                val result = when (insertResult) {
                    InsertResult.INSERTED -> "已输入"
                    InsertResult.COPIED -> "已复制，可粘贴"
                    InsertResult.CLIP_CHANGED -> "已存入转写备份"
                    InsertResult.TARGET_CHANGED -> "输入框已切换，已备份"
                    InsertResult.WRONG_APP, InsertResult.NEEDS_COPY ->
                        if (!copyToClipboard(ctx, text)) "已存入转写备份"
                        else if (insertResult == InsertResult.WRONG_APP) "已切应用，文本已复制"
                        else "已复制，可粘贴"
                }
                val msg = "$result（${text.length} 字）"
                _lastStatusNote.value = msg
                AppDiagnostics.log(msg)
                ov.showSuccess(result) {
                    val stay = shouldStayIdleAfterAction(settingsRepo?.current ?: cfg)
                    if (stay) ensureIdleWatchdogStarted()
                    stay
                }
            } catch (e: CancellationException) {
                if (historyOnly) _lastStatusNote.value = "已取消重新转写，原音仍保留"
                throw e
            } catch (e: TranscriptionException) {
                ensureActive()
                Log.e(TAG, "转写失败: ${e.message}")
                if (!completed) mark(RecordingState.FAILED, e.message.orEmpty())
                _lastStatusNote.value = "转写失败，原音已保留 · ${e.message}"
                AppDiagnostics.log(_lastStatusNote.value)
                Toast.makeText(ctx, e.message, Toast.LENGTH_LONG).show()
                if (!historyOnly) ov.showError("转写失败", canRetry = true) {
                    val stay = shouldStayIdleAfterAction(settingsRepo?.current ?: cfg)
                    if (stay) ensureIdleWatchdogStarted()
                    stay
                }
            } catch (t: Throwable) {
                ensureActive()
                Log.e(TAG, "转写异常: ${t.javaClass.simpleName}")
                val detail = if (completed) "文字输入失败，请从转写备份复制" else networkHint(t)
                if (!completed) mark(RecordingState.FAILED, detail)
                _lastStatusNote.value = "$detail · 原音已保留"
                AppDiagnostics.logError("transcribeThrowable", t)
                Toast.makeText(ctx, _lastStatusNote.value, Toast.LENGTH_LONG).show()
                if (!historyOnly) ov.showError(if (completed) "请从备份复制" else "请求失败", canRetry = !completed) {
                    val stay = shouldStayIdleAfterAction(settingsRepo?.current ?: cfg)
                    if (stay) ensureIdleWatchdogStarted()
                    stay
                }
            } finally {
                deliveryJob = null
                if (historyOnly) {
                    _replaying.value = false
                    onAccessibilityHostAvailable()
                    VoiceTypeAccessibilityService.refreshInput()
                }
            }
        }
        deliveryJob = job
        job.start()
    }

    private fun copyToClipboard(ctx: Context, text: String): Boolean {
        return try {
            val cm = ctx.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
            cm.setPrimaryClip(ClipData.newPlainText("VoiceType", text))
            true
        } catch (_: Throwable) {
            false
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
