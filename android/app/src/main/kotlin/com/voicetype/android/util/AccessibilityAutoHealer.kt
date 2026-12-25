package com.voicetype.android.util

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.database.ContentObserver
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.voicetype.android.MainActivity
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.service.VoiceTypeAccessibilityService

/**
 * 统一常驻通知构建与（可选 ADB 授权后的）无障碍 0.1 秒自动自愈器。
 */
object AccessibilityAutoHealer {
    const val CHANNEL_ID = "voicetype_keep_alive_low_v2"
    const val NOTIFICATION_ID = 1001
    const val DEFAULT_IDLE_TEXT = "语音输入常驻待命中（点进任意输入框即弹出）"

    @Volatile
    private var lastHealCheckMs: Long = 0L

    @Volatile
    private var observerRegistered: Boolean = false

    /** 注册系统无障碍数据库实时监听：一旦 VIVO 系统在后台偷关开关，50 毫秒内立即自动恢复！ */
    fun registerRealtimeGuard(context: Context) {
        if (observerRegistered) return
        synchronized(this) {
            if (observerRegistered) return
            val appCtx = context.applicationContext
            try {
                val uri = Settings.Secure.getUriFor(Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES)
                val handler = Handler(Looper.getMainLooper())
                appCtx.contentResolver.registerContentObserver(
                    uri,
                    false,
                    object : ContentObserver(handler) {
                        override fun onChange(selfChange: Boolean) {
                            super.onChange(selfChange)
                            handler.postDelayed({
                                ensureAccessibilityEnabledIfPermitted(appCtx, forceNow = true)
                            }, 120L)
                        }
                    },
                )
                observerRegistered = true
            } catch (_: Throwable) {
            }
        }
    }

    fun buildResidentNotification(context: Context, statusText: String = DEFAULT_IDLE_TEXT): Notification {
        val mgr = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        if (mgr.getNotificationChannel(CHANNEL_ID) == null) {
            mgr.createNotificationChannel(
                NotificationChannel(
                    CHANNEL_ID,
                    "VoiceType 后台防冻结常驻服务",
                    NotificationManager.IMPORTANCE_LOW,
                ).apply {
                    description = "参照李跳跳前台服务机制，维持可见低打扰常驻通知以防止 VIVO 杀后台"
                    setShowBadge(false)
                    enableVibration(false)
                    setSound(null, null)
                }
            )
        }

        val launchIntent = Intent(context, MainActivity::class.java).apply {
            flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP
        }
        val pi = PendingIntent.getActivity(
            context,
            0,
            launchIntent,
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
        )
        return NotificationCompat.Builder(context, CHANNEL_ID)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("VoiceType 语音输入常驻中")
            .setContentText(statusText)
            .setOngoing(true)
            .setSilent(true)
            .setCategory(NotificationCompat.CATEGORY_SERVICE)
            .setPriority(NotificationCompat.PRIORITY_LOW)
            .setForegroundServiceBehavior(NotificationCompat.FOREGROUND_SERVICE_IMMEDIATE)
            .setContentIntent(pi)
            .build()
    }

    fun hasWriteSecureSettings(context: Context): Boolean {
        return ContextCompat.checkSelfPermission(
            context,
            Manifest.permission.WRITE_SECURE_SETTINGS,
        ) == PackageManager.PERMISSION_GRANTED
    }

    /**
     * 若用户已通过电脑 ADB 一次性授予 WRITE_SECURE_SETTINGS（李跳跳/GKD 终极保活模式），
     * 一旦检测到 VIVO 系统偷偷关掉了无障碍开关，立即在 0.1 秒内自动把它重新写回开启状态！
     */
    fun ensureAccessibilityEnabledIfPermitted(context: Context, forceNow: Boolean = false): Boolean {
        if (!hasWriteSecureSettings(context)) return false
        val repo = SettingsRepository.getInstance(context)
        if (!repo.current.masterEnabled || !repo.current.autoReconnectAccessibility) {
            // 用户关闭了总开关或关闭了「无障碍被关闭后自动马上续上」开关，严格不自动重开
            return false
        }
        val now = System.currentTimeMillis()
        if (!forceNow && now - lastHealCheckMs < 8_000L) return false
        lastHealCheckMs = now

        val cr = context.contentResolver
        val comp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToString()
        val shortComp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToShortString()
        val currentCheck = try {
            Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
        } catch (_: Throwable) {
            ""
        }
        val alreadyListed = currentCheck.split(':').any {
            it.equals(comp, ignoreCase = true) || it.equals(shortComp, ignoreCase = true)
        }
        if (alreadyListed && VoiceTypeAccessibilityService.isConnected.value) return true

        return try {
            val cr = context.contentResolver
            val comp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToString()
            val shortComp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToShortString()
            val current = Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
            val items = current.split(':')
                .map { it.trim() }
                .filter { it.isNotEmpty() }
                .toMutableList()

            val exists = items.any { it.equals(comp, ignoreCase = true) || it.equals(shortComp, ignoreCase = true) }
            if (!exists) {
                items.add(comp)
                Settings.Secure.putString(
                    cr,
                    Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
                    items.joinToString(":"),
                )
            } else {
                // 若字符串里已有但 VIVO 冻结了绑定，通过先移除再写回触发 AccessibilityManagerService 强制重新 bind！
                val withoutSelf = items.filterNot {
                    it.equals(comp, ignoreCase = true) || it.equals(shortComp, ignoreCase = true)
                }
                Settings.Secure.putString(
                    cr,
                    Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
                    withoutSelf.joinToString(":"),
                )
                items.clear()
                items.addAll(withoutSelf)
                items.add(comp)
                Settings.Secure.putString(
                    cr,
                    Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
                    items.joinToString(":"),
                )
            }
            Settings.Secure.putString(cr, Settings.Secure.ACCESSIBILITY_ENABLED, "1")
            AppDiagnostics.log("已通过自愈权限自动恢复并重连无障碍服务")
            true
        } catch (t: Throwable) {
            AppDiagnostics.logError("autoHealA11y", t)
            false
        }
    }

    /** 当用户主动关闭首页「全局语音输入总开关」时，干净停用本应用无障碍服务（不影响李跳跳等其他服务）。 */
    fun disableAccessibilityCleanly(context: Context) {
        if (hasWriteSecureSettings(context)) {
            try {
                val cr = context.contentResolver
                val comp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToString()
                val shortComp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToShortString()
                val current = Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
                val remaining = current.split(':')
                    .map { it.trim() }
                    .filter {
                        it.isNotEmpty() &&
                            !it.equals(comp, ignoreCase = true) &&
                            !it.equals(shortComp, ignoreCase = true)
                    }
                Settings.Secure.putString(
                    cr,
                    Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
                    remaining.joinToString(":"),
                )
            } catch (_: Throwable) {
            }
        }
        VoiceTypeAccessibilityService.requestDisableSelf()
        AppDiagnostics.log("已按用户总开关指令停用无障碍与后台自愈")
    }
}
