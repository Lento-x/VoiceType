package com.voicetype.android.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.relocation.BringIntoViewRequester
import androidx.compose.foundation.relocation.bringIntoViewRequester
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.password
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LifecycleEventEffect
import com.voicetype.android.data.AudioRoute
import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.data.defaultAddress
import com.voicetype.android.service.VoiceTypeEngine

/** Protect both the editor and the search dialog. Release immediately when another app takes focus. */
@Composable
internal fun GuardProviderEditor() {
    val windowFocused = LocalWindowInfo.current.isWindowFocused
    if (windowFocused) {
        DisposableEffect(Unit) {
            val token = Any()
            VoiceTypeEngine.setEditingApiKey(token, true)
            onDispose { VoiceTypeEngine.setEditingApiKey(token, false) }
        }
    }
}

@OptIn(androidx.compose.foundation.ExperimentalFoundationApi::class)
@Composable
internal fun ModelsScreen(
    broad: Boolean, draft: ModelDraft, saved: VoiceTypeConfig, cache: CatalogCache, edit: (ModelDraft) -> Unit,
) {
    val provider = draft.provider
    var showKey by remember(draft.selectedId) { mutableStateOf(false) }
    GuardProviderEditor()
    val windowFocused = LocalWindowInfo.current.isWindowFocused
    LaunchedEffect(windowFocused) { if (!windowFocused) showKey = false }
    LifecycleEventEffect(Lifecycle.Event.ON_PAUSE) { showKey = false }
    val mode: @Composable () -> Unit = {
        Panel("转写模式", Glyph.Spark) {
            Row(Modifier.fillMaxWidth().selectableGroup().background(colors.surfaceVariant, controlShape)
                .padding(4.dp)) {
                TranscribeMode.entries.forEach { item ->
                    val selected = draft.mode == item
                    Box(
                        Modifier.weight(1f).clip(controlShape)
                            .background(if (selected) colors.primary else colors.surfaceVariant)
                            .selectable(selected, role = androidx.compose.ui.semantics.Role.RadioButton) {
                                edit(draft.copy(mode = item))
                            }.heightIn(min = 48.dp).padding(horizontal = 6.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(item.displayName, style = type.labelLarge,
                            color = if (selected) colors.onPrimary else colors.onSurfaceVariant)
                    }
                }
            }
            Hint(if (draft.mode == TranscribeMode.SMART) "去除口头禅，修正改口，补充标点。" else "保留原话和表达方式，尽量只补充标点。",
                Modifier.padding(top = 10.dp))
        }
    }
    val pendingScroll = remember { mutableStateOf<String?>(null) }
    val focus = LocalFocusManager.current
    val select: (ModelDraft) -> Unit = { next ->
        focus.clearFocus()
        showKey = false
        if (!broad) pendingScroll.value = next.selectedId
        edit(next)
    }
    Page("转写服务", broad, first = {
        Panel("选择供应商", Glyph.Layers) {
            Column(Modifier.selectableGroup(), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                ProviderType.entries.filterNot { it == ProviderType.CUSTOM }.forEach { item ->
                    val note = when (item) {
                        ProviderType.DEEPSEEK -> "听写与二段润色"
                        ProviderType.BAILIAN -> "Qwen Audio / ASR"
                        ProviderType.GEMINI -> "多模态或专用听写"
                        ProviderType.CUSTOM -> ""
                    }
                    ProviderCard(item.displayName, note, provider == item, draft.keyFor(item).isNotBlank()) {
                        select(draft.copy(provider = item))
                    }
                }
                draft.profiles.forEach { profile ->
                    ProviderCard(
                        profile.name.ifBlank { "未命名供应商" },
                        "兼容接口 · ${profile.route.label}",
                        provider == ProviderType.CUSTOM && draft.customId == profile.id,
                        profile.apiKey.isNotBlank(),
                    ) { select(draft.copy(provider = ProviderType.CUSTOM, customId = profile.id)) }
                }
            }
            TextButton(
                onClick = { select(draft.newCustom()) },
                modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
            ) { Text("＋ 新增供应商") }
        }
        if (broad) mode()
    }, second = {
        key(draft.selectedId) {
            val custom = provider == ProviderType.CUSTOM
            val profile = draft.custom
            val title = if (custom) "自定义供应商" else provider.displayName
            val anchor = remember { BringIntoViewRequester() }
            LaunchedEffect(pendingScroll.value) {
                if (pendingScroll.value == draft.selectedId) {
                    withFrameNanos { }
                    anchor.bringIntoView()
                    pendingScroll.value = null
                }
            }
            Panel(title, Glyph.Lock) {
                if (custom && profile == null) {
                    Hint("找不到原来的供应商配置。请重新选择或新增供应商。")
                    return@Panel
                }
                Column(Modifier.bringIntoViewRequester(anchor)) {
                    if (custom && profile != null) {
                        Field("供应商名称", profile.name) { value -> edit(draft.updateCustom { it.copy(name = value) }) }
                        AddressField(draft, edit)
                    }
                    if (!custom) Hint("密钥保存在此设备。刷新只获取模型列表，转写时才会发送录音。")
                    OutlinedTextField(
                        value = draft.keyFor(provider), onValueChange = { edit(draft.withKey(it)) },
                        label = { Text("API 密钥") }, singleLine = true, shape = controlShape,
                        modifier = Modifier.fillMaxWidth().padding(top = 10.dp, bottom = 5.dp)
                            .semantics { password() },
                        visualTransformation = if (showKey) VisualTransformation.None else PasswordVisualTransformation(),
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
                        trailingIcon = {
                            IconButton(onClick = { showKey = !showKey }, modifier = Modifier.semantics {
                                contentDescription = if (showKey) "隐藏密钥" else "显示密钥"
                            }) {
                                Mark(if (showKey) Glyph.EyeOff else Glyph.Eye)
                            }
                        },
                    )
                }
                if (custom && profile != null) {
                    RoutePicker(profile.route) { route -> edit(draft.updateCustom { it.copy(route = route) }) }
                }
                val catalog = CatalogRow(draft, saved, cache)
                when (provider) {
                    ProviderType.DEEPSEEK -> {
                        ModelField("润色模型", draft.deepseekModel, catalog, audio = false, presets = listOf("deepseek-chat")) {
                            edit(draft.copy(deepseekModel = it))
                        }
                        Field("润色字数阈值", draft.threshold, number = true) { edit(draft.copy(threshold = it)) }
                        Hint("听写使用固定接口。无上下文时，超过这个字数才润色。默认 15 字。")
                    }
                    ProviderType.BAILIAN -> {
                        ModelField("语音模型", draft.bailianModel, catalog,
                            presets = listOf("qwen3-asr-flash", "qwen-audio-3.1-asr-flash")) {
                            edit(draft.copy(bailianModel = it))
                        }
                        ModelField("二段润色模型（可选）", draft.polishModel, catalog, audio = false) {
                            edit(draft.copy(polishModel = it))
                        }
                        Hint("留空只使用语音模型，智能模式可额外调用文本模型润色。")
                    }
                    ProviderType.GEMINI -> {
                        ModelField("语音模型", draft.geminiModel, catalog,
                            presets = listOf("gemini-helium", "gemini-transcribe-1", "gemini-4-hydrogen")) {
                            edit(draft.copy(geminiModel = it))
                        }
                    }
                    ProviderType.CUSTOM -> if (profile != null) {
                        val suggestions = remember(catalog, profile.route) { catalog?.forRoute(profile.route) }
                        ModelField("语音模型", profile.model, suggestions) { value ->
                            edit(draft.updateCustom { it.copy(model = value) })
                        }
                        ModelField("二段润色模型（可选）", profile.polishModel, catalog, audio = false) { value ->
                            edit(draft.updateCustom { it.copy(polishModel = value) })
                        }
                        Hint("文件转写返回逐字稿。智能模式要额外润色时，请填写可对话的文本模型。")
                        var confirm by remember { mutableStateOf(false) }
                        TextButton(onClick = { focus.clearFocus(); confirm = true }) {
                            Text("移除这家供应商", color = colors.error)
                        }
                        if (confirm) ConfirmDialog("移除供应商", "移除「${profile.name}」及其本地密钥？保存后生效。",
                            "移除", { confirm = false }) {
                            cache.forget(draft.selectedId)
                            select(draft.removeCustom())
                        }
                    }
                }
                if (!custom) {
                    var advanced by rememberSaveable(provider) { mutableStateOf(false) }
                    Spacer(Modifier.height(8.dp))
                    Rule()
                    FoldingRow("接口与高级参数", advanced) { advanced = !advanced }
                    if (advanced) {
                        if (provider == ProviderType.BAILIAN) {
                            Field("语种提示（可选）", draft.language) { edit(draft.copy(language = it)) }
                        }
                        AddressField(draft, edit)
                        TextButton({ edit(draft.withAddress(provider.defaultAddress)) }) { Text("恢复官方接口") }
                    }
                }
            }
        }
        if (!broad) mode()
    })
}

@Composable
private fun AddressField(draft: ModelDraft, edit: (ModelDraft) -> Unit) {
    OutlinedTextField(
        draft.address, { edit(draft.withAddress(it)) },
        Modifier.fillMaxWidth().padding(vertical = 5.dp),
        label = { Text("接口地址", style = type.bodySmall) },
        placeholder = { Hint(draft.provider.defaultAddress.ifBlank { "https://api.example.com/v1" }) },
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
        textStyle = type.bodyMedium, singleLine = true, shape = controlShape,
    )
    Hint(if (draft.provider == ProviderType.CUSTOM) "请使用可信的 HTTPS 接口。密钥保存在此设备，刷新模型不会发送录音。"
        else "密钥和音频将发往此地址，请只填写可信的 HTTPS 接口。", Modifier.padding(bottom = 6.dp))
}

@Composable
private fun RoutePicker(selected: AudioRoute, choose: (AudioRoute) -> Unit) {
    Row(Modifier.fillMaxWidth().selectableGroup(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        AudioRoute.entries.forEach { item ->
            val active = item == selected
            Row(Modifier.weight(1f).clip(controlShape)
                .selectable(active, role = androidx.compose.ui.semantics.Role.RadioButton) { choose(item) }
                .heightIn(min = 48.dp), verticalAlignment = Alignment.CenterVertically) {
                RadioButton(active, onClick = null)
                Spacer(Modifier.width(6.dp))
                Text(item.label, style = type.labelLarge)
            }
        }
    }
    Hint(if (selected == AudioRoute.FILE) "WAV 文件 · /audio/transcriptions"
        else "音频消息 · /chat/completions")
}

@Composable
private fun ProviderCard(
    title: String, note: String, selected: Boolean, hasKey: Boolean, choose: () -> Unit,
) {
    DetailRow(
        Modifier.fillMaxWidth().clip(controlShape)
            .background(if (selected) colors.primaryContainer else colors.surface)
            .border(1.dp, if (selected) colors.primary else colors.outlineVariant, controlShape)
            .selectable(selected, role = androidx.compose.ui.semantics.Role.RadioButton, onClick = choose)
            .padding(horizontal = 13.dp, vertical = 12.dp),
        leading = { RadioButton(selected, onClick = null) },
        status = {
            Text(if (hasKey) "已填写" else "待填密钥", style = type.labelMedium,
                color = if (hasKey) colors.primary else colors.onSurfaceVariant)
        },
    ) {
        Text(title, style = type.titleSmall, fontWeight = FontWeight.SemiBold)
        Hint(note)
    }
}
