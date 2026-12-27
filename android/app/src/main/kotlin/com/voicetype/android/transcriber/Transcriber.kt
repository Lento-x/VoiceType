package com.voicetype.android.transcriber

import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.data.bailianRoutes
import com.voicetype.android.data.providerBase
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.ensureActive
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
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
    val progress: ((Int, Int) -> Unit)? = null,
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
            .readTimeout(90, TimeUnit.SECONDS)
            .writeTimeout(90, TimeUnit.SECONDS)
            .build()
    }

    fun cancelOngoingRequests() {
        sharedHttpClient.dispatcher.cancelAll()
    }

    fun create(config: VoiceTypeConfig, client: OkHttpClient = sharedHttpClient, owner: Job? = null): Transcriber {
        // Do not follow redirects with a recording or a custom authentication header.
        val guardedClient = client.newBuilder().followRedirects(false).followSslRedirects(false).addInterceptor { chain ->
            owner?.ensureActive() // 包括第一次请求返回后才发起的二段润色
            chain.proceed(chain.request())
        }.build()
        return when (config.provider) {
            ProviderType.DEEPSEEK -> DeepSeekTranscriber(
                apiKey = config.deepseekApiKey.trim(),
                baseUrl = config.deepseekBaseUrl.trim(),
                chatModel = config.deepseekChatModel.trim(),
                polishMinChars = config.deepseekPolishMinChars,
                httpClient = guardedClient,
            )
            ProviderType.BAILIAN -> BailianTranscriber(
                apiKey = config.bailianApiKey.trim(),
                baseUrl = config.bailianBaseUrl.trim(),
                model = config.bailianModel.trim(),
                language = config.bailianLanguage.trim(),
                polishModel = config.bailianPolishModel.trim(),
                httpClient = guardedClient,
            )
            ProviderType.GEMINI -> GeminiTranscriber(
                apiKey = config.geminiApiKey.trim(),
                model = config.geminiModel.trim(),
                endpointUrl = (providerBase(ProviderType.GEMINI, config.geminiBaseUrl)
                    ?: throw TranscriptionException("请检查 Gemini 接口地址")) + "/v1beta/interactions",
                httpClient = guardedClient,
            )
            ProviderType.CUSTOM -> CompatibleTranscriber(
                config.activeCustom ?: throw TranscriptionException("请重新选择自定义供应商"),
                guardedClient,
            )
        }
    }
}

internal val JSON_MEDIA_TYPE = "application/json; charset=utf-8".toMediaType()
internal val WAV_MEDIA_TYPE = "audio/wav".toMediaType()

// 只把实际字符串作为可粘贴的文本。显式空串代表静音，字段缺失时保留重试机会。
internal fun parseResponse(body: String, source: String): JSONObject = try {
    JSONObject(body)
} catch (_: org.json.JSONException) {
    // 原始解析异常可能包含整个响应、转写原文和错误详情，不传入诊断日志。
    throw TranscriptionException("$source 返回格式异常")
}

private fun JSONObject.textValue(key: String = "text"): String? = opt(key) as? String

private fun extractContent(content: Any?): String? = when (content) {
    is String -> content
    is JSONArray -> (0 until content.length()).mapNotNull {
        content.optJSONObject(it)?.textValue()
    }.takeIf { it.isNotEmpty() }?.joinToString("")
    else -> null
}

