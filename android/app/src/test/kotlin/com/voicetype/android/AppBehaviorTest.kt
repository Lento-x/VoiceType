package com.voicetype.android

import android.text.InputType
import com.voicetype.android.data.DefaultPrompts
import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.data.readVoiceTypeConfig
import com.voicetype.android.data.replaceContents
import com.voicetype.android.service.ScreenContextSnapshot
import com.voicetype.android.service.SessionContextMemory
import com.voicetype.android.service.sameInputApp
import com.voicetype.android.service.isPasswordInput
import com.voicetype.android.service.inferInput
import com.voicetype.android.service.selectionEndToCollapse
import com.voicetype.android.service.scaleOverlayOffset
import com.voicetype.android.ui.ModelDraft
import com.voicetype.android.ui.PreferenceDraft
import com.voicetype.android.ui.Readiness
import com.voicetype.android.ui.confirmedSteps
import com.voicetype.android.ui.readiness
import com.voicetype.android.util.AppDiagnostics
import com.voicetype.android.util.EnabledServices
import com.voicetype.android.util.PermissionSnapshot
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.IOException

class AppBehaviorTest {
    @get:Rule val temp = TemporaryFolder()
    private val config = VoiceTypeConfig(deepseekApiKey = "unit-test")
    private val permissions = PermissionSnapshot(
        recordAudio = true, accessibilityEnabled = true, accessibilityServiceBound = true,
        overlayAllowed = true, notificationsAllowed = true, batteryOptimizationIgnored = true, isVivoDevice = false,
    )

    @Test fun ambiguousImeDoesNotTreatPasswordAsCustomEditor() {
        // 即使普通输入框还在屏幕上，焦点为密码框或无法判定时也不沿用它。
        assertEquals("password", inferInput("email", "password") { false })
        assertEquals("password", inferInput(null, "password") { false })
        assertEquals("password", inferInput("email", "password") { it == "password" })
        assertEquals("password", inferInput("email", "password") { true })
    }

    @Test fun onlyUnambiguousEditorsCanUseKeyboardFallback() {
        assertEquals("email", inferInput("email", "password") { it == "email" })
        assertEquals("custom", inferInput("custom", null) { false })
        assertNull(inferInput<String>(null, null) { false })
    }

    @Test fun upgradeKeepsExistingPreferencesAndFirstLaunchDefaults() {
        assertEquals(VoiceTypeConfig(), readVoiceTypeConfig(emptyMap<String, Any>()))
        val old = mapOf(
            "master_service_enabled" to false, "auto_reconnect_accessibility" to false,
            "pin_floating_always_v2" to true, "hide_from_recents_v1" to false,
            "provider" to "bailian", "bailian_api_key" to "unit-test",
            "privacy_blacklist" to "", "custom_vocabulary" to "词一\n词二",
            "deepseek_polish_min_chars" to "32", "context_max_chars" to 2000,
            "vivo_task_locked_confirmed" to true,
        )
        val actual = readVoiceTypeConfig(old)
        assertEquals(VoiceTypeConfig(
            masterEnabled = false, autoReconnectAccessibility = false,
            keepFloatingAlwaysVisible = true, hideFromRecents = false, provider = ProviderType.BAILIAN,
            bailianApiKey = "unit-test", privacyBlacklist = emptyList(), customVocabulary = listOf("词一", "词二"),
            deepseekPolishMinChars = 32, contextMaxChars = 2000, vivoTaskLockedConfirmed = true,
        ), actual)
    }

    @Test fun malformedPreferencesDoNotEnableGuardsOrLoseUnrelatedKeys() {
        val saved = readVoiceTypeConfig(mapOf(
            "master_service_enabled" to 1, "auto_reconnect_accessibility" to "invalid",
            "context_enabled" to setOf("bad"), "context_max_chars" to "1000000000000000",
            "privacy_blacklist" to false, "deepseek_api_key" to 55, "gemini_api_key" to "kept",
            "deepseek_polish_min_chars" to -20, "bailian_model" to "   ",
        ))
        assertEquals(VoiceTypeConfig(
            masterEnabled = false, autoReconnectAccessibility = false, contextEnabled = false,
            geminiApiKey = "kept", deepseekPolishMinChars = 0,
        ), saved)
    }

