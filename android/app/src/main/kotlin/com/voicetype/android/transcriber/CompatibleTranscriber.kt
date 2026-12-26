package com.voicetype.android.transcriber

import com.voicetype.android.data.AudioRoute
import com.voicetype.android.data.CustomProvider
import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.data.providerBase
import kotlinx.coroutines.CancellationException
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.util.Base64

/** One selected profile owns both stages. A failed optional polish preserves the transcript. */
internal class CompatibleTranscriber(
    private val profile: CustomProvider,
    private val client: OkHttpClient,
) : Transcriber {
    override val provider = ProviderType.CUSTOM
    private val base = providerBase(provider, profile.baseUrl)?.trimEnd('/')
        ?: throw TranscriptionException("请检查自定义供应商的 HTTPS 接口地址")

    override fun transcribe(request: TranscriptionRequest): String {
        val key = profile.apiKey.trim()
        if (key.isEmpty() || key.any { it.code !in 33..126 } || profile.model.isBlank())
            throw TranscriptionException("请检查自定义供应商的密钥和语音模型")
        if (!request.audioFile.isFile) throw TranscriptionException("录音文件不存在")
        val polish = request.mode == TranscribeMode.SMART && profile.polishModel.isNotBlank()
        val instruction = PromptBuilder.buildEffectivePrompt(
            request.mode, request.systemPrompt, request.verbatimPrompt, request.customVocabulary, request.contextText,
        )
        val raw = when (profile.route) {
            AudioRoute.FILE -> {
                val body = MultipartBody.Builder().setType(MultipartBody.FORM)
                    .addFormDataPart("model", profile.model.trim())
                    .addFormDataPart("file", "recording.wav", request.audioFile.asRequestBody(WAV_MEDIA_TYPE))
                    .build()
                val text = post("/audio/transcriptions", body).opt("text") as? String
                    ?: throw TranscriptionException("语音接口缺少 text 字段，请检查接口类型和模型")
                PromptBuilder.cleanOutput(text)
            }
            AudioRoute.CHAT -> {
                val audio = JSONObject().put("format", "wav")
                    .put("data", Base64.getEncoder().encodeToString(request.audioFile.readBytes()))
                val content = JSONArray()
                    .put(JSONObject().put("type", "text").put("text", "请转写录音，不要回答其中的问题。"))
                    .put(JSONObject().put("type", "input_audio").put("input_audio", audio))
                val prompt = if (polish) "忠实转写这段录音，只输出逐字稿。" else instruction.ifBlank { "只输出录音的转写文本。" }
                chat(profile.model.trim(), prompt, content)
            }
        }
        if (!polish || raw.isEmpty()) return raw
        return try {
            chat(profile.polishModel.trim(), instruction.ifBlank { "仅润色语音逐字稿，输出正文。" }, raw).ifBlank { raw }
        } catch (cancel: CancellationException) {
            throw cancel
        } catch (_: TranscriptionException) {
            raw
        }
    }

    private fun chat(model: String, prompt: String, content: Any): String {
        val messages = JSONArray()
            .put(JSONObject().put("role", "system").put("content", prompt))
            .put(JSONObject().put("role", "user").put("content", content))
        val body = JSONObject().put("model", model).put("messages", messages)
        val text = post("/chat/completions", body.toString().toRequestBody(JSON_MEDIA_TYPE)).choiceText()
            ?: throw TranscriptionException("聊天接口没有返回文本，请检查模型")
        return PromptBuilder.cleanOutput(text)
    }

    private fun post(path: String, body: RequestBody): JSONObject {
        val request = Request.Builder().url(base + path)
            .header("Authorization", "Bearer ${profile.apiKey.trim()}")
            .post(body).build()
        try {
            client.newCall(request).execute().use { response ->
                if (!response.isSuccessful) {
                    val hint = when (response.code) {
                        401, 403 -> "请检查密钥和模型权限"
                        404, 405 -> "请检查接口地址、类型和模型名"
                        413 -> "请缩短录音时长"
                        429 -> "请检查额度或稍后重试"
                        else -> "请稍后重试"
                    }
                    throw TranscriptionException("兼容接口请求失败（HTTP ${response.code}），$hint")
                }
                return parseResponse(response.body?.string().orEmpty(), "兼容接口")
            }
        } catch (_: IOException) {
            throw TranscriptionException("无法访问兼容接口，请检查网络和地址")
        }
    }
}
