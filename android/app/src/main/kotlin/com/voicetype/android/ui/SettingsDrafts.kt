package com.voicetype.android.ui

import com.voicetype.android.data.CustomProvider
import com.voicetype.android.data.DefaultPrompts
import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.data.defaultAddress
import com.voicetype.android.data.providerBase
import com.voicetype.android.util.PermissionSnapshot

/** 草稿仅保存在 Activity 内存里。切换页面不丢失，密钥不会随 Bundle 或 SavedState 持久化。 */
internal data class ModelDraft(
    val provider: ProviderType,
    val mode: TranscribeMode,
    val deepseekKey: String,
    val deepseekUrl: String,
    val deepseekModel: String,
    val threshold: String,
    val bailianKey: String,
    val bailianUrl: String,
    val bailianModel: String,
    val polishModel: String,
    val language: String,
    val geminiKey: String,
    val geminiModel: String,
    val geminiUrl: String,
    val profiles: List<CustomProvider>,
    val customId: String,
) {
    constructor(cfg: VoiceTypeConfig) : this(
        cfg.provider, cfg.mode, cfg.deepseekApiKey, cfg.deepseekBaseUrl,
        cfg.deepseekChatModel, cfg.deepseekPolishMinChars.toString(), cfg.bailianApiKey,
        cfg.bailianBaseUrl, cfg.bailianModel, cfg.bailianPolishModel, cfg.bailianLanguage,
        cfg.geminiApiKey, cfg.geminiModel, cfg.geminiBaseUrl, cfg.customProviders, cfg.customProviderId,
    )

    override fun toString() = "ModelDraft(provider=$provider, mode=$mode)"

    val custom get() = profiles.firstOrNull { it.id == customId }
    val selectedId get() = if (provider == ProviderType.CUSTOM) "custom_$customId" else provider.id
    val address: String get() = when (provider) {
        ProviderType.DEEPSEEK -> deepseekUrl
        ProviderType.BAILIAN -> bailianUrl
        ProviderType.GEMINI -> geminiUrl
        ProviderType.CUSTOM -> custom?.baseUrl.orEmpty()
    }

    fun matchesSaved(current: VoiceTypeConfig): Boolean {
        val saved = ModelDraft(current).copy(provider = provider, customId = customId)
        return address == saved.address && keyFor(provider).trim() == saved.keyFor(provider).trim()
    }

    fun updateCustom(transform: (CustomProvider) -> CustomProvider) =
        copy(profiles = profiles.map { if (it.id == customId) transform(it) else it })

    fun newCustom(): ModelDraft {
        val names = profiles.mapTo(mutableSetOf()) { it.name.trim() }
        val index = (1..profiles.size + 1).first { "自定义供应商 $it" !in names }
        val profile = CustomProvider(name = "自定义供应商 $index")
        return copy(provider = ProviderType.CUSTOM, customId = profile.id, profiles = profiles + profile)
    }

    fun removeCustom(): ModelDraft {
        val remaining = profiles.filterNot { it.id == customId }
        return copy(provider = if (remaining.isEmpty()) ProviderType.DEEPSEEK else ProviderType.CUSTOM,
            customId = remaining.firstOrNull()?.id.orEmpty(), profiles = remaining)
    }

    fun withAddress(value: String) = when (provider) {
        ProviderType.DEEPSEEK -> copy(deepseekUrl = value)
        ProviderType.BAILIAN -> copy(bailianUrl = value)
        ProviderType.GEMINI -> copy(geminiUrl = value)
        ProviderType.CUSTOM -> updateCustom { it.withUrl(value) }
    }

    fun keyFor(type: ProviderType) = when (type) {
        ProviderType.DEEPSEEK -> deepseekKey
        ProviderType.BAILIAN -> bailianKey
        ProviderType.GEMINI -> geminiKey
        ProviderType.CUSTOM -> custom?.apiKey.orEmpty()
    }

    fun withKey(value: String) = when (provider) {
        ProviderType.DEEPSEEK -> copy(deepseekKey = value)
        ProviderType.BAILIAN -> copy(bailianKey = value)
        ProviderType.GEMINI -> copy(geminiKey = value)
        ProviderType.CUSTOM -> updateCustom { it.copy(apiKey = value) }
    }

    fun validationError(current: VoiceTypeConfig): String? {
        for ((type, url, saved) in listOf(
            Triple(ProviderType.DEEPSEEK, deepseekUrl.trim(), current.deepseekBaseUrl),
            Triple(ProviderType.BAILIAN, bailianUrl.trim(), current.bailianBaseUrl),
            Triple(ProviderType.GEMINI, geminiUrl.trim(), current.geminiBaseUrl),
        )) {
            if (url.isBlank() || url == saved) continue
            if (providerBase(type, url) == null) {
                return "请在 ${type.displayName} 高级参数中填写 HTTPS 接口根地址，或留空恢复默认"
            }
        }
        if (provider == ProviderType.CUSTOM && custom == null) return "请重新选择供应商"
        val names = ProviderType.entries.filterNot { it == ProviderType.CUSTOM }
            .mapTo(mutableSetOf()) { it.displayName.lowercase() }
        for ((i, profile) in profiles.withIndex()) {
            val name = profile.name.trim()
            if (name.length !in 1..40 || name.any { it.isISOControl() }) return "请给第 ${i + 1} 家自定义供应商填写 1 至 40 个字的名称"
            if (!names.add(name.lowercase())) return "「$name」已使用，请给供应商另取一个名称"
            if (providerBase(ProviderType.CUSTOM, profile.baseUrl) == null) return "请为「$name」填写可信的 HTTPS 接口地址"
            if (profile.model.isBlank()) return "请选择或填写「$name」的语音模型"
        }
        if (threshold.isNotBlank() && (threshold.toIntOrNull() ?: -1) < 0) return "润色字数阈值应为非负整数"
        return null
    }

    // 只合并本页字段，绝不能用旧配置快照覆盖用户刚关闭的总开关或自动恢复设置。
    fun applyTo(latest: VoiceTypeConfig): VoiceTypeConfig {
        val defaults = VoiceTypeConfig()
        fun normalized(type: ProviderType, url: String, old: String): String {
            if (url.isNotBlank() && url.trim() == old) return old
            return providerBase(type, url) ?: old.ifBlank { type.defaultAddress }
        }
        return latest.copy(
            provider = provider, mode = mode,
            deepseekApiKey = deepseekKey.trim(),
            deepseekBaseUrl = normalized(ProviderType.DEEPSEEK, deepseekUrl, latest.deepseekBaseUrl),
            deepseekChatModel = deepseekModel.trim().ifBlank { defaults.deepseekChatModel },
            deepseekPolishMinChars = threshold.toIntOrNull()?.coerceAtLeast(0) ?: defaults.deepseekPolishMinChars,
            bailianApiKey = bailianKey.trim(),
            bailianBaseUrl = normalized(ProviderType.BAILIAN, bailianUrl, latest.bailianBaseUrl),
            bailianModel = bailianModel.trim().ifBlank { defaults.bailianModel },
            bailianLanguage = language.trim(),
            bailianPolishModel = polishModel.trim(),
            geminiApiKey = geminiKey.trim(),
            geminiBaseUrl = normalized(ProviderType.GEMINI, geminiUrl, latest.geminiBaseUrl),
            geminiModel = geminiModel.trim().ifBlank { defaults.geminiModel },
            customProviders = profiles.map { it.copy(
                name = it.name.trim(), apiKey = it.apiKey.trim(), model = it.model.trim(),
                baseUrl = providerBase(ProviderType.CUSTOM, it.baseUrl) ?: it.baseUrl.trim(),
                polishModel = it.polishModel.trim(),
            ) },
            customProviderId = customId,
        )
    }
}

