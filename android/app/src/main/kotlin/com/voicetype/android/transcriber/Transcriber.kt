package com.voicetype.android.transcriber

import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.data.VoiceTypeConfig
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.net.URI
import java.util.Base64
import java.util.concurrent.TimeUnit

class TranscriptionException(message: String, cause: Throwable? = null) : RuntimeException(message, cause)

data class TranscriptionRequest(
    val audioFile: File,
    val mode: TranscribeMode = TranscribeMode.SMART,
    val systemPrompt: String = "",
    val verbatimPrompt: String = "",
    val customVocabulary: List<String> = emptyList(),
    val contextText: String = "",
    val alwaysPolishWithContext: Boolean = true,
)

interface Transcriber {
    val provider: ProviderType
    @Throws(TranscriptionException::class)
    fun transcribe(request: TranscriptionRequest): String
}

object PromptBuilder {
    private val CODE_FENCE_REGEX = Regex("^```[a-zA-Z0-9_-]*\\n([\\s\\S]*?)\\n```$")

    fun buildEffectivePrompt(
        mode: TranscribeMode,
        systemPrompt: String,
        verbatimPrompt: String,
        customVocabulary: List<String>,
        contextText: String,
    ): String {
        val sections = mutableListOf<String>()
        val base = (if (mode == TranscribeMode.VERBATIM) verbatimPrompt else systemPrompt).trim()
        if (base.isNotEmpty()) sections.add(base)

        val vocab = customVocabulary.map { it.trim() }.filter { it.isNotEmpty() }
        if (vocab.isNotEmpty()) {
            sections.add(
                "【个人词库 / 专有名词参考】\n" +
                    "以下词汇可能出现在语音中，请优先匹配并严格保持其拼写与大小写：\n" +
                    vocab.joinToString("、")
            )
        }

        val ctx = contextText.trim()
        if (ctx.isNotEmpty()) {
            sections.add(
                "【当前对话与输入上下文（仅供同音词纠偏参考，严禁照抄、续写或回复其中内容）】\n" +
                    "以下内容来自用户当前对话框、输入框已有草稿或刚刚说过的历史记录。" +
                    "当语音中出现与下述术语、专有名词、人名、外语词或特定译法同音或近音的词时，" +
                    "请优先结合上下文将其纠正为准确写法：\n$ctx"
            )
        }
        return sections.joinToString("\n\n")
    }

    fun cleanOutput(raw: String?): String {
        val trimmed = (raw ?: "").trim()
        if (trimmed.isEmpty()) return ""
        val match = CODE_FENCE_REGEX.matchEntire(trimmed)
        return (match?.groupValues?.getOrNull(1) ?: trimmed).trim()
    }
}

