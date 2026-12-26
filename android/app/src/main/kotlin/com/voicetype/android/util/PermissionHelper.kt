package com.voicetype.android.util

import android.Manifest
import android.annotation.SuppressLint
import android.app.ActivityManager
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import android.os.PowerManager
import android.provider.Settings
import android.view.accessibility.AccessibilityManager
import androidx.core.content.ContextCompat
import androidx.core.net.toUri
import com.voicetype.android.service.VoiceTypeAccessibilityService
import com.voicetype.android.service.VoiceTypeNotificationKeepAliveService

data class PermissionSnapshot(
    val recordAudio: Boolean,
    val accessibilityEnabled: Boolean,
    val accessibilityServiceBound: Boolean = false,
    val overlayAllowed: Boolean,
    val notificationsAllowed: Boolean,
    val batteryOptimizationIgnored: Boolean,
    val isVivoDevice: Boolean,
    val accessibilityShortcutEnabled: Boolean = false,
    val notificationListenerEnabled: Boolean = false,
    val autoHealAuthorized: Boolean = false,
) {
    val coreRequiredGranted: Boolean
        get() = recordAudio && accessibilityEnabled && overlayAllowed && notificationsAllowed && batteryOptimizationIgnored

    /** 系统设置里其实已勾选无障碍，但后台进程刚从 VIVO 冻结/查杀中苏醒，正等待系统重新绑定服务。 */
    val isWakingFromFreeze: Boolean
        get() = accessibilityEnabled && !accessibilityServiceBound

    val grantedCount: Int
        get() = listOf(
            recordAudio,
            accessibilityEnabled,
            overlayAllowed,
            notificationsAllowed,
            batteryOptimizationIgnored,
        ).count { it }

    val totalCount: Int
        get() = 5
}

object PermissionHelper {

    fun isVivoDevice(): Boolean {
        val m = Build.MANUFACTURER.orEmpty().lowercase()
        val b = Build.BRAND.orEmpty().lowercase()
        return m.contains("vivo") || b.contains("vivo") || b.contains("iqoo") || m.contains("bbk")
    }

    fun isTabletDevice(context: Context): Boolean {
        return context.resources.configuration.smallestScreenWidthDp >= 600
    }

    fun inspect(context: Context): PermissionSnapshot {
        val hasMic = ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
            PackageManager.PERMISSION_GRANTED

        val notificationManager = context.getSystemService(NotificationManager::class.java)
        val canPost = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            ContextCompat.checkSelfPermission(context, Manifest.permission.POST_NOTIFICATIONS) ==
                PackageManager.PERMISSION_GRANTED
        } else {
            true
        }

        val hasNotif = canPost && notificationManager.areNotificationsEnabled() &&
            notificationManager.getNotificationChannel(AccessibilityAutoHealer.CHANNEL_ID)?.importance !=
            NotificationManager.IMPORTANCE_NONE
        val hasOverlay = Settings.canDrawOverlays(context)
        val a11yBound = VoiceTypeAccessibilityService.isConnected.value
        val hasA11y = isAccessibilityServiceEnabled(context)
        val hasA11yShortcut = isAccessibilityShortcutEnabled(context)
        val hasNotifListener = isNotificationListenerEnabled(context)
        val hasAutoHeal = AccessibilityAutoHealer.hasWriteSecureSettings(context)

        val pm = context.getSystemService(Context.POWER_SERVICE) as PowerManager
        val batteryIgnored = pm.isIgnoringBatteryOptimizations(context.packageName)

