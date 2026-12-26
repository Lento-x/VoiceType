package com.voicetype.android.ui

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.voicetype.android.data.TranscriptRecord
import com.voicetype.android.data.TranscriptionHistory
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.service.CapsuleState
import com.voicetype.android.service.VoiceTypeEngine
import com.voicetype.android.ui.theme.*
import com.voicetype.android.util.AppDiagnostics
import com.voicetype.android.util.PermissionSnapshot
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import kotlin.math.abs
import kotlin.math.sin

@Composable
internal fun HomeScreen(
    broad: Boolean,
    cfg: VoiceTypeConfig,
    status: PermissionSnapshot,
    sawReconnect: Boolean,
    records: List<TranscriptRecord>,
    logs: List<String>,
    lastNote: String,
    sample: String,
    editSample: (String) -> Unit,
    master: (Boolean) -> Unit,
    reconnect: (Boolean) -> Unit,
    pin: (Boolean) -> Unit,
    navigate: (Tab) -> Unit,
    perform: (SystemAction) -> Unit,
    summon: () -> Unit,
    copy: (String) -> Unit,
) {
    val jumpToSystem = { navigate(Tab.SYSTEM) }
    val phase by VoiceTypeEngine.capsuleState.collectAsStateWithLifecycle()
    var sampleFocused by remember { mutableStateOf(false) }
    // 展开的系统悬浮条位于试说框上方。保留原来的高度，避免录音时输入框和键盘跳动。
    val expanded = sampleFocused && phase != CapsuleState.IDLE && phase != CapsuleState.HIDDEN
    val layout = LocalConfiguration.current
    val compact = layout.screenWidthDp < 366 || layout.fontScale > 1.1f
    val reserve = Modifier.alpha(0f).clearAndSetSemantics {}
    val serviceCard: @Composable () -> Unit = {
        Panel("后台连接", Glyph.Shield) {
            RecoveryToggle(cfg, status, reconnect)
            Rule()
            LinkRow(
                if (status.isVivoDevice) "vivo / iQOO 防冻结" else "后台运行设置",
                if (status.isVivoDevice) "已手动确认 ${cfg.confirmedSteps} / 3 项"
                else "常驻通知、电池优化与最近任务",
                jumpToSystem,
            )
        }
    }

    Page(if (broad) "语音输入" else "VoiceType", broad,
        action = {
            IconButton(
                onClick = { perform(SystemAction.REFRESH) },
                modifier = Modifier.semantics { contentDescription = "刷新连接状态" },
            ) { Mark(Glyph.Refresh, color = colors.onSurfaceVariant) }
        },
        first = {
            VoiceCard(cfg, status, phase, master, navigate)
            if (status.accessibilityShortcutEnabled) {
                WarningPanel("已开启系统无障碍快捷方式",
                    "系统快捷按钮会切换无障碍服务。请保留“开启服务”，只关闭下方的“快捷方式”。",
                    "打开无障碍设置") { perform(SystemAction.ACCESSIBILITY) }
            }
            if (cfg.masterEnabled && status.isVivoDevice && cfg.confirmedSteps < 3 &&
                (sawReconnect || status.isWakingFromFreeze)) {
                WarningPanel("无障碍连接曾中断",
                    "如果回到应用才重新连接，请核对 OriginOS 的后台耗电、自启动和最近任务设置。",
                    "检查防冻结设置", jumpToSystem)
            }
            if (broad) serviceCard()
        },
        second = {
            Panel("试说", Glyph.Mic, headingModifier = if (expanded && compact) reserve else Modifier) {
                Hint(when {
                    !cfg.masterEnabled -> "开启全局语音输入后即可试说。"
                    !cfg.autoShowOnEditText && !cfg.keepFloatingAlwaysVisible -> "先呼出悬浮球，再点麦克风。"
                    else -> "点入文本框，轻触麦克风开始说话。"
                }, Modifier.padding(end = 58.dp).then(if (expanded) reserve else Modifier))
                OutlinedTextField(
                    value = sample, onValueChange = editSample,
                    modifier = Modifier.fillMaxWidth().padding(top = 12.dp, bottom = 6.dp)
                        .onFocusChanged { sampleFocused = it.isFocused }
                        .pointerInput(Unit) {
                            // 已聚焦的 Compose 文本框再次点击时可能只触发选区变化。
                            awaitEachGesture {
                                awaitFirstDown(requireUnconsumed = false)
                                VoiceTypeEngine.onSampleTouched()
                            }
                        }
                        .semantics { contentDescription = "试说输入框" },
                    minLines = 3, maxLines = 7, shape = controlShape,
                    placeholder = { Text("在这里试试语音输入", style = type.bodyMedium) },
                    colors = OutlinedTextFieldDefaults.colors(
                        unfocusedContainerColor = colors.surfaceVariant, unfocusedBorderColor = Color.Transparent,
                    ),
                )
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    OutlinedButton(
                        onClick = summon, enabled = cfg.masterEnabled, shape = controlShape,
                        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 10.dp),
                    ) {
                        Mark(Glyph.Wave, Modifier.size(16.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("呼出悬浮球")
                    }
                    if (sample.isNotEmpty()) {
                        Spacer(Modifier.weight(1f))
                        TextButton({ editSample("") }) { Text("清空") }
                    }
                }
                if (lastNote.isNotBlank()) Hint(lastNote, Modifier.padding(top = 6.dp))
                Rule()
                Toggle("始终显示悬浮球", cfg.keepFloatingAlwaysVisible, onChange = pin)
            }
            if (!broad) serviceCard()
            HistoryPanel(cfg, phase, records, logs, copy)
        },
    )
}

