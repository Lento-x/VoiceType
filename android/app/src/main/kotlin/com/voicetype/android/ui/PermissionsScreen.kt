package com.voicetype.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.dp
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.util.PermissionSnapshot

@Composable
internal fun PermissionsScreen(
    broad: Boolean,
    cfg: VoiceTypeConfig,
    p: PermissionSnapshot,
    perform: (SystemAction) -> Unit,
    reconnect: (Boolean) -> Unit,
    goHome: () -> Unit,
    hideRecents: (Boolean) -> Unit,
    confirmStep: (Int) -> Unit,
) {
    var restricted by rememberSaveable { mutableStateOf(false) }
    val vivo: @Composable () -> Unit = {
        VivoPanel(cfg, perform, confirmStep)
    }
    Page("权限与后台", broad, action = {
        IconButton(onClick = { perform(SystemAction.REFRESH) },
            modifier = Modifier.semantics { contentDescription = "刷新权限" }) {
            Mark(Glyph.Refresh, color = colors.onSurfaceVariant)
        }
    }, first = {
        if (!cfg.masterEnabled) {
            WarningPanel("全局语音输入已停用", "请先在首页打开总开关，再启用无障碍服务。", "前往首页", goHome)
        }
        Panel("系统权限", Glyph.Shield, action = {
            Text("${p.grantedCount} / ${p.totalCount}", color = colors.primary, style = type.labelLarge)
        }) {
            LinearProgressIndicator(
                progress = { p.grantedCount.toFloat() / p.totalCount },
                modifier = Modifier.fillMaxWidth().padding(vertical = 6.dp),
                trackColor = colors.outlineVariant, color = colors.primary,
            )
            Permission("麦克风", "按下语音球后录音，交给所选服务转写。", p.recordAudio) {
                perform(SystemAction.MIC)
            }
            Rule()
            Permission("无障碍服务", when {
                p.accessibilityServiceBound -> "已连接。可感知输入焦点并在光标处粘贴。"
                p.isWakingFromFreeze -> "系统开关已开，正在等待服务连接。"
                else -> "选择“VoiceType 输入框感知服务”。只开启服务，保留快捷方式为关闭状态。"
            }, p.accessibilityEnabled, if (p.isWakingFromFreeze) "待连接" else null) {
                perform(SystemAction.ACCESSIBILITY)
            }
            FoldingRow("无障碍开关变灰了？", restricted) { restricted = !restricted }
            if (restricted) {
                Column(Modifier.fillMaxWidth().background(colors.surfaceVariant, controlShape).padding(12.dp)) {
                    Hint("Android 13 及以上的侧载应用可能受限。确认安装包来源可信后，在应用详情的右上角菜单中选择“允许受限制的设置”，按系统提示验证，再返回无障碍设置。")
                    TextButton({ perform(SystemAction.DETAILS) }) { Text("1   打开应用详情") }
                    TextButton({ perform(SystemAction.ACCESSIBILITY) }) { Text("2   前往无障碍设置") }
                }
            }
            Rule()
            Permission("悬浮窗", "让语音球显示在输入框旁边。", p.overlayAllowed) { perform(SystemAction.OVERLAY) }
            Rule()
            Permission("常驻通知", "保留可见的后台状态通知，点通知可回到首页。", p.notificationsAllowed) {
                perform(SystemAction.NOTIFICATIONS)
            }
            Rule()
            Permission("电池优化白名单", "允许应用在后台继续运行。", p.batteryOptimizationIgnored) {
                perform(SystemAction.BATTERY)
            }
            TextButton({ perform(SystemAction.DETAILS) }) { Text("打开应用详情") }
        }
        if (broad && !p.isVivoDevice) {
            Panel("无障碍快捷方式", Glyph.Alert) {
                Hint("系统快捷按钮会切换服务，和 VoiceType 的麦克风不同。建议只保留服务开关。")
                TextButton({ perform(SystemAction.ACCESSIBILITY) }) { Text("检查无障碍设置") }
            }
        }
    }, second = {
        if (p.isVivoDevice) vivo()
        Panel("后台运行", Glyph.Sliders) {
            Toggle("隐藏最近任务卡片", cfg.hideFromRecents,
                "减少清理后台时的误关。可从应用图标或通知重新进入。", onChange = hideRecents)
            Rule()
            Permission("通知使用权", "可选。协助后台保持连接，VoiceType 不读取通知内容。",
                p.notificationListenerEnabled) { perform(SystemAction.LISTENER) }
            Rule()
            RecoveryToggle(cfg, p, reconnect)
            if (!p.autoHealAuthorized) {
                Hint("可选。电脑上的“一键开启VIVO无障碍永久自愈.bat”可为当前版本授权，也可先覆盖安装。脚本会申请修改系统安全设置等权限，使用前请核对设备和授权范围。",
                    Modifier.background(colors.surfaceVariant, controlShape).padding(12.dp))
            }
        }
        if (!p.isVivoDevice) vivo()
    })
}

