package com.voicetype.android.data

import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

enum class AudioRoute(val id: String, val label: String) {
    FILE("transcriptions", "文件转写"),
    CHAT("chat", "多模态"),
}

data class CustomProvider(
    val id: String = UUID.randomUUID().toString(),
    val name: String,
    val baseUrl: String = "",
    val apiKey: String = "",
    val model: String = "",
    val polishModel: String = "",
    val route: AudioRoute = AudioRoute.FILE,
) {
    override fun toString() = "CustomProvider(id=$id, route=$route)"

    fun withUrl(value: String): CustomProvider {
        val path = value.trim().trimEnd('/')
        val via = when {
            path.endsWith("/chat/completions") -> AudioRoute.CHAT
            path.endsWith("/audio/transcriptions") -> AudioRoute.FILE
            else -> route
        }
        return copy(baseUrl = value, route = via)
    }
}

internal fun encodeProfiles(profiles: List<CustomProvider>): String = JSONArray().apply {
    profiles.forEach { profile ->
        put(JSONObject().apply {
            put("id", profile.id)
            put("name", profile.name.trim())
            put("base_url", profile.baseUrl.trim())
            put("api_key", profile.apiKey.trim())
            put("model", profile.model.trim())
            put("polish_model", profile.polishModel.trim())
            put("audio_mode", profile.route.id)
        })
    }
}.toString()

internal fun decodeProfiles(raw: String): List<CustomProvider> {
    if (raw.isBlank()) return emptyList()
    val rows = try { JSONArray(raw) } catch (_: org.json.JSONException) { return emptyList() }
    val ids = mutableSetOf<String>()
    return buildList {
        for (i in 0 until rows.length()) {
            val row = rows.optJSONObject(i) ?: continue
            fun field(key: String) = (row.opt(key) as? String)?.trim().orEmpty()
            val id = field("id")
            val route = AudioRoute.entries.firstOrNull { it.id == field("audio_mode").ifBlank { AudioRoute.FILE.id } }
                ?: continue
            if (id.isBlank() || id.length > 80 || !ids.add(id)) continue
            add(CustomProvider(id, field("name"), field("base_url"), field("api_key"),
                field("model"), field("polish_model"), route))
        }
    }
}

internal val ProviderType.defaultAddress: String
    get() = when (this) {
        ProviderType.DEEPSEEK -> "https://api.deepseek.com"
        ProviderType.BAILIAN -> "https://dashscope.aliyuncs.com/compatible-mode/v1"
        ProviderType.GEMINI -> "https://generativelanguage.googleapis.com"
        ProviderType.CUSTOM -> ""
    }

internal data class BailianRoutes(val native: String, val compatible: String)

/** A proxy may have a tenant prefix. Keep it for the catalog, speech and text APIs. */
internal fun bailianRoutes(address: String): BailianRoutes? {
    val url = address.trim().ifBlank { ProviderType.BAILIAN.defaultAddress }.toHttpUrlOrNull() ?: return null
    val origin = url.newBuilder().encodedPath("/").query(null).fragment(null).build().toString().trimEnd('/')
    var path = url.encodedPath.trimEnd('/').removeSuffix("/services/aigc/multimodal-generation/generation")
        .removeSuffix("/chat/completions").removeSuffix("/models")
    val prefix = when {
        path.isEmpty() || path.endsWith("/api/v1") -> {
            val root = path.removeSuffix("/api/v1")
            path = "$root/compatible-mode/v1"
            root
        }
        "/compatible-mode/" in path -> path.substringBeforeLast("/compatible-mode/")
        else -> path.removeSuffix("/v1")
    }
    return BailianRoutes("$origin$prefix/api/v1", origin + path)
}

/** Accept a complete endpoint pasted from the provider's docs as well as its root. */
internal fun providerBase(type: ProviderType, address: String, allowLoopback: Boolean = false): String? {
    val raw = address.trim().ifBlank { type.defaultAddress }.trimEnd('/')
    if (!raw.startsWith("https://", true) && !(allowLoopback && raw.startsWith("http://", true))) return null
    if (raw.any { it.isWhitespace() || it.isISOControl() || it in "\\?#" }) return null
    val authority = raw.substringAfter("://").substringBefore('/')
    if (authority.isBlank() || '@' in authority || authority.endsWith(':')) return null
    val url = raw.toHttpUrlOrNull() ?: return null
    if (!url.isHttps && !(allowLoopback && url.host in setOf("localhost", "::1", "127.0.0.1"))) return null
    if (url.username.isNotEmpty() || url.password.isNotEmpty() || url.query != null || url.fragment != null) return null
    val suffixes = when (type) {
        ProviderType.DEEPSEEK -> listOf("/v1/tools/asr", "/chat/completions", "/models")
        ProviderType.BAILIAN -> listOf("/chat/completions", "/models")
        ProviderType.GEMINI -> listOf("/v1beta/interactions", "/v1beta/models", "/v1beta",
            "/v1/interactions", "/v1/models", "/v1")
        ProviderType.CUSTOM -> listOf("/audio/transcriptions", "/chat/completions", "/models")
    }
    var path = url.encodedPath.trimEnd('/')
    suffixes.firstOrNull { path.endsWith(it) }?.let { path = path.removeSuffix(it).trimEnd('/') }
    if (type == ProviderType.BAILIAN && (path.isEmpty() || path == "/api/v1")) path = "/compatible-mode/v1"
    if (type == ProviderType.CUSTOM && path.isEmpty()) {
        // An explicit root or unversioned route must stay at the root after saving.
        path = if (raw.substringAfter("://").contains('/') || address.trimEnd().endsWith('/')) "/" else "/v1"
    }
    return url.newBuilder().encodedPath("/").build().toString().trimEnd('/') + path
}
