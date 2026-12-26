package com.voicetype.android.service

import android.content.ComponentName
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import com.voicetype.android.data.SettingsRepository
import com.voicetype.android.util.AccessibilityAutoHealer
import com.voicetype.android.util.AppDiagnostics
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * 双系统级 Binder 协同保活服务（参照李跳跳进阶 / GKD 防冻结架构）：
 * - 绝不读取或上传任何通知文字与隐私内容（onNotificationPosted 仅做心跳自检）；
 * - 核心作用是由系统 NotificationManagerService 维持第二条 system_server 常驻连接，并支持官方
 *   requestRebind() 自动重绑，阻止 VIVO OriginOS 将进程打入墓碑冻结导致无障碍掉线。
 */
class VoiceTypeNotificationKeepAliveService : NotificationListenerService() {

    override fun onCreate() {
        super.onCreate()
        VoiceTypeEngine.init(applicationContext)
    }

    override fun onListenerConnected() {
        super.onListenerConnected()
        _isConnected.value = true
        VoiceTypeEngine.init(applicationContext)
        AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(applicationContext, forceNow = true)
        AppDiagnostics.log("双服务协同保活（通知监听通道）已连接")
    }

    override fun onNotificationPosted(sbn: StatusBarNotification?) {
        // 不读取任何通知内容，仅借系统回调保持进程解冻并按需自愈无障碍
        AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(applicationContext, forceNow = false)
    }

    override fun onNotificationRemoved(sbn: StatusBarNotification?) {
        AccessibilityAutoHealer.ensureAccessibilityEnabledIfPermitted(applicationContext, forceNow = false)
    }

    override fun onListenerDisconnected() {
        _isConnected.value = false
        try {
            if (SettingsRepository.getInstance(this).current.masterEnabled) {
                requestRebind(ComponentName(applicationContext, VoiceTypeNotificationKeepAliveService::class.java))
            }
        } catch (_: Throwable) {
        }
        super.onListenerDisconnected()
    }

    companion object {
        private val _isConnected = MutableStateFlow(false)
        val isConnected: StateFlow<Boolean> = _isConnected.asStateFlow()
    }
}
