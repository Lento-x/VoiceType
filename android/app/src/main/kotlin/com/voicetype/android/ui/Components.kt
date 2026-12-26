package com.voicetype.android.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.util.PermissionSnapshot

internal val colors @Composable get() = MaterialTheme.colorScheme
internal val type @Composable get() = MaterialTheme.typography
internal val controlShape = RoundedCornerShape(13.dp)
internal val panelShape = RoundedCornerShape(20.dp)

@Composable
internal fun Page(
    title: String,
    broad: Boolean,
    action: @Composable (() -> Unit)? = null,
    first: @Composable ColumnScope.() -> Unit,
    second: @Composable ColumnScope.() -> Unit,
) {
    val scrolling = rememberScrollState()
    val gap = if (broad) 20.dp else 14.dp
    Box(Modifier.fillMaxSize(), contentAlignment = Alignment.TopCenter) {
        Column(
            Modifier.widthIn(max = if (broad) 1152.dp else 676.dp)
                .fillMaxSize().verticalScroll(scrolling)
                .padding(horizontal = if (broad) 24.dp else 16.dp).padding(top = 8.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(gap),
        ) {
            Row(Modifier.fillMaxWidth().heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
                if (title == "VoiceType") {
                    BrandIcon()
                    Spacer(Modifier.width(10.dp))
                }
                Text(title, Modifier.weight(1f).semantics { heading() }, style = type.headlineSmall)
                action?.invoke()
            }
            if (broad) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(gap)) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(gap), content = first)
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(gap), content = second)
                }
            } else {
                first()
                second()
            }
        }
    }
}

@Composable
internal fun Panel(
    title: String,
    icon: Glyph,
    headingModifier: Modifier = Modifier,
    action: @Composable (() -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    Surface(
        modifier = Modifier.fillMaxWidth(), color = colors.surface,
        border = BorderStroke(1.dp, colors.outlineVariant), shape = panelShape,
    ) {
        Column(Modifier.padding(horizontal = 18.dp, vertical = 16.dp)) {
            Row(headingModifier, verticalAlignment = Alignment.CenterVertically) {
                Mark(icon, Modifier.size(21.dp), colors.primary)
                Spacer(Modifier.width(9.dp))
                Text(title, Modifier.weight(1f).semantics { heading() }, style = type.titleMedium)
                action?.invoke()
            }
            Spacer(Modifier.height(10.dp))
            content()
        }
    }
}

@Composable
internal fun Hint(text: String, modifier: Modifier = Modifier) {
    Text(text, modifier, color = colors.onSurfaceVariant, style = type.bodySmall)
}

/** 在实际卡片内测量可用宽度。字号放大或分屏时，状态改排在说明下方，给标题让出整行。 */
@Composable
internal fun DetailRow(
    modifier: Modifier,
    leading: @Composable () -> Unit,
    status: @Composable () -> Unit,
    trailing: (@Composable () -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    BoxWithConstraints(modifier, contentAlignment = Alignment.CenterStart) {
        // 图标、间距之外预留约 16 个汉字的空间。使用当前字号换算，兼容非线性字体缩放。
        val stacked = maxWidth < 44.dp + with(LocalDensity.current) { 14.sp.toDp() * 16 }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            leading()
            Column(Modifier.weight(1f).padding(horizontal = 10.dp)) {
                content()
                if (stacked) {
                    Spacer(Modifier.height(3.dp))
                    status()
                }
            }
            if (!stacked) status()
            trailing?.invoke()
        }
    }
}

@Composable
internal fun Rule() = HorizontalDivider(color = colors.outlineVariant, modifier = Modifier.padding(vertical = 5.dp))

@Composable
internal fun FoldingRow(title: String, expanded: Boolean, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clip(controlShape)
            .clickable(onClickLabel = if (expanded) "收起" else "展开", role = Role.Button, onClick = onClick)
            .heightIn(min = 48.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(title, Modifier.weight(1f), style = type.labelLarge, color = colors.primary)
        Mark(if (expanded) Glyph.Up else Glyph.Down, color = colors.primary)
    }
}

@Composable
internal fun Toggle(
    title: String,
    checked: Boolean,
    description: String = "",
    enabled: Boolean = true,
    onChange: (Boolean) -> Unit,
) {
    Row(
        Modifier.fillMaxWidth().clip(controlShape)
            .toggleable(checked, enabled = enabled, role = Role.Switch, onValueChange = onChange)
            .heightIn(min = 50.dp).padding(vertical = 6.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f).padding(end = 12.dp)) {
            Text(title, style = type.titleSmall)
            if (description.isNotBlank()) Hint(description, Modifier.padding(top = 3.dp))
        }
        Switch(checked, onCheckedChange = null, enabled = enabled, colors = SwitchDefaults.colors(
            uncheckedTrackColor = colors.surfaceVariant,
            uncheckedThumbColor = colors.onSurfaceVariant,
            uncheckedBorderColor = colors.outline,
        ))
    }
}