    @Test fun homeDistinguishesCheckedFromBoundAndIgnoresOptionalAdbGrant() {
        assertEquals(Readiness.STOPPED, readiness(config.copy(masterEnabled = false), permissions))
        assertEquals(Readiness.PERMISSIONS, readiness(config, permissions.copy(recordAudio = false)))
        assertEquals(Readiness.PERMISSIONS, readiness(config, permissions.copy(overlayAllowed = false)))
        assertEquals(Readiness.PERMISSIONS, readiness(config, permissions.copy(accessibilityEnabled = false)))
        assertEquals(Readiness.CONNECTING, readiness(config, permissions.copy(accessibilityServiceBound = false)))
        assertEquals(Readiness.KEY, readiness(config.copy(provider = ProviderType.BAILIAN), permissions))
        assertEquals(Readiness.BACKGROUND, readiness(config, permissions.copy(notificationsAllowed = false)))
        assertEquals(Readiness.BACKGROUND, readiness(config, permissions.copy(batteryOptimizationIgnored = false)))
        assertEquals(Readiness.READY, readiness(config, permissions))
        assertEquals(5, permissions.grantedCount)
    }

    @Test fun savingModelUsesLatestMasterStateAndOtherTabs() {
        val current = config.copy(masterEnabled = false, autoReconnectAccessibility = false,
            contextEnabled = false, keepFloatingAlwaysVisible = true, customVocabulary = listOf("词库"))
        val saved = ModelDraft(config).copy(provider = ProviderType.GEMINI).withKey(" key-g  ").applyTo(current)
        assertEquals(current.copy(provider = ProviderType.GEMINI, geminiApiKey = "key-g"), saved)
        assertEquals("unit-test", saved.activeApiKey(ProviderType.DEEPSEEK))
        assertFalse(saved.hasApiKey(ProviderType.BAILIAN))
        assertTrue(saved.hasApiKey())
    }

    @Test fun savingOptionsRespectsProviderAndInstantSwitches() {
        val current = config.copy(provider = ProviderType.BAILIAN, bailianApiKey = "b", hideFromRecents = false,
            masterEnabled = false, autoReconnectAccessibility = false, vivoHighPowerConfirmed = true, vivoAutoStartConfirmed = true)
        val form = PreferenceDraft(config).copy(
            vocabulary = " 见在 \n\n 违在", blacklist = "bank， 钱包, test\n app", prompt = "  ", autoShow = false,
        )
        val saved = form.applyTo(current)
        assertEquals(current.copy(customVocabulary = listOf("见在", "违在"), autoShowOnEditText = false,
            privacyBlacklist = listOf("bank", "钱包", "test", "app")), saved)
        assertEquals(DefaultPrompts.SYSTEM_PROMPT, saved.systemPrompt)
        assertEquals(2, saved.confirmedSteps)
    }

    @Test fun validatesOnlyChangedUrlsAndKeepsDefaultOnBlank() {
        val form = ModelDraft(config)
        assertNull(form.copy(deepseekUrl = "https://example.test/v1/").validationError(config))
        assertNotNull(form.copy(bailianUrl = "not an address").validationError(config))
        assertNotNull(form.copy(deepseekUrl = "https://user:secret@example.test").validationError(config))
        assertNotNull(form.copy(threshold = "1234567890123456").validationError(config))
        assertEquals(config.deepseekBaseUrl, form.copy(deepseekUrl = "").applyTo(config).deepseekBaseUrl)
        val old = config.copy(deepseekBaseUrl = "http://127.0.0.1:9000")
        assertNull(ModelDraft(old).validationError(old))
        assertNull(PreferenceDraft(config).copy(maxChars = "3000").validationError())
        assertNotNull(PreferenceDraft(config).copy(maxChars = "99").validationError())
        assertNotNull(PreferenceDraft(config).copy(maxChars = "999999999999").validationError())
    }

    @Test fun enablingAndDisablingPreservesThirdPartyAccessibilityServices() {
        val full = "app/app.Voice"
        val short = "app/.Voice"
        val settings = EnabledServices("reader/.A::app/.Voice: other/other.B:app/app.Voice", full, short)
        assertTrue(settings.containsSelf)
        assertEquals("reader/.A:other/other.B", settings.value(false))
        assertEquals("reader/.A:other/other.B:app/app.Voice", settings.value(true))
        val absent = EnabledServices("reader/.A", full, short)
        assertFalse(absent.containsSelf)
        assertEquals("reader/.A", absent.value(false))
        assertEquals(full, EnabledServices("", full, short).value(true))
    }