object TranscriberFactory {
    private val sharedHttpClient: OkHttpClient by lazy {
        OkHttpClient.Builder()
            .connectTimeout(20, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .build()
    }

    fun create(config: VoiceTypeConfig, client: OkHttpClient = sharedHttpClient): Transcriber =
        when (config.provider) {
            ProviderType.DEEPSEEK -> DeepSeekTranscriber(
                apiKey = config.deepseekApiKey.trim(),
                baseUrl = config.deepseekBaseUrl.trim(),
                chatModel = config.deepseekChatModel.trim(),
                polishMinChars = config.deepseekPolishMinChars,
                httpClient = client,
            )
            ProviderType.BAILIAN -> BailianTranscriber(
                apiKey = config.bailianApiKey.trim(),
                baseUrl = config.bailianBaseUrl.trim(),
                model = config.bailianModel.trim(),
                language = config.bailianLanguage.trim(),
                polishModel = config.bailianPolishModel.trim(),
                httpClient = client,
            )
            ProviderType.GEMINI -> GeminiTranscriber(
                apiKey = config.geminiApiKey.trim(),
                model = config.geminiModel.trim(),
                httpClient = client,
            )
        }
}

private val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
private val WAV_MEDIA_TYPE = "audio/wav".toMediaType()

/** DeepSeek 两阶段后端：/v1/tools/asr 获取逐字稿 + 超过阈值或有上下文时 deepseek-chat 润色纠偏。 */
class DeepSeekTranscriber(
    private val apiKey: String,
    baseUrl: String = "https://api.deepseek.com",
    private val chatModel: String = "deepseek-chat",
    private val polishMinChars: Int = 15,
    private val httpClient: OkHttpClient,
) : Transcriber {
    override val provider: ProviderType = ProviderType.DEEPSEEK
    private val normalizedBase = baseUrl.ifBlank { "https://api.deepseek.com" }.trimEnd('/')

    override fun transcribe(request: TranscriptionRequest): String {
        if (apiKey.isBlank()) throw TranscriptionException("未填写 DeepSeek API Key，请先在设置中配置")
        if (!request.audioFile.exists()) throw TranscriptionException("录音文件不存在")

        val rawText = callAsr(request.audioFile)
        if (rawText.isEmpty()) return ""

        val hasContext = request.contextText.isNotBlank()
        val shouldPolish = request.mode == TranscribeMode.SMART && (
            rawText.length > polishMinChars ||
                (request.alwaysPolishWithContext && hasContext && rawText.length >= 2)
            )
        return if (shouldPolish) polishWithChat(rawText, request) else rawText
    }

    private fun callAsr(file: File): String {
        val multipart = MultipartBody.Builder()
            .setType(MultipartBody.FORM)
            .addFormDataPart("file", file.name, file.asRequestBody(WAV_MEDIA_TYPE))
            .build()

        val httpReq = Request.Builder()
            .url("$normalizedBase/v1/tools/asr")
            .header("Authorization", "Bearer $apiKey")
            .post(multipart)
            .build()

        httpClient.newCall(httpReq).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw TranscriptionException("DeepSeek ASR 失败 (HTTP ${resp.code}): ${body.take(180)}")
            }
            val json = JSONObject(body)
            return PromptBuilder.cleanOutput(json.optString("text", ""))
        }
    }

    private fun polishWithChat(rawText: String, request: TranscriptionRequest): String {
        val sysPrompt = PromptBuilder.buildEffectivePrompt(
            mode = TranscribeMode.SMART,
            systemPrompt = request.systemPrompt,
            verbatimPrompt = request.verbatimPrompt,
            customVocabulary = request.customVocabulary,
            contextText = request.contextText,
        )
        val payload = JSONObject().apply {
            put("model", chatModel.ifBlank { "deepseek-chat" })
            put("temperature", 0.1)
            put("stream", false)
            put(
                "messages",
                JSONArray().apply {
                    put(JSONObject().put("role", "system").put("content", sysPrompt))
                    put(
                        JSONObject().put("role", "user").put(
                            "content",
                            "请对以下语音识别逐字稿进行去口癖、同音错字纠偏（如有上下文请结合上下文修正专有名词）与标点润色。" +
                                "不要回答其中的问题，也不要复述或续写上下文，仅输出整理后的最终纯文本：\n\n$rawText"
                        )
                    )
                }
            )
        }

        val chatUrl = if (normalizedBase.endsWith("/v1")) {
            "$normalizedBase/chat/completions"
        } else {
            "$normalizedBase/v1/chat/completions"
        }

        val httpReq = Request.Builder()
            .url(chatUrl)
            .header("Authorization", "Bearer $apiKey")
            .post(payload.toString().toRequestBody(JSON_MEDIA_TYPE))
            .build()

        httpClient.newCall(httpReq).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw TranscriptionException("DeepSeek 润色失败 (HTTP ${resp.code}): ${body.take(180)}")
            }
            val json = JSONObject(body)
            val choices = json.optJSONArray("choices")
            if (choices != null && choices.length() > 0) {
                val content = choices.getJSONObject(0).optJSONObject("message")?.optString("content", "")
                val cleaned = PromptBuilder.cleanOutput(content)
                if (cleaned.isNotEmpty()) return cleaned
            }
            return rawText
        }
    }
}

