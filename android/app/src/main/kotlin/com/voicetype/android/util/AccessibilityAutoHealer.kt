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
import android.os.SystemClock
import android.provider.Settings
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import com.voicetype.android.MainActivity
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.service.VoiceTypeAccessibilityService

/** 系统可能保存全名或简写。只移除自己的条目，保留其它服务的顺序和原始写法。 */
internal class EnabledServices(raw: String, private val fullName: String, shortName: String) {
    private val entries = raw.split(':').map { it.trim() }.filter { it.isNotEmpty() }
    val others = entries.filterNot { it.equals(fullName, true) || it.equals(shortName, true) }
    val containsSelf = entries.size != others.size
    fun value(enabled: Boolean) = (if (enabled) others + fullName else others).joinToString(":")
}

/** 统一常驻通知与用户授权后的无障碍自动恢复。 */
object AccessibilityAutoHealer {
    const val CHANNEL_ID = "voicetype_keep_alive_low_v2"
    const val NOTIFICATION_ID = 1001
    const val DEFAULT_IDLE_TEXT = "语音输入常驻待命中（点进任意输入框即弹出）"

    @Volatile
    private var lastHealCheckMs: Long = 0L

    @Volatile
    private var lastHealWriteMs: Long = 0L

    @Volatile
    private var observerRegistered: Boolean = false

    private const val WRITE_COOLDOWN_MS = 2_500L
    private const val BIND_GRACE_MS = 4_000L
    private val handler by lazy { Handler(Looper.getMainLooper()) }
    private var deferredHeal: Runnable? = null
    private var bindingCheck: Runnable? = null

    /** 系统无障碍列表变化时重新核对用户开关和授权，合并同一轮设置变动。 */
    fun registerRealtimeGuard(context: Context) {
        if (observerRegistered) return
        synchronized(this) {
            if (observerRegistered) return
            val appCtx = context.applicationContext
            try {
                val uri = Settings.Secure.getUriFor(Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES)
                val check = Runnable { ensureAccessibilityEnabledIfPermitted(appCtx, forceNow = true) }
                appCtx.contentResolver.registerContentObserver(
                    uri,
                    false,
                    object : ContentObserver(handler) {
                        override fun onChange(selfChange: Boolean) {
                            super.onChange(selfChange)
                            if (selfChange) return
                            handler.removeCallbacks(check)
                            handler.postDelayed(check, 150L)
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
                    description = "显示语音输入状态，帮助服务在后台保持连接"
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

    /** ADB 授权、总开关、恢复偏好均允许时才修复。冷却内再次掉线最多合并为一次检查。 */
    fun ensureAccessibilityEnabledIfPermitted(context: Context, forceNow: Boolean = false): Boolean =
        checkConnection(context, forceNow, allowRebind = false)

    @Synchronized
    private fun checkConnection(context: Context, forceNow: Boolean, allowRebind: Boolean): Boolean {
        if (!hasWriteSecureSettings(context)) return false
        val repo = SettingsRepository.getInstance(context)
        if (!repo.current.masterEnabled || !repo.current.autoReconnectAccessibility) {
            // 用户关闭了总开关或关闭了「无障碍被关闭后自动马上续上」开关，严格不自动重开
            return false
        }
        val now = SystemClock.elapsedRealtime()
        if (!forceNow && lastHealCheckMs > 0 && now - lastHealCheckMs < 8_000L) return false
        lastHealCheckMs = now

        val cr = context.contentResolver
        val comp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToString()
        val shortComp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToShortString()
        val current = try {
            Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
        } catch (e: Exception) {
            // 读取失败不等于系统里没有别的服务。此时不能用空列表覆盖用户设置。
            AppDiagnostics.logError("readAccessibilityServices", e)
            return false
        }
        val entries = EnabledServices(current, comp, shortComp)
        if (entries.containsSelf && VoiceTypeAccessibilityService.isConnected.value) return true
        if (entries.containsSelf && lastHealWriteMs > 0 && now - lastHealWriteMs < WRITE_COOLDOWN_MS) {
            return false // 自己重绑产生的设置通知，不继续排队触发下一轮重绑
        }
        // 冷启动或覆盖升级时，系统可能已在绑定。此时立即摘除、写回会产生没有事件的空连接。
        // 只给已勾选但未连接的情况一次宽限。条目消失仍由 150 ms 观察器及时恢复。
        if (entries.containsSelf && !allowRebind) {
            if (bindingCheck == null) {
                val app = context.applicationContext
                val check = Runnable {
                    bindingCheck = null
                    checkConnection(app, forceNow = true, allowRebind = true)
                }
                bindingCheck = check
                handler.postDelayed(check, BIND_GRACE_MS)
            }
            return false
        }
        val remaining = WRITE_COOLDOWN_MS - (now - lastHealWriteMs)
        if (lastHealWriteMs > 0 && remaining > 0) {
            // 不为自己触发的重绑通知反复写系统设置。只有条目确实消失时才补查。
            if (forceNow && !entries.containsSelf && deferredHeal == null) {
                val app = context.applicationContext
                val retry = Runnable {
                    deferredHeal = null
                    ensureAccessibilityEnabledIfPermitted(app, forceNow = true)
                }
                deferredHeal = retry
                handler.postDelayed(retry, remaining + 20L)
            }
            return false
        }

        return try {
            lastHealWriteMs = now
            val key = Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES
            // 已勾选但被 OEM 冻结时，保留原有的先移除自身再写回策略，触发系统重新绑定。
            if (entries.containsSelf) {
                check(Settings.Secure.putString(cr, key, entries.value(enabled = false)))
            }
            check(Settings.Secure.putString(cr, key, entries.value(enabled = true)))
            check(Settings.Secure.putString(cr, Settings.Secure.ACCESSIBILITY_ENABLED, "1"))
            AppDiagnostics.log("已请求系统重新连接无障碍服务")
            true
        } catch (t: Throwable) {
            AppDiagnostics.logError("autoHealA11y", t)
            false
        }
    }

    /** 当用户主动关闭首页「全局语音输入总开关」时，干净停用本应用无障碍服务（不影响李跳跳等其他服务）。 */
    @Synchronized
    fun disableAccessibilityCleanly(context: Context) {
        bindingCheck?.let { handler.removeCallbacks(it) }
        bindingCheck = null
        deferredHeal?.let { handler.removeCallbacks(it) }
        deferredHeal = null
        if (hasWriteSecureSettings(context)) {
            try {
                val cr = context.contentResolver
                val comp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToString()
                val shortComp = ComponentName(context, VoiceTypeAccessibilityService::class.java).flattenToShortString()
                val current = Settings.Secure.getString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES).orEmpty()
                val entries = EnabledServices(current, comp, shortComp)
                if (entries.containsSelf) {
                    check(Settings.Secure.putString(cr, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES, entries.value(false)))
                }
            } catch (t: Throwable) {
                AppDiagnostics.logError("disableAccessibility", t)
            }
        }
        VoiceTypeAccessibilityService.requestDisableSelf()
        AppDiagnostics.log("已按用户总开关指令停用无障碍与后台自愈")
    }
}