        return PermissionSnapshot(
            recordAudio = hasMic,
            accessibilityEnabled = hasA11y,
            accessibilityServiceBound = a11yBound,
            overlayAllowed = hasOverlay,
            notificationsAllowed = hasNotif,
            batteryOptimizationIgnored = batteryIgnored,
            isVivoDevice = isVivoDevice(),
            accessibilityShortcutEnabled = hasA11yShortcut,
            notificationListenerEnabled = hasNotifListener,
            autoHealAuthorized = hasAutoHeal,
        )
    }

    /** 检测「通知使用权」双服务协同保活通道是否已开启。 */
    fun isNotificationListenerEnabled(context: Context): Boolean {
        if (VoiceTypeNotificationKeepAliveService.isConnected.value) return true
        return try {
            val raw = Settings.Secure.getString(
                context.contentResolver,
                "enabled_notification_listeners",
            ).orEmpty()
            raw.contains(context.packageName, ignoreCase = true)
        } catch (_: Exception) {
            false
        }
    }

    fun openNotificationListenerSettings(context: Context) {
        if (!safeStart(context, Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))) {
            openAppDetailsSettings(context)
        }
    }

    /** 李跳跳「哆啦百宝袋 → 隐藏后台」同款机制：将主界面从最近任务卡片中隐身，防一键清理 ✕ 误杀。 */
    fun applyExcludeFromRecents(context: Context, hideFromRecents: Boolean) {
        try {
            val am = context.getSystemService(Context.ACTIVITY_SERVICE) as ActivityManager
            am.appTasks?.forEach { task ->
                task.setExcludeFromRecents(hideFromRecents)
            }
        } catch (_: Throwable) {
        }
    }

    /**
     * 检测用户是否误开了系统的「无障碍快捷方式 / 无障碍悬浮按钮」：
     * 一旦开启，Android/VIVO 会在桌面常驻一个系统快捷悬浮圆球，点击或长按该圆球会直接关闭无障碍服务本身。
     */
    fun isAccessibilityShortcutEnabled(context: Context): Boolean {
        val pkg = context.packageName
        val keys = listOf(
            "accessibility_button_targets",
            "accessibility_shortcut_target_service",
            "accessibility_direct_access_target_service",
        )
        for (key in keys) {
            try {
                val raw = Settings.Secure.getString(context.contentResolver, key).orEmpty()
                if (raw.contains(pkg, ignoreCase = true)) {
                    return true
                }
            } catch (_: Exception) {
            }
        }
        return false
    }

    /** 获取系统桌面 Launcher 包名集合，回到桌面时悬浮窗必须立即隐藏。 */
    fun getLauncherPackages(context: Context): Set<String> {
        val set = mutableSetOf(
            "com.bbk.launcher2",
            "com.vivo.pad.launcher",
            "com.vivo.hiboard",
            "com.android.launcher",
            "com.android.launcher3",
            "com.google.android.apps.nexuslauncher",
        )
        try {
            val intent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
            val list = context.packageManager.queryIntentActivities(intent, 0)
            for (ri in list) {
                val pkg = ri.activityInfo?.packageName
                if (!pkg.isNullOrBlank()) {
                    set.add(pkg)
                }
            }
        } catch (_: Exception) {
        }
        return set
    }

    fun isAccessibilityServiceEnabled(context: Context): Boolean {
        if (VoiceTypeAccessibilityService.isConnected.value) return true

        val expectedComponent = ComponentName(context, VoiceTypeAccessibilityService::class.java)
        val expectedFull = expectedComponent.flattenToString()
        val expectedShort = expectedComponent.flattenToShortString()

        // 方式 1：系统安全设置字符串检查
        try {
            val enabledServices = Settings.Secure.getString(
                context.contentResolver,
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
            ).orEmpty()
            if (enabledServices.split(':').any { entry ->
                    entry.equals(expectedFull, ignoreCase = true) ||
                        entry.equals(expectedShort, ignoreCase = true)
                }
            ) {
                return true
            }
        } catch (_: Exception) {
        }

        // 方式 2：AccessibilityManager 运行服务列表检查
        return try {
            val am = context.getSystemService(Context.ACCESSIBILITY_SERVICE) as AccessibilityManager
            am.getEnabledAccessibilityServiceList(android.accessibilityservice.AccessibilityServiceInfo.FEEDBACK_ALL_MASK)
                .any { info ->
                    val si = info.resolveInfo?.serviceInfo
                    si != null &&
                        si.packageName == context.packageName &&
                        si.name == VoiceTypeAccessibilityService::class.java.name
                }
        } catch (_: Exception) {
            false
        }
    }

    fun openAccessibilitySettings(context: Context) {
        safeStart(context, Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
    }

    fun openAppDetailsSettings(context: Context) {
        val intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS).apply {
            data = "package:${context.packageName}".toUri()
        }
        safeStart(context, intent)
    }

    fun openOverlaySettings(context: Context) {
        val intent = Intent(
            Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
            "package:${context.packageName}".toUri(),
        )
        if (!safeStart(context, intent)) {
            openAppDetailsSettings(context)
        }
    }

    fun openNotificationSettings(context: Context) {
        val intent = Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).apply {
            putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
        }
        if (!safeStart(context, intent)) {
            openAppDetailsSettings(context)
        }
    }

    @SuppressLint("BatteryLife")
    fun requestIgnoreBatteryOptimizations(context: Context) {
        val direct = Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS).apply {
            data = "package:${context.packageName}".toUri()
        }
        if (!safeStart(context, direct)) {
            if (!safeStart(context, Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS))) {
                openAppDetailsSettings(context)
            }
        }
    }

    /** 直达 VIVO 专属「后台高耗电 / 耗电管理」白名单页（与安卓通用电池优化不是同一个列表！）。 */
    fun openVivoHighPowerSettings(context: Context) {
        val candidates = listOf(
            Intent().setComponent(
                ComponentName(
                    "com.vivo.abe",
                    "com.vivo.applicationbehaviorengine.ui.ExcessivePowerManagerActivity",
                )
            ),
            Intent().setComponent(
                ComponentName(
                    "com.iqoo.powersaving",
                    "com.iqoo.powersaving.PowerSavingManagerActivity",
                )
            ),
            Intent().setComponent(
                ComponentName(
                    "com.iqoo.secure",
                    "com.iqoo.secure.ui.phoneoptimize.AddWhiteListActivity",
                )
            ),
        )
        for (intent in candidates) {
            if (safeStart(context, intent)) return
        }
        // 新版 OriginOS 若限制外部直接打开 ABE，跳到本应用详情页（点“电量/电池”->“后台耗电管理”即可）
        openAppDetailsSettings(context)
    }

    /** 尝试直达 VIVO i管家「自启动 / 关联启动」权限页，不兼容机型自动回退到应用详情页。 */
    fun openVivoBackgroundSettings(context: Context) {
        val candidates = listOf(
            Intent().setComponent(
                ComponentName(
                    "com.vivo.permissionmanager",
                    "com.vivo.permissionmanager.activity.BgStartUpManagerActivity",
                )
            ),
            Intent().setComponent(
                ComponentName(
                    "com.iqoo.secure",
                    "com.iqoo.secure.ui.phoneoptimize.BgStartUpManager",
                )
            ),
            Intent().setComponent(
                ComponentName(
                    "com.iqoo.secure",
                    "com.iqoo.secure.ui.phoneoptimize.AddWhiteListActivity",
                )
            ),
        )
        for (intent in candidates) {
            if (safeStart(context, intent)) return
        }
        openAppDetailsSettings(context)
    }

    private fun safeStart(context: Context, intent: Intent): Boolean {
        return try {
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            context.startActivity(intent)
            true
        } catch (_: Exception) {
            false
        }
    }
}