internal data class PreferenceDraft(
    val contextEnabled: Boolean,
    val polishShort: Boolean,
    val maxChars: String,
    val blacklist: String,
    val vocabulary: String,
    val prompt: String,
    val verbatimPrompt: String,
    val autoShow: Boolean,
    val edge: Boolean,
    val haptic: Boolean,
) {
    constructor(cfg: VoiceTypeConfig) : this(
        cfg.contextEnabled, cfg.alwaysPolishWithContext, cfg.contextMaxChars.toString(),
        cfg.privacyBlacklist.joinToString(", "), cfg.customVocabulary.joinToString("\n"),
        cfg.systemPrompt, cfg.verbatimPrompt, cfg.autoShowOnEditText, cfg.showEdgeHandle, cfg.hapticFeedback,
    )

    fun validationError(): String? =
        if (maxChars.isNotBlank() && maxChars.toIntOrNull() !in 100..3000) "上下文字数应为 100 至 3000 的整数" else null

    fun applyTo(latest: VoiceTypeConfig) = latest.copy(
        contextEnabled = contextEnabled,
        alwaysPolishWithContext = polishShort,
        contextMaxChars = maxChars.toIntOrNull()?.coerceIn(100, 3000) ?: VoiceTypeConfig().contextMaxChars,
        privacyBlacklist = blacklist.split(",", "，", "\n").map { it.trim() }.filter { it.isNotEmpty() },
        customVocabulary = vocabulary.lines().map { it.trim() }.filter { it.isNotEmpty() },
        systemPrompt = prompt.trim().ifBlank { DefaultPrompts.SYSTEM_PROMPT },
        verbatimPrompt = verbatimPrompt.trim().ifBlank { DefaultPrompts.VERBATIM_PROMPT },
        autoShowOnEditText = autoShow, showEdgeHandle = edge, hapticFeedback = haptic,
    )
}

internal enum class Readiness(val label: String) {
    STOPPED("已停用"), PERMISSIONS("待授权"), CONNECTING("等待连接"),
    KEY("待填密钥"), BACKGROUND("后台待设置"), READY("已就绪"),
}

internal fun readiness(cfg: VoiceTypeConfig, permissions: PermissionSnapshot): Readiness = when {
    !cfg.masterEnabled -> Readiness.STOPPED
    !permissions.recordAudio || !permissions.accessibilityEnabled || !permissions.overlayAllowed -> Readiness.PERMISSIONS
    !permissions.accessibilityServiceBound -> Readiness.CONNECTING
    !cfg.hasApiKey() -> Readiness.KEY
    !permissions.coreRequiredGranted -> Readiness.BACKGROUND
    else -> Readiness.READY
}

internal val VoiceTypeConfig.confirmedSteps: Int
    get() = listOf(vivoHighPowerConfirmed, vivoAutoStartConfirmed, vivoTaskLockedConfirmed).count { it }