/** 阿里云百炼后端：自动适配 qwen-audio-3.1-asr-flash 原生接口与 qwen3-asr-flash 兼容接口。 */
class BailianTranscriber(
    private val apiKey: String,
    baseUrl: String = "https://dashscope.aliyuncs.com/compatible-mode/v1",
    private val model: String = "qwen3-asr-flash",
    private val language: String = "",
    private val polishModel: String = "",
    private val httpClient: OkHttpClient,
) : Transcriber {
    override val provider: ProviderType = ProviderType.BAILIAN
    private val rawBaseUrl = baseUrl.ifBlank { "https://dashscope.aliyuncs.com/compatible-mode/v1" }.trimEnd('/')

    override fun transcribe(request: TranscriptionRequest): String {
        if (apiKey.isBlank()) throw TranscriptionException("未填写阿里云百炼 API Key，请先在设置中配置")
        if (!request.audioFile.exists()) throw TranscriptionException("录音文件不存在")

        val b64 = Base64.getEncoder().encodeToString(request.audioFile.readBytes())
        val dataUri = "data:audio/wav;base64,$b64"
        val effectivePrompt = PromptBuilder.buildEffectivePrompt(
            mode = request.mode,
            systemPrompt = request.systemPrompt,
            verbatimPrompt = request.verbatimPrompt,
            customVocabulary = request.customVocabulary,
            contextText = request.contextText,
        )

        val useNative = rawBaseUrl.contains("/api/v1/services/aigc/multimodal-generation/generation") ||
            model.lowercase().startsWith("qwen-audio")

        var text = if (useNative) {
            callNative(request, dataUri, effectivePrompt)
        } else {
            callCompatible(dataUri, effectivePrompt)
        }

        if (text.isNotEmpty() && request.mode == TranscribeMode.SMART && polishModel.isNotBlank()) {
            text = polishWithCompatibleModel(text, effectivePrompt)
        }
        return text
    }

    private fun deriveOrigin(): String = try {
        val u = URI(rawBaseUrl)
        val port = if (u.port > 0) ":${u.port}" else ""
        "${u.scheme}://${u.host}$port"
    } catch (_: Exception) {
        "https://dashscope.aliyuncs.com"
    }

    private fun callNative(request: TranscriptionRequest, dataUri: String, systemPrompt: String): String {
        val url = if (rawBaseUrl.contains("/api/v1/services/aigc/multimodal-generation/generation")) {
            rawBaseUrl
        } else {
            "${deriveOrigin()}/api/v1/services/aigc/multimodal-generation/generation"
        }

        val messages = JSONArray().apply {
            if (systemPrompt.isNotBlank()) {
                put(
                    JSONObject().put("role", "system").put(
                        "content",
                        JSONArray().put(JSONObject().put("text", systemPrompt))
                    )
                )
            }
            put(
                JSONObject().put("role", "user").put(
                    "content",
                    JSONArray().put(JSONObject().put("audio", dataUri))
                )
            )
        }

        val asrOptions = JSONObject().put("enable_itn", true).apply {
            if (language.isNotBlank()) put("language", language)
        }
        val params = JSONObject()
            .put("format", "wav")
            .put("disfluency_removal_enabled", request.mode == TranscribeMode.SMART)
            .put("asr_options", asrOptions)

        val payload = JSONObject()
            .put("model", model.ifBlank { "qwen-audio-3.1-asr-flash" })
            .put("input", JSONObject().put("messages", messages))
            .put("parameters", params)

        val httpReq = Request.Builder()
            .url(url)
            .header("Authorization", "Bearer $apiKey")
            .post(payload.toString().toRequestBody(JSON_MEDIA_TYPE))
            .build()

        httpClient.newCall(httpReq).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            if (resp.code == 400 && body.contains("ASR_RESPONSE_HAVE_NO_WORDS")) {
                return ""
            }
            if (!resp.isSuccessful) {
                throw TranscriptionException("阿里云百炼失败 (HTTP ${resp.code}): ${body.take(180)}")
            }
            val json = JSONObject(body)
            if (json.has("code") && json.optString("code").isNotBlank()) {
                val msg = json.optString("message", "")
                if (msg.contains("ASR_RESPONSE_HAVE_NO_WORDS")) return ""
                throw TranscriptionException("阿里云百炼报错 (${json.optString("code")}): $msg")
            }
            return PromptBuilder.cleanOutput(extractNativeText(json))
        }
    }

    private fun callCompatible(dataUri: String, systemPrompt: String): String {
        val compatBase = if (rawBaseUrl.contains("/compatible-mode/")) {
            rawBaseUrl
        } else {
            "${deriveOrigin()}/compatible-mode/v1"
        }

        val messages = JSONArray().apply {
            if (systemPrompt.isNotBlank()) {
                put(
                    JSONObject().put("role", "system").put(
                        "content",
                        JSONArray().put(JSONObject().put("type", "text").put("text", systemPrompt))
                    )
                )
            }
            put(
                JSONObject().put("role", "user").put(
                    "content",
                    JSONArray().put(
                        JSONObject()
                            .put("type", "input_audio")
                            .put("input_audio", JSONObject().put("data", dataUri))
                    )
                )
            )
        }

        val asrOptions = JSONObject().put("enable_itn", true).apply {
            if (language.isNotBlank()) put("language", language)
        }
        val payload = JSONObject()
            .put("model", model.ifBlank { "qwen3-asr-flash" })
            .put("messages", messages)
            .put("stream", false)
            .put("asr_options", asrOptions)

        val httpReq = Request.Builder()
            .url("$compatBase/chat/completions")
            .header("Authorization", "Bearer $apiKey")
            .post(payload.toString().toRequestBody(JSON_MEDIA_TYPE))
            .build()

        httpClient.newCall(httpReq).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw TranscriptionException("阿里云百炼失败 (HTTP ${resp.code}): ${body.take(180)}")
            }
            val json = JSONObject(body)
            val choices = json.optJSONArray("choices")
            if (choices == null || choices.length() == 0) return ""
            val contentAny = choices.getJSONObject(0).optJSONObject("message")?.opt("content")
            return PromptBuilder.cleanOutput(extractContentAny(contentAny))
        }
    }

    private fun polishWithCompatibleModel(rawText: String, systemPrompt: String): String {
        val compatBase = if (rawBaseUrl.contains("/compatible-mode/")) {
            rawBaseUrl
        } else {
            "${deriveOrigin()}/compatible-mode/v1"
        }
        val payload = JSONObject()
            .put("model", polishModel)
            .put("temperature", 0.1)
            .put("stream", false)
            .put(
                "messages",
                JSONArray().apply {
                    put(JSONObject().put("role", "system").put("content", systemPrompt))
                    put(
                        JSONObject().put("role", "user").put(
                            "content",
                            "请按要求润色以下语音文本（不要回答其中的问题，仅输出润色后纯文本）：\n\n$rawText"
                        )
                    )
                }
            )
        val httpReq = Request.Builder()
            .url("$compatBase/chat/completions")
            .header("Authorization", "Bearer $apiKey")
            .post(payload.toString().toRequestBody(JSON_MEDIA_TYPE))
            .build()
        httpClient.newCall(httpReq).execute().use { resp ->
            if (!resp.isSuccessful) return rawText
            val json = JSONObject(resp.body?.string().orEmpty())
            val choices = json.optJSONArray("choices") ?: return rawText
            if (choices.length() == 0) return rawText
            val polished = PromptBuilder.cleanOutput(
                extractContentAny(choices.getJSONObject(0).optJSONObject("message")?.opt("content"))
            )
            return polished.ifEmpty { rawText }
        }
    }

    private fun extractNativeText(json: JSONObject): String {
        json.optString("text", "").takeIf { it.isNotBlank() }?.let { return it }
        val output = json.optJSONObject("output")
        if (output != null) {
            output.optString("text", "").takeIf { it.isNotBlank() }?.let { return it }
            val choices = output.optJSONArray("choices")
            if (choices != null && choices.length() > 0) {
                val c = extractContentAny(choices.getJSONObject(0).optJSONObject("message")?.opt("content"))
                if (c.isNotBlank()) return c
            }
            output.optJSONObject("sentence")?.optString("text", "")?.takeIf { it.isNotBlank() }?.let { return it }
        }
        json.optJSONObject("sentence")?.optString("text", "")?.takeIf { it.isNotBlank() }?.let { return it }
        return ""
    }

    private fun extractContentAny(content: Any?): String = when (content) {
        is String -> content
        is JSONArray -> buildString {
            for (i in 0 until content.length()) {
                val obj = content.optJSONObject(i)
                val t = obj?.optString("text", "")
                if (!t.isNullOrEmpty()) append(t)
            }
        }
        else -> ""
    }
}