@Composable
private fun VoiceCard(
    cfg: VoiceTypeConfig,
    status: PermissionSnapshot,
    phase: CapsuleState,
    master: (Boolean) -> Unit,
    navigate: (Tab) -> Unit,
) {
    val state = readiness(cfg, status)
    val label = when (phase) {
        CapsuleState.RECORDING -> "正在录音"
        CapsuleState.TRANSCRIBING -> "正在转写"
        else -> state.label
    }
    val accent = when {
        state == Readiness.STOPPED -> Silver
        phase == CapsuleState.RECORDING -> Color(0xFFFFAE82)
        state == Readiness.READY -> Mint
        else -> Amber
    }
    Box(Modifier.fillMaxWidth().clip(panelShape).background(Brush.linearGradient(listOf(Ink, Color(0xFF1C3331))))) {
        Column(Modifier.padding(horizontal = 20.dp).padding(top = 14.dp, bottom = 8.dp)) {
            BoxWithConstraints(Modifier.fillMaxWidth()) {
                val titleStyle = with(LocalDensity.current) {
                    when {
                        maxWidth >= type.titleLarge.fontSize.toDp() * 6 + 58.dp -> type.titleLarge
                        maxWidth >= type.titleMedium.fontSize.toDp() * 6 + 58.dp -> type.titleMedium
                        else -> type.titleSmall
                    }
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("全局语音输入", Modifier.weight(1f), style = titleStyle,
                        fontWeight = FontWeight.Bold, color = Color.White)
                    Switch(
                        checked = cfg.masterEnabled, onCheckedChange = master,
                        modifier = Modifier.semantics { contentDescription = "全局语音输入总开关" },
                        colors = SwitchDefaults.colors(checkedThumbColor = Ink, checkedTrackColor = Mint,
                            uncheckedTrackColor = Charcoal, uncheckedBorderColor = Silver, uncheckedThumbColor = Silver),
                    )
                }
            }
            Row(Modifier.fillMaxWidth().padding(bottom = 14.dp), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(7.dp).background(accent, CircleShape))
                Text(label, Modifier.padding(start = 7.dp, end = 18.dp), style = type.labelLarge, color = accent)
                // 静态品牌波形，与悬浮条中响应实际音量的动态波形区分开。
                Canvas(Modifier.weight(1f).height(33.dp)) {
                    val count = (size.width / 5.dp.toPx()).toInt().coerceIn(2, 90)
                    repeat(count) { i ->
                        val t = i.toFloat() / count
                        val x = t * size.width
                        val amp = abs(sin(t * 10.2f)) * (0.24f + abs(sin(t * 5.4f + 0.65f)) * 0.76f)
                        val h = (1.1.dp.toPx() + amp * size.height * 0.41f) * (0.55f + abs(sin(t * 61f)) * 0.45f)
                        drawLine(if (cfg.masterEnabled) Mint else Silver,
                            Offset(x, center.y - h), Offset(x, center.y + h),
                            strokeWidth = 2.4.dp.toPx(), cap = StrokeCap.Round, alpha = .19f + .66f * amp)
                    }
                }
            }
            HorizontalDivider(color = Color.White.copy(alpha = .14f))
            val permissionText = when {
                !cfg.masterEnabled -> "已暂停"
                status.isWakingFromFreeze -> "等待无障碍连接"
                status.coreRequiredGranted -> "无障碍已连接"
                else -> "${status.grantedCount} / ${status.totalCount} 已开启"
            }
            CardLink(Glyph.Shield, "权限与后台", permissionText) { navigate(Tab.SYSTEM) }
            CardLink(Glyph.Layers, cfg.providerName, if (cfg.hasApiKey()) cfg.mode.displayName else "填写 API 密钥") {
                navigate(Tab.MODEL)
            }
        }
    }
}

@Composable
private fun CardLink(glyph: Glyph, title: String, note: String, action: () -> Unit) {
    DetailRow(
        Modifier.fillMaxWidth().heightIn(min = 49.dp).clip(controlShape).clickable(onClick = action)
            .padding(vertical = 6.dp),
        leading = { Mark(glyph, Modifier.size(18.dp), color = Silver) },
        status = { Text(note, color = Silver, style = type.bodySmall) },
        trailing = { Mark(Glyph.Arrow, Modifier.padding(start = 4.dp).size(16.dp), color = Silver) },
    ) {
        Text(title, color = Color.White, style = type.labelLarge)
    }
}