    @Test fun recordingControlsFollowDisplaySizeChanges() {
        assertEquals(344, scaleOverlayOffset(688, 1688, 844))
        assertEquals(688, scaleOverlayOffset(344, 844, 1688))
        assertEquals(127, scaleOverlayOffset(253, 780, 390))
        assertEquals(800, scaleOverlayOffset(500, 750, 1200))
        assertEquals(79, scaleOverlayOffset(79, 0, 1080))
        assertEquals(79, scaleOverlayOffset(79, 1080, 0))
    }

    @Test fun unknownOrSwitchedWindowCannotReceivePaste() {
        assertTrue(sameInputApp("com.editor", "com.editor"))
        assertFalse(sameInputApp("", ""))
        assertFalse(sameInputApp("", "com.editor"))
        assertFalse(sameInputApp("com.editor", "com.editor.beta"))
        assertFalse(sameInputApp("com.editor", ""))
    }

    @Test fun passwordTypeIsCheckedEvenIfNodeFlagIsFalse() {
        for (variation in listOf(InputType.TYPE_TEXT_VARIATION_PASSWORD,
            InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD, InputType.TYPE_TEXT_VARIATION_WEB_PASSWORD)) {
            assertTrue(isPasswordInput(InputType.TYPE_CLASS_TEXT or variation or InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS))
        }
        assertTrue(isPasswordInput(InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_VARIATION_PASSWORD))
        assertFalse(isPasswordInput(InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL))
        assertFalse(isPasswordInput(InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS))
        assertFalse(isPasswordInput(0))
    }

    @Test fun evenShortAndReverseSelectionsCollapseAtEnd() {
        assertEquals(1, selectionEndToCollapse(0, 1))
        assertEquals(8, selectionEndToCollapse(8, 3))
        assertNull(selectionEndToCollapse(4, 4))
        assertNull(selectionEndToCollapse(-1, 2))
        assertNull(selectionEndToCollapse(5, -1))
    }

    @Test fun historyIsIsolatedBoundedAndCleared() {
        val memory = SessionContextMemory(maxItems = 2)
        listOf("one", "two", "three", "three", "").forEach { memory.record("app.a", it) }
        memory.record("app.b", "other")
        assertEquals(listOf("two", "three"), memory.getRecent("app.a"))
        assertEquals(listOf("other"), memory.getRecent("app.b"))
        memory.clear()
        assertTrue(memory.getRecent("app.a").isEmpty())
        assertTrue(memory.getRecent("app.b").isEmpty())
    }

    @Test fun privateAndLongContextRespectPromptLimits() {
        val snap = ScreenContextSnapshot(draftText = "secret", dialogText = "long".repeat(200), recentHistory = listOf("end"))
        assertEquals("", snap.copy(blockedByPrivacy = true).formatForPrompt(300))
        assertEquals("…", snap.formatForPrompt(1))
        assertEquals(300, snap.formatForPrompt(300).length)
        assertTrue(snap.formatForPrompt(300).endsWith("end"))
    }

    @Test fun failedWriteRetainsPreviousFileAndRemovesStagingFile() {
        val dest = temp.newFile("last.wav")
        dest.writeText("previous")
        assertThrows(IOException::class.java) {
            dest.replaceContents { stream ->
                stream.write("partial".toByteArray())
                throw IOException("disk full")
            }
        }
        assertEquals("previous", dest.readText())
        assertEquals(listOf("last.wav"), temp.root.list()?.toList())
        dest.replaceContents { it.write("complete".toByteArray()) }
        assertEquals("complete", dest.readText())
        assertEquals(listOf("last.wav"), temp.root.list()?.toList())
    }

    @Test fun localDiagnosticsDoNotIncludeResponseBodiesOrSecrets() {
        AppDiagnostics.clear()
        val e = IOException("secret-response", IllegalArgumentException("secret-token"))
        AppDiagnostics.logError("read", e)
        val report = AppDiagnostics.crashSummary(e) + AppDiagnostics.logs.value.joinToString()
        assertFalse(report.contains("secret"))
        assertTrue(report.contains("IOException"))
    }
}