internal fun JSONObject.choiceText(): String? =
    extractContent(optJSONArray("choices")?.optJSONObject(0)?.optJSONObject("message")?.opt("content"))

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

        val rawText = transcribeInParts(request, ::callAsr)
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
            .addFormDataPart("file", "recording.wav", file.asRequestBody(WAV_MEDIA_TYPE))
            .build()

        val httpReq = Request.Builder()
            .url("${normalizedBase.removeSuffix("/v1")}/v1/tools/asr")
            .header("Authorization", "Bearer $apiKey")
            .post(multipart)
            .build()

        httpClient.newCall(httpReq).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) {
                throw httpError("DeepSeek ASR", resp.code)
            }
            val json = parseResponse(body, "DeepSeek ASR")
            val text = json.opt("text") as? String ?: throw TranscriptionException("DeepSeek ASR 缺少转写文本")
            return PromptBuilder.cleanOutput(text)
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

        // 二阶段润色降级保护：若一阶段 ASR 已成功拿到逐字稿，但二阶段润色超时/报错，自动保底返回逐字稿，绝不让用户白说！
        return try {
            httpClient.newCall(httpReq).execute().use { resp ->
                if (!resp.isSuccessful) return rawText
                val body = resp.body?.string().orEmpty()
                val json = JSONObject(body)
                if (json.optJSONArray("choices")?.optJSONObject(0)?.optString("finish_reason") == "length") return rawText
                PromptBuilder.cleanOutput(json.choiceText()).ifEmpty { rawText }
            }
        } catch (e: CancellationException) {
            throw e
        } catch (_: Exception) {
            rawText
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

    override fun transcribe(request: TranscriptionRequest): String =
        transcribeInParts(request) { transcribePart(request.copy(audioFile = it)) }

    private fun transcribePart(request: TranscriptionRequest): String {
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
            text = try {
                polishWithCompatibleModel(text, effectivePrompt)
            } catch (e: CancellationException) {
                throw e
            } catch (_: Exception) {
                text // 可选的二段接口超时、断网或返回非 JSON 时保留一段转写
            }
        }
        return text
    }

    private val routes by lazy {
        bailianRoutes(rawBaseUrl) ?: throw TranscriptionException("请检查百炼的接口地址")
    }

    private fun callNative(request: TranscriptionRequest, dataUri: String, systemPrompt: String): String {
        val url = "${routes.native}/services/aigc/multimodal-generation/generation"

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
                throw httpError("阿里云百炼", resp.code)
            }
            val json = parseResponse(body, "百炼")
            if (!json.isNull("code") && json.optString("code").isNotBlank()) {
                val msg = json.optString("message", "")
                if (json.optString("code") == "ASR_RESPONSE_HAVE_NO_WORDS" || msg.contains("ASR_RESPONSE_HAVE_NO_WORDS")) return ""
                throw TranscriptionException("百炼接口返回错误，请检查密钥、模型与额度")
            }
            return PromptBuilder.cleanOutput(extractNativeText(json))
        }
    }

    private fun callCompatible(dataUri: String, systemPrompt: String): String {
        val compatBase = routes.compatible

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
                if (resp.code == 400 && body.contains("ASR_RESPONSE_HAVE_NO_WORDS")) return ""
                throw httpError("阿里云百炼", resp.code)
            }
            val json = parseResponse(body, "百炼")
            if (json.textValue("code") == "ASR_RESPONSE_HAVE_NO_WORDS" ||
                json.textValue("message")?.contains("ASR_RESPONSE_HAVE_NO_WORDS") == true) return ""
            return PromptBuilder.cleanOutput(json.choiceText() ?: throw TranscriptionException("百炼未返回转写结果"))
        }
    }

    private fun polishWithCompatibleModel(rawText: String, systemPrompt: String): String {
        val compatBase = routes.compatible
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
            val polished = PromptBuilder.cleanOutput(json.choiceText())
            return polished.ifEmpty { rawText }
        }
    }

    private fun extractNativeText(json: JSONObject): String {
        val output = json.optJSONObject("output")
        val candidates = listOfNotNull(
            json.textValue(), output?.textValue(), output?.choiceText(),
            output?.optJSONObject("sentence")?.textValue(), extractContent(output?.optJSONArray("transcripts")),
            json.optJSONObject("sentence")?.textValue(),
        )
        if (candidates.isEmpty()) throw TranscriptionException("百炼未返回转写结果")
        return candidates.firstOrNull { it.isNotBlank() }.orEmpty()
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

    override fun transcribe(request: TranscriptionRequest): String =
        transcribeInParts(request) { transcribePart(request.copy(audioFile = it)) }

    private fun transcribePart(request: TranscriptionRequest): String {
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
                throw httpError("Gemini", resp.code)
            }
            return PromptBuilder.cleanOutput(extractInteractionText(parseResponse(body, "Gemini")))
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
        val direct = json.textValue("output_text")
        if (!direct.isNullOrBlank()) return direct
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
                            item.textValue()?.let { stepTexts.add(it) }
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
                    item.textValue()?.let { parts.add(it) }
                }
            }
            if (parts.isNotEmpty()) return parts.joinToString("")
        }
        return direct ?: throw TranscriptionException("Gemini 未返回转写文本")
    }
}