@Composable
private fun Permission(
    title: String, desc: String, granted: Boolean, override: String? = null, action: () -> Unit,
) {
    val ok = granted && override == null
    DetailRow(
        Modifier.fillMaxWidth().clip(controlShape).clickable(role = Role.Button, onClick = action)
            .heightIn(min = 58.dp).padding(vertical = 11.dp),
        leading = {
            Box(
                Modifier.size(24.dp).background(if (ok) colors.primaryContainer else colors.tertiaryContainer, CircleShape),
                contentAlignment = Alignment.Center,
            ) {
                Mark(if (ok) Glyph.Check else Glyph.Alert, Modifier.size(16.dp),
                    if (ok) colors.onPrimaryContainer else colors.onTertiaryContainer)
            }
        },
        status = {
            Text(override ?: if (granted) "已开启" else "去开启", style = type.labelMedium,
                color = if (ok) colors.onSurfaceVariant else colors.primary)
        },
        trailing = { Mark(Glyph.Arrow, Modifier.size(15.dp), colors.onSurfaceVariant) },
    ) {
        Text(title, style = type.titleSmall)
        Hint(desc, Modifier.padding(top = 3.dp))
    }
}

@Composable
private fun VivoPanel(cfg: VoiceTypeConfig, perform: (SystemAction) -> Unit, confirm: (Int) -> Unit) {
    Panel("vivo / iQOO 防冻结", Glyph.Shield, action = {
        Text("${cfg.confirmedSteps} / 3", color = colors.primary, style = type.labelLarge)
    }) {
        Hint("仅适用于 OriginOS 手机和平板。以下进度由你手动确认，系统不会自动检测。")
        Step("允许后台高耗电", cfg.vivoHighPowerConfirmed, { confirm(1) },
            "在 VoiceType 的电池或后台耗电管理中选择“允许后台高耗电”。",
            "打开耗电管理") { perform(SystemAction.POWER) }
        Rule()
        Step("自启动与关联启动", cfg.vivoAutoStartConfirmed, { confirm(2) },
            "在权限管理里找到 VoiceType，打开自启动和关联启动。",
            "打开启动管理") { perform(SystemAction.STARTUP) }
        Rule()
        Step("锁定最近任务卡片", cfg.vivoTaskLockedConfirmed, { confirm(3) },
            if (cfg.hideFromRecents) "当前已隐藏卡片。如需锁定，先关闭“隐藏最近任务卡片”，再从最近任务中下拉锁定。"
            else "打开最近任务，找到 VoiceType 卡片，下拉或从右上角菜单选择“锁定”。")
    }
}

@Composable
private fun Step(
    title: String, confirmed: Boolean, toggle: () -> Unit, note: String,
    label: String = "", action: (() -> Unit)? = null,
) {
    Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clip(controlShape)
        .toggleable(confirmed, role = Role.Checkbox, onValueChange = { toggle() }),
        verticalAlignment = Alignment.CenterVertically) {
        Checkbox(confirmed, onCheckedChange = null)
        Text(title, Modifier.weight(1f).padding(start = 10.dp), style = type.titleSmall)
    }
    Hint(note)
    if (action != null) TextButton(action) { Text(label) }
}
