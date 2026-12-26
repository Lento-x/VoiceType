package com.voicetype.android.service

import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.service.notification.NotificationListenerService
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.util.AccessibilityAutoHealer
import com.voicetype.android.util.AppDiagnostics
import com.voicetype.android.util.PermissionHelper

/** 手机重启后自动初始化核心引擎、重绑协同保活通道并（在已授自愈权限时）自动恢复无障碍。 */
class BootCompletedReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context?, intent: Intent?) {
        if (intent?.action != Intent.ACTION_BOOT_COMPLETED &&
            intent?.action != "android.intent.action.QUICKBOOT_POWERON") return
        val ctx = context?.applicationContext ?: return
        try {
            if (!SettingsRepository.getInstance(ctx).current.masterEnabled) return
            VoiceTypeEngine.init(ctx)
            if (PermissionHelper.isNotificationListenerEnabled(ctx)) {
                try {
                    NotificationListenerService.requestRebind(
                        ComponentName(ctx, VoiceTypeNotificationKeepAliveService::class.java)
                    )
                } catch (_: Throwable) {
                }
            }
            AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(ctx, forceNow = true)
            AppDiagnostics.log("收到开机广播，已完成引擎唤醒自检")
        } catch (_: Throwable) {
        }
    }
}