@Composable
internal fun LinkRow(title: String, note: String, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clip(controlShape).clickable(onClick = onClick).heightIn(min = 52.dp)
            .padding(vertical = 7.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(title, style = type.titleSmall)
            if (note.isNotBlank()) Hint(note, Modifier.padding(top = 3.dp))
        }
        Mark(Glyph.Arrow, Modifier.padding(start = 8.dp).size(18.dp), colors.onSurfaceVariant)
    }
}

@Composable
private fun HistoryPanel(
    cfg: VoiceTypeConfig, phase: CapsuleState, records: List<TranscriptRecord>,
    logs: List<String>, copy: (String) -> Unit,
) {
    val lastClip by VoiceTypeEngine.lastClip.collectAsStateWithLifecycle()
    val replaying by VoiceTypeEngine.replaying.collectAsStateWithLifecycle()
    var historyOpen by rememberSaveable { mutableStateOf(false) }
    var logOpen by rememberSaveable { mutableStateOf(logs.any { "异常" in it || "⚠" in it }) }
    var limit by rememberSaveable { mutableIntStateOf(5) }
    var confirmClear by remember { mutableStateOf(false) }
    var clearFailed by remember { mutableStateOf(false) }
    if (confirmClear) {
        ConfirmDialog("清空转写备份？", "将删除这台设备上全部 ${records.size} 条转写备份，清空后无法恢复。", "清空备份",
            dismiss = { confirmClear = false }) {
            clearFailed = !TranscriptionHistory.clear()
            if (!clearFailed) {
                historyOpen = false
                limit = 5
            }
        }
    }
    Panel("本地记录", Glyph.History) {
        lastClip?.let { clip ->
            val time = remember(clip) {
                Instant.ofEpochMilli(clip.modifiedAt).atZone(ZoneId.systemDefault())
                    .format(DateTimeFormatter.ofPattern("MM-dd HH:mm"))
            }
            var confirm by remember(clip, cfg, phase) { mutableStateOf(false) }
            var conflict by remember(clip) { mutableStateOf(false) }
            val enabled = cfg.masterEnabled && cfg.hasApiKey() && !replaying &&
                phase != CapsuleState.RECORDING && phase != CapsuleState.TRANSCRIBING
            TextButton(
                onClick = { confirm = true; conflict = false }, enabled = enabled,
                contentPadding = PaddingValues(horizontal = 0.dp, vertical = 6.dp),
            ) {
                if (replaying) CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                else Mark(Glyph.Refresh, Modifier.size(18.dp))
                Spacer(Modifier.width(8.dp))
                Text(if (replaying) "正在重新转写…" else "重试上段录音  ·  $time")
            }
            if (conflict) Hint("录音或设置已更新，请确认后再重试。")
            if (confirm && enabled) {
                AlertDialog(
                    onDismissRequest = { confirm = false },
                    title = { Text("重新转写上段录音？") },
                    text = { Text("将 $time 的录音发送给「${cfg.providerName}」，使用已保存的模型。不会附带原输入框的内容，结果只存入转写备份。") },
                    confirmButton = {
                        TextButton({
                            confirm = false
                            conflict = !VoiceTypeEngine.retryToHistory(clip, cfg)
                            if (!conflict) historyOpen = true
                        }) { Text("确认转写") }
                    },
                    dismissButton = { TextButton({ confirm = false }) { Text("取消") } },
                )
            }
            Rule()
        }
        FoldingRow("转写备份 · ${records.size} 条", historyOpen) { historyOpen = !historyOpen }
        if (historyOpen) {
            if (clearFailed) Text("清空失败，备份仍保留在设备上。", color = colors.error)
            Hint(if (records.isEmpty()) "还没有转写。完成后，这里会保存最近 50 条结果。" else "只保留最近 50 条，可复制找回未上屏的内容。")
            records.take(limit).forEach { item ->
                Column(Modifier.padding(top = 12.dp).fillMaxWidth().clip(controlShape)
                    .background(colors.surfaceVariant).padding(horizontal = 12.dp).padding(bottom = 12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Hint(item.timeLabel, Modifier.weight(1f))
                        TextButton({ copy(item.text) }) {
                            Mark(Glyph.Copy, Modifier.size(16.dp))
                            Spacer(Modifier.width(5.dp))
                            Text("复制")
                        }
                    }
                    Text(item.text, style = type.bodyMedium)
                }
            }
            if (records.isNotEmpty()) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    if (records.size > limit) TextButton({ limit += 10 }) { Text("查看更多") }
                    Spacer(Modifier.weight(1f))
                    TextButton({ confirmClear = true }) { Text("清空备份", color = colors.error) }
                }
            }
        }
        Rule()
        FoldingRow("运行状态日志 · ${logs.size} 条", logOpen) { logOpen = !logOpen }
        if (logOpen) {
            if (logs.isEmpty()) Hint("暂无运行日志") else {
                Hint(logs.asReversed().joinToString("\n\n"), Modifier.fillMaxWidth()
                    .background(colors.surfaceVariant, controlShape).padding(12.dp))
                TextButton({ AppDiagnostics.clear() }) { Text("清空日志") }
            }
        }
    }
}