/** Google Gemini 后端（Interactions REST API，默认 gemini-helium 一步听写润色）。 */
class GeminiTranscriber(
    private val apiKey: String,
    private val model: String = "gemini-helium",
    private val endpointUrl: String = "https://generativelanguage.googleapis.com/v1beta/interactions",
    private val httpClient: OkHttpClient,
) : Transcriber {
    override val provider: ProviderType = ProviderType.GEMINI

    override fun transcribe(request: TranscriptionRequest): String {
        if (apiKey.isBlank()) throw TranscriptionException("未填写 Google Gemini API Key，请先在设置中配置")
        if (!request.audioFile.exists()) throw TranscriptionException("录音文件不存在")

        val b64 = Base64.getEncoder().encodeToString(request.audioFile.readBytes())
        val targetModel = model.ifBlank { "gemini-helium" }
        val payload = if (targetModel.startsWith("gemini-transcribe")) {
            buildDedicatedTranscribePayload(targetModel, b64, request)
        } else {
            buildMultimodalPayload(targetModel, b64, request)
        }

        val httpReq = Request.Builder()
            .url(endpointUrl)
            .header("x-goog-api-key", apiKey)
            .post(payload.toString().toRequestBody(JSON_MEDIA_TYPE))
            .build()

        httpClient.newCall(httpReq).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw TranscriptionException("Gemini 请求失败 (HTTP ${resp.code}): ${body.take(180)}")
            }
            return PromptBuilder.cleanOutput(extractInteractionText(JSONObject(body)))
        }
    }

    private fun buildMultimodalPayload(targetModel: String, audioB64: String, request: TranscriptionRequest): JSONObject {
        val sysPrompt = PromptBuilder.buildEffectivePrompt(
            mode = request.mode,
            systemPrompt = request.systemPrompt,
            verbatimPrompt = request.verbatimPrompt,
            customVocabulary = request.customVocabulary,
            contextText = request.contextText,
        )
        val userInstruction = if (request.mode == TranscribeMode.VERBATIM) {
            "请忠实逐字转写这段音频，仅输出转写文本。"
        } else {
            "请转写并按系统指令润色这段音频，仅输出最终可粘贴的纯文本。"
        }
        return JSONObject()
            .put("model", targetModel)
            .put("system_instruction", sysPrompt)
            .put("store", false)
            .put(
                "input",
                JSONArray()
                    .put(JSONObject().put("type", "text").put("text", userInstruction))
                    .put(
                        JSONObject()
                            .put("type", "audio")
                            .put("data", audioB64)
                            .put("mime_type", "audio/wav")
                    )
            )
    }

    private fun buildDedicatedTranscribePayload(
        targetModel: String,
        audioB64: String,
        request: TranscriptionRequest,
    ): JSONObject {
        val tConfig = JSONObject().put("mode", if (request.mode == TranscribeMode.SMART) "smart" else "verbatim")
        val vocab = request.customVocabulary.map { it.trim() }.filter { it.isNotEmpty() }.take(1000)
        if (vocab.isNotEmpty()) {
            tConfig.put("custom_vocabulary", JSONArray(vocab))
        }
        return JSONObject()
            .put("model", targetModel)
            .put("store", false)
            .put(
                "input",
                JSONArray().put(
                    JSONObject()
                        .put("type", "audio")
                        .put("data", audioB64)
                        .put("mime_type", "audio/wav")
                )
            )
            .put("generation_config", JSONObject().put("transcription_config", tConfig))
    }

    private fun extractInteractionText(json: JSONObject): String {
        json.optString("output_text", "").takeIf { it.isNotBlank() }?.let { return it }
        // Interactions API steps 数组：提取尾部连续 model_output 中的 text 内容
        val steps = json.optJSONArray("steps")
        if (steps != null && steps.length() > 0) {
            val parts = mutableListOf<String>()
            for (i in steps.length() - 1 downTo 0) {
                val step = steps.optJSONObject(i) ?: continue
                if (step.optString("type") == "model_output") {
                    val content = step.optJSONArray("content") ?: continue
                    val stepTexts = mutableListOf<String>()
                    for (j in 0 until content.length()) {
                        val item = content.optJSONObject(j) ?: continue
                        if (item.optString("type") == "text") {
                            item.optString("text", "").takeIf { it.isNotEmpty() }?.let { stepTexts.add(it) }
                        }
                    }
                    if (stepTexts.isNotEmpty()) {
                        parts.add(0, stepTexts.joinToString(""))
                    }
                } else if (parts.isNotEmpty()) {
                    break
                }
            }
            if (parts.isNotEmpty()) return parts.joinToString("")
        }
        // 兼容 outputs 字段
        val outputs = json.optJSONArray("outputs")
        if (outputs != null) {
            val parts = mutableListOf<String>()
            for (i in 0 until outputs.length()) {
                val item = outputs.optJSONObject(i) ?: continue
                if (item.optString("type") == "text") {
                    item.optString("text", "").takeIf { it.isNotEmpty() }?.let { parts.add(it) }
                }
            }
            if (parts.isNotEmpty()) return parts.joinToString("")
        }
        return ""
    }
}
