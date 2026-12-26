package com.voicetype.android.service

import android.Manifest
import android.app.AlarmManager
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder
import android.os.SystemClock
import androidx.core.content.ContextCompat
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.util.AccessibilityAutoHealer
import com.voicetype.android.util.AppDiagnostics
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 极简静默前台常驻保活服务（specialUse | microphone）：
 * - 由可见的 Activity 请求启动或升级。系统重新投递服务时再次核对用户总开关。
 * - Android 14 及以上优先使用 SPECIAL_USE | MICROPHONE，未授权或系统拒绝拾音时回退至 SPECIAL_USE。
 * - 录音开始和结束只更新现有通知，避免从后台重新请求麦克风前台服务。
 */
class VoiceRecordingService : Service() {

    override fun onCreate() {
        super.onCreate()
        VoiceTypeEngine.init(applicationContext)
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        // 旧的 START_STICKY 或划卡重启闹钟可能在用户关掉总开关后才送达。
        if (intent?.action == ACTION_STOP_ALL || !SettingsRepository.getInstance(this).current.masterEnabled) {
            isRunningFlag.set(false)
            micTypeActiveFlag.set(false)
            try {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } catch (_: Throwable) {
            }
            stopSelf()
            return START_NOT_STICKY
        }

        val text = if (isRunningFlag.get()) statusText else intent?.getStringExtra(EXTRA_STATUS_TEXT) ?: DEFAULT_IDLE_TEXT
        val hasMicPerm = ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED
        try {
            val notification = AccessibilityAutoHealer.buildResidentNotification(this, text)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
                if (hasMicPerm) {
                    try {
                        startForeground(
                            AccessibilityAutoHealer.NOTIFICATION_ID,
                            notification,
                            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE or
                                ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE,
                        )
                        micTypeActiveFlag.set(true)
                    } catch (se: SecurityException) {
                        AppDiagnostics.log("系统暂不允许后台拾音，已保留常驻通知")
                        startForeground(
                            AccessibilityAutoHealer.NOTIFICATION_ID,
                            notification,
                            ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
                        )
                        micTypeActiveFlag.set(false)
                    }
                } else {
                    startForeground(
                        AccessibilityAutoHealer.NOTIFICATION_ID,
                        notification,
                        ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE,
                    )
                    micTypeActiveFlag.set(false)
                }
            } else if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R && hasMicPerm) {
                startForeground(
                    AccessibilityAutoHealer.NOTIFICATION_ID,
                    notification,
                    ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE,
                )
                micTypeActiveFlag.set(true)
            } else {
                startForeground(AccessibilityAutoHealer.NOTIFICATION_ID, notification)
                micTypeActiveFlag.set(hasMicPerm)
            }
            isRunningFlag.set(true)
            AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(applicationContext, forceNow = true)
        } catch (t: Throwable) {
            AppDiagnostics.logError("KeepAliveFGS", t)
            // 系统连 specialUse 都拒绝时不能留下尚未前台化的启动请求。
            if (!isRunningFlag.get()) {
                stopSelfResult(startId)
                return START_NOT_STICKY
            }
        }
        return START_STICKY
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // 当用户退回桌面或划掉任务卡片时，保持后台常驻引擎与无障碍探针不断连
        if (isRunningFlag.get() && SettingsRepository.getInstance(this).current.masterEnabled) {
            try {
                val restartIntent = Intent(applicationContext, VoiceRecordingService::class.java).apply {
                    action = ACTION_KEEP_ALIVE
                    putExtra(EXTRA_STATUS_TEXT, DEFAULT_IDLE_TEXT)
                }
                val pi = PendingIntent.getService(
                    applicationContext,
                    2001,
                    restartIntent,
                    PendingIntent.FLAG_ONE_SHOT or PendingIntent.FLAG_IMMUTABLE,
                )
                val am = getSystemService(Context.ALARM_SERVICE) as AlarmManager
                am.set(AlarmManager.ELAPSED_REALTIME, SystemClock.elapsedRealtime() + 900L, pi)
            } catch (_: Throwable) {
            }
        }
        super.onTaskRemoved(rootIntent)
    }

    override fun onDestroy() {
        isRunningFlag.set(false)
        micTypeActiveFlag.set(false)
        super.onDestroy()
    }

    companion object {
        private const val ACTION_KEEP_ALIVE = "com.voicetype.android.action.KEEP_ALIVE"
        private const val ACTION_STOP_ALL = "com.voicetype.android.action.STOP_ALL"
        private const val EXTRA_STATUS_TEXT = "status_text"
        private const val DEFAULT_IDLE_TEXT = AccessibilityAutoHealer.DEFAULT_IDLE_TEXT
        @Volatile var statusText: String = DEFAULT_IDLE_TEXT
            private set

        private val isRunningFlag = AtomicBoolean(false)
        private val micTypeActiveFlag = AtomicBoolean(false)

        /** 仅从前台 Activity 调用启动或升级常驻保活，绝不在后台调用 startForegroundService。 */
        fun startKeepAliveFromForeground(context: Context) {
            if (!SettingsRepository.getInstance(context).current.masterEnabled) return
            val hasMic = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
            if (isRunningFlag.get() && (!hasMic || micTypeActiveFlag.get())) return
            val intent = Intent(context.applicationContext, VoiceRecordingService::class.java).apply {
                action = ACTION_KEEP_ALIVE
                putExtra(EXTRA_STATUS_TEXT, DEFAULT_IDLE_TEXT)
            }
            try {
                ContextCompat.startForegroundService(context.applicationContext, intent)
                AppDiagnostics.log(if (hasMic) "已请求常驻和后台拾音服务" else "已请求常驻服务")
            } catch (t: Throwable) {
                AppDiagnostics.logError("startKeepAliveFromForeground", t)
            }
        }

        /** 仅更新已有通知文案（绝不调用 startForegroundService，彻底避免后台异常崩溃）。 */
        fun updateNotificationIfRunning(
            context: Context,
            statusText: String = AccessibilityAutoHealer.DEFAULT_IDLE_TEXT,
        ) {
            if (!SettingsRepository.getInstance(context).current.masterEnabled) return
            this.statusText = statusText
            if (!isRunningFlag.get() && !VoiceTypeAccessibilityService.isConnected.value) return
            try {
                val mgr = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                val notification = AccessibilityAutoHealer.buildResidentNotification(context, statusText)
                mgr.notify(AccessibilityAutoHealer.NOTIFICATION_ID, notification)
            } catch (_: Throwable) {
            }
        }

        fun stopAll(context: Context) {
            statusText = DEFAULT_IDLE_TEXT
            isRunningFlag.set(false)
            micTypeActiveFlag.set(false)
            try {
                context.stopService(Intent(context.applicationContext, VoiceRecordingService::class.java))
            } catch (_: Throwable) {
            }
        }
    }
}
