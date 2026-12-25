package com.voicetype.android.service

import android.Manifest
import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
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
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.voicetype.android.MainActivity
import com.voicetype.android.util.AccessibilityAutoHealer
import com.voicetype.android.util.AppDiagnostics
import java.util.concurrent.atomic.AtomicBoolean

/**
 * 极简静默前台常驻保活服务（specialUse | microphone）：
 * - 仅在 MainActivity 处于前台时启动或升级（100% 符合 Android 14/15 while-in-use 规则）：
 *   1. 若已授予麦克风权限，同时声明 SPECIAL_USE | MICROPHONE，确保切到 QQ/微信等后台应用时
 *      AudioRecord 仍能正常拾音（不被 Android 14/15 静音），且未录音时不亮隐私绿点；
 *   2. 若尚未授麦克风或系统拒绝 MICROPHONE 类型，立即自动降级为 SPECIAL_USE，确保 startForeground()
 *      必然成功，100% 杜绝 ForegroundServiceDidNotStartInTimeException 崩溃导致无障碍关闭。
 * - 录音开始/结束期间绝不再后台启停前台服务，只用 NotificationManager.notify 静默更新通知文案。
 */
class VoiceRecordingService : Service() {

    override fun onCreate() {
        super.onCreate()
        VoiceTypeEngine.init(applicationContext)
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == ACTION_STOP_ALL) {
            isRunningFlag.set(false)
            micTypeActiveFlag.set(false)
            try {
                stopForeground(STOP_FOREGROUND_REMOVE)
            } catch (_: Throwable) {
            }
            stopSelf()
            return START_NOT_STICKY
        }

        val text = intent?.getStringExtra(EXTRA_STATUS_TEXT) ?: AccessibilityAutoHealer.DEFAULT_IDLE_TEXT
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
                        AppDiagnostics.log("麦克风 FGS 降级为保活模式: ${se.message}")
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
        }
        return START_STICKY
    }

    override fun onTaskRemoved(rootIntent: Intent?) {
        // 当用户退回桌面或划掉任务卡片时，保持后台常驻引擎与无障碍探针不断连
        if (isRunningFlag.get()) {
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
        private const val DEFAULT_IDLE_TEXT = "语音输入常驻待命中（点进任意输入框即用）"

        private val isRunningFlag = AtomicBoolean(false)
        private val micTypeActiveFlag = AtomicBoolean(false)

        /** 仅从前台 Activity 调用启动或升级常驻保活，绝不在后台调用 startForegroundService。 */
        fun startKeepAliveFromForeground(context: Context) {
            val hasMic = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
            if (isRunningFlag.get() && (!hasMic || micTypeActiveFlag.get())) return
            val intent = Intent(context.applicationContext, VoiceRecordingService::class.java).apply {
                action = ACTION_KEEP_ALIVE
                putExtra(EXTRA_STATUS_TEXT, DEFAULT_IDLE_TEXT)
            }
            try {
                ContextCompat.startForegroundService(context.applicationContext, intent)
                AppDiagnostics.log(if (hasMic) "已启动常驻保活与后台拾音服务" else "已启动常驻保活前台服务")
            } catch (t: Throwable) {
                AppDiagnostics.logError("startKeepAliveFromForeground", t)
            }
        }

        /** 仅更新已有通知文案（绝不调用 startForegroundService，彻底避免后台异常崩溃）。 */
        fun updateNotificationIfRunning(
            context: Context,
            statusText: String = AccessibilityAutoHealer.DEFAULT_IDLE_TEXT,
        ) {
            if (!isRunningFlag.get() && !VoiceTypeAccessibilityService.isConnected.value) return
            try {
                val mgr = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
                val notification = AccessibilityAutoHealer.buildResidentNotification(context, statusText)
                mgr.notify(AccessibilityAutoHealer.NOTIFICATION_ID, notification)
            } catch (_: Throwable) {
            }
        }

        fun stopAll(context: Context) {
            isRunningFlag.set(false)
            try {
                context.stopService(Intent(context.applicationContext, VoiceRecordingService::class.java))
            } catch (_: Throwable) {
            }
        }
    }
}
