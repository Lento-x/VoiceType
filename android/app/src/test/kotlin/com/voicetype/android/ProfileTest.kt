package com.voicetype.android

import com.voicetype.android.data.*
import com.voicetype.android.transcriber.*
import com.voicetype.android.ui.CatalogCache
import com.voicetype.android.ui.ModelDraft
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ProfileTest {
    private val original = VoiceTypeConfig(deepseekApiKey = "old-key", bailianApiKey = "bailian-test")

    @Test fun profilesRoundTripAcrossSelectionAndChanges() {
        val first = ModelDraft(original).newCustom().withKey("sec-a").withAddress("https://one.test/v1/audio/transcriptions")
            .updateCustom { it.copy(name = "甲", model = "audio-a") }
        val second = first.newCustom().withKey("sec-b").withAddress("https://two.test/chat/completions")
            .updateCustom { it.copy(name = "乙", model = "audio-b", polishModel = "text-b") }
        assertNull(second.validationError(original))
        val saved = second.applyTo(original.copy(masterEnabled = false, autoReconnectAccessibility = false))
        assertFalse(saved.masterEnabled)
        assertFalse(saved.autoReconnectAccessibility)
        assertEquals("乙", saved.providerName)
        assertEquals("sec-b", saved.activeApiKey())
        assertEquals("old-key", saved.activeApiKey(ProviderType.DEEPSEEK))
        assertEquals("https://two.test/", saved.activeCustom?.baseUrl)
        assertEquals(AudioRoute.CHAT, saved.activeCustom?.route)
        assertNotEquals(first.customId, second.customId)
        val loaded = readVoiceTypeConfig(mapOf(
            "provider" to "custom", "custom_provider_id" to second.customId,
            "custom_providers" to encodeProfiles(saved.customProviders),
        ))
        assertEquals(saved.customProviders, loaded.customProviders)
        assertEquals("sec-b", loaded.activeApiKey())
        val picked = ModelDraft(loaded).copy(customId = first.customId)
        assertTrue(picked.matchesSaved(loaded))
        assertEquals("sec-a", picked.keyFor(ProviderType.CUSTOM))
        assertEquals(AudioRoute.FILE, picked.custom?.route)
        val renamed = picked.updateCustom { it.copy(name = "甲改名") }
        assertEquals(first.customId, renamed.customId)
        assertEquals("甲改名", renamed.applyTo(loaded).providerName)
        val left = renamed.removeCustom()
        assertEquals("乙", left.applyTo(saved).providerName)
        assertEquals(ProviderType.DEEPSEEK, left.removeCustom().provider)
        assertEquals(0, left.removeCustom().profiles.size)
        for (value in listOf(loaded, picked, saved.activeCustom)) {
            assertFalse(value.toString().contains("sec-"))
        }
    }

    @Test fun validateNamesModelsAndAllEndpoints() {
        val one = ModelDraft(original).newCustom()
        assertNotNull(one.validationError(original))
        val addressed = one.withAddress("https://example.test")
        assertNotNull(addressed.validationError(original))
        val ok = addressed.updateCustom { it.copy(model = "provider-id") }
        assertNull(ok.validationError(original))
        for (name in listOf("", "DEEPSEEK", "阿里云百炼", "x".repeat(41))) {
            assertNotNull(ok.updateCustom { it.copy(name = name) }.validationError(original))
        }
        val duplicate = ok.newCustom().updateCustom { it.copy(name = ok.custom!!.name) }
        assertTrue(duplicate.validationError(original)!!.contains("已使用"))
        for (url in listOf("", "http://other", "https:host", "https:///host", "https://h:bad",
                "https://h:0", "https://h/?query", "https://h/#key", "https://a@h", "https://host\\path",
                "https://some host", "https://user:pass@bad.test")) {
            assertNull(url, providerBase(ProviderType.CUSTOM, url))
        }
        assertEquals("https://studio.test", providerBase(ProviderType.GEMINI, "https://studio.test/v1beta/interactions"))
        assertEquals("https://asr.test/compatible-mode/v1", providerBase(ProviderType.BAILIAN, "https://asr.test/api/v1/models/"))
        assertEquals("https://ds.test", providerBase(ProviderType.DEEPSEEK, "https://ds.test/v1/tools/asr"))
        assertEquals("https://a.test/team/v2", providerBase(ProviderType.CUSTOM, "https://a.test/team/v2/chat/completions"))
        assertEquals("https://a.test/v1", providerBase(ProviderType.CUSTOM, "https://a.test"))
        for (suffix in listOf("/", "/chat/completions/", "/audio/transcriptions", "/models")) {
            assertEquals("https://a.test/", providerBase(ProviderType.CUSTOM, "https://a.test" + suffix))
        }
        assertEquals("https://generativelanguage.googleapis.com", readVoiceTypeConfig(emptyMap<String, Any>()).geminiBaseUrl)
        assertEquals("https://proxy.test", ModelDraft(original).copy(geminiUrl = "https://proxy.test/v1beta/models").applyTo(original).geminiBaseUrl)
    }

    @Test fun corruptOrMissingProfilesNeverPickAnotherSecret() {
        for (json in listOf("broken", "{}", "null", "[]", """[null,{},{"id":""}]""")) {
            val result = readVoiceTypeConfig(mapOf(
                "provider" to "custom", "custom_providers" to json, "custom_provider_id" to "missing",
                "deepseek_api_key" to "do-not-use",
            ))
            assertFalse(result.hasApiKey())
            assertThrows(TranscriptionException::class.java) { TranscriberFactory.create(result) }
        }
        val raw = JSONArray()
            .put(JSONObject().put("id", "a").put("api_key", "keep"))
            .put(JSONObject().put("id", "a").put("api_key", "discard"))
            .put(JSONObject().put("id", "b").put("audio_mode", "unsupported"))
        assertEquals("keep", decodeProfiles(raw.toString()).single().apiKey)
    }

    @Test fun cacheAndAutomaticQueriesAreProfileAndCredentialSpecific() {
        val draft = ModelDraft(original)
        val cache = CatalogCache()
        val catalog = ModelCatalog(listOf("one"), emptyList(), listOf("one"))
        cache.put(draft, catalog)
        assertSame(catalog, cache.get(draft))
        assertTrue(draft.matchesSaved(original))
        for (edited in listOf(draft.withAddress("https://other.test"), draft.withKey("draft"),
                draft.newCustom().withKey(draft.deepseekKey).withAddress(draft.address))) {
            assertNull(cache.get(edited))
            assertFalse(edited.matchesSaved(original))
        }
        cache.forget(draft.selectedId)
        assertNull(cache.get(draft))
    }

    @Test fun pendingRecordingsDoNotSilentlyChangeRecipients() {
        assertTrue(original.sameDestination(original.copy(bailianApiKey = "inactive", showEdgeHandle = true)))
        assertFalse(original.sameDestination(original.copy(provider = ProviderType.BAILIAN)))
        assertFalse(original.sameDestination(original.copy(deepseekApiKey = "other-account")))
        assertFalse(original.sameDestination(original.copy(deepseekBaseUrl = "https://other.test")))
        val one = ModelDraft(original).newCustom().withAddress("https://one.test").withKey("test")
            .updateCustom { it.copy(model = "stt") }.applyTo(original)
        val rename = ModelDraft(one).updateCustom { it.copy(name = "改名") }.applyTo(one)
        assertTrue(one.sameDestination(rename))
        val two = ModelDraft(one).newCustom().withAddress("https://two.test").withKey("test")
            .updateCustom { it.copy(model = "stt") }.applyTo(one)
        assertFalse(one.sameDestination(two))
        assertFalse(one.sameDestination(ModelDraft(one).updateCustom { it.copy(route = AudioRoute.CHAT) }.applyTo(one)))
    }
}