@Composable
internal fun RecoveryToggle(config: VoiceTypeConfig, status: PermissionSnapshot, onChange: (Boolean) -> Unit) {
    val note = when {
        !config.autoReconnectAccessibility -> "已关闭。系统关闭服务后不会自动重开。"
        !status.autoHealAuthorized -> "尚未获得电脑授权，暂不生效。"
        !config.masterEnabled -> "总开关已关，自动恢复已暂停。"
        else -> "系统或手动关闭无障碍后会尝试重开。要保持关闭，请先关掉此项。"
    }
    Toggle("自动恢复无障碍", config.autoReconnectAccessibility, note, onChange = onChange)
}

@Composable
internal fun WarningPanel(title: String, description: String, label: String, onClick: () -> Unit) {
    Surface(color = colors.tertiaryContainer, shape = panelShape, modifier = Modifier.fillMaxWidth()) {
        Column(Modifier.padding(start = 18.dp, end = 18.dp, top = 16.dp, bottom = 6.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Mark(Glyph.Alert, Modifier.size(20.dp))
                Spacer(Modifier.width(8.dp))
                Text(title, style = type.titleSmall, fontWeight = FontWeight.Bold)
            }
            Text(description, style = type.bodyMedium, modifier = Modifier.padding(top = 6.dp))
            TextButton(
                onClick, colors = ButtonDefaults.textButtonColors(contentColor = colors.onTertiaryContainer),
                contentPadding = PaddingValues(horizontal = 0.dp, vertical = 6.dp),
            ) {
                Text(label)
                Mark(Glyph.Arrow, Modifier.size(16.dp))
            }
        }
    }
}

@Composable
internal fun Field(
    label: String,
    value: String,
    lines: Int = 1,
    number: Boolean = false,
    placeholder: String = "",
    onChange: (String) -> Unit,
) {
    OutlinedTextField(
        value = value,
        onValueChange = { text -> onChange(if (number) text.filter { it in '0'..'9' } else text) },
        modifier = Modifier.fillMaxWidth().padding(vertical = 5.dp),
        label = { Text(label, style = type.bodySmall) },
        placeholder = if (placeholder.isEmpty()) null else ({ Hint(placeholder) }),
        keyboardOptions = KeyboardOptions(keyboardType = if (number) KeyboardType.Number else KeyboardType.Text),
        textStyle = type.bodyMedium, shape = controlShape,
        singleLine = lines == 1, minLines = lines, maxLines = if (lines == 1) 1 else lines + 6,
    )
}

@Composable
internal fun ConfirmDialog(title: String, note: String, confirm: String, dismiss: () -> Unit, action: () -> Unit) {
    AlertDialog(
        onDismissRequest = dismiss, title = { Text(title) }, text = { Text(note) },
        dismissButton = { TextButton(dismiss) { Text("取消") } },
        confirmButton = {
            TextButton({ dismiss(); action() }) { Text(confirm, color = colors.error) }
        },
    )
}
