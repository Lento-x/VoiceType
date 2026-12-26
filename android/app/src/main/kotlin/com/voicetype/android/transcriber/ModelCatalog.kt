package com.voicetype.android.transcriber

import com.voicetype.android.data.AudioRoute
import com.voicetype.android.data.ProviderType
import com.voicetype.android.data.bailianRoutes
import com.voicetype.android.data.providerBase
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import okhttp3.Call
import okhttp3.Callback
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import org.json.JSONArray
import org.json.JSONObject
import java.io.IOException
import java.io.InterruptedIOException
import java.util.concurrent.TimeUnit

internal data class ModelCatalog(
    val ids: List<String>,
    val audio: List<String>,
    val text: List<String>,
    val partial: Boolean = false,
) {
    fun ordered(forSpeech: Boolean): List<String> = ((if (forSpeech) audio else text) + ids).distinct()

    fun forRoute(route: AudioRoute): ModelCatalog = copy(audio = audio.filter { id ->
        val name = id.lowercase()
        when (route) {
            AudioRoute.FILE -> speechName(name) || ("audio" !in name && "omni" !in name)
            AudioRoute.CHAT -> !speechName(name)
        }
    })
}

private fun speechName(name: String) =
    listOf("-asr", "asr-", "whisper", "transcri", "speech-to-text").any { it in name }

internal class CatalogException(message: String, val status: Int = 0) : Exception(message)

/** A separate client keeps directory reads independent of recording cancellation. */
internal class ModelDiscovery(client: OkHttpClient = OkHttpClient()) {
    private val http = client.newBuilder()
        .followRedirects(false).followSslRedirects(false)
        .connectTimeout(4, TimeUnit.SECONDS).readTimeout(8, TimeUnit.SECONDS)
        .callTimeout(10, TimeUnit.SECONDS).build()

    suspend fun fetch(provider: ProviderType, address: String, apiKey: String): ModelCatalog =
        withContext(Dispatchers.Default) {
            val key = apiKey.trim()
            if (key.isEmpty() || key.any { it.code !in 33..126 }) throw CatalogException("请检查 API 密钥。")
            val base = providerBase(provider, address, allowLoopback = true)?.trimEnd('/')
                ?: throw CatalogException("请填写可信的 HTTPS 接口地址。")
            val routes = if (provider == ProviderType.BAILIAN) bailianRoutes(base) else null
            val gemini = provider == ProviderType.GEMINI
            var native = routes != null
            val found = mutableMapOf<String, Pair<Boolean, Boolean>>()
            val visited = mutableSetOf<String>()
            var token = ""
            var page = 1
            var count = 0
            var partial = false
            val start = System.nanoTime()
            while (true) {
                currentCoroutineContext().ensureActive()
                val remaining = 24000L - TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start)
                if (page > 30 || found.size >= 3000 || remaining <= 0) {
                    partial = true
                    break
                }
                val endpoint = when {
                    gemini -> "$base/v1beta/models"
                    native -> "${requireNotNull(routes).native}/models"
                    else -> "${routes?.compatible ?: base}/models"
                }
                val url = endpoint.toHttpUrl().newBuilder().apply {
                    when {
                        gemini -> {
                            addQueryParameter("pageSize", "500")
                            if (token.isNotBlank()) addQueryParameter("pageToken", token)
                        }
                        native -> {
                            addQueryParameter("page_no", page.toString())
                            addQueryParameter("page_size", "50")
                            addQueryParameter("language", "zh-CN")
                            listOf("ASR", "Multimodal-Omni", "TG").forEach { addQueryParameter("capabilities", it) }
                        }
                        token.isNotBlank() -> addQueryParameter("after", token)
                    }
                }.build()
                val request = Request.Builder().url(url).header("Accept", "application/json").apply {
                    if (gemini) header("x-goog-api-key", key) else header("Authorization", "Bearer $key")
                }.build()
                val doc = try {
                    readPage(request, remaining.coerceAtMost(10000L))
                } catch (error: CatalogException) {
                    if (native && page == 1 && error.status in listOf(400, 404, 405, 501)) {
                        native = false
                        continue
                    }
                    if (found.isEmpty()) throw error
                    partial = true
                    break
                }
                val output = if (native) doc.optJSONObject("output") else null
                val rows = when {
                    output != null -> output.optJSONArray("models")
                    gemini -> doc.optJSONArray("models")
                    else -> doc.optJSONArray("data")
                }
                if (rows == null) {
                    if (found.isEmpty()) throw CatalogException("未找到模型列表，可手动填写或检查接口。")
                    partial = true
                    break
                }
                val before = found.size
                var last = ""
                for (i in 0 until rows.length()) {
                    val item = when (val value = rows.opt(i)) {
                        is String -> JSONObject().put("id", value)
                        is JSONObject -> value
                        else -> continue
                    }
                    val id = (item.opt("id") as? String ?: item.opt("model") as? String
                        ?: item.opt("name") as? String ?: continue).trim()
                    val name = if (gemini) id.removePrefix("models/") else id
                    if (name.length !in 1..200 || name.any { it.isWhitespace() || it.isISOControl() ||
                            Character.getType(it) == Character.FORMAT.toInt() } ||
                        name == key || (key.length >= 8 && key in name)) continue
                    last = name
                    if (name !in found) {
                        if (found.size >= 3000) {
                            partial = true
                            break
                        }
                        found[name] = roles(provider, name.lowercase(), item)
                    }
                }
                count += rows.length()
                if (partial) break
                token = when {
                    gemini -> {
                        if (doc.isNull("nextPageToken")) break
                        val next = doc.opt("nextPageToken") as? String
                        if (next == "") break
                        next.orEmpty()
                    }
                    output != null -> {
                        val total = output.optLong("total", if (output.has("total")) -1 else count.toLong())
                        if (total < 0) {
                            partial = true
                            break
                        }
                        if (count >= total) break
                        page.toString()
                    }
                    doc.optBoolean("has_more", false) -> doc.opt("last_id") as? String ?: last
                    else -> break
                }
                if (token.isBlank() || token.length > 4096 || !visited.add(token) || found.size == before) {
                    partial = true
                    break
                }
                page++
            }
            if (found.isEmpty()) throw CatalogException("没有返回可选模型，可手动填写。")
            val ids = found.keys.sortedBy { it.lowercase() }
            ModelCatalog(ids, ids.filter { found.getValue(it).first }, ids.filter { found.getValue(it).second }, partial)
        }

    private suspend fun readPage(request: Request, remaining: Long): JSONObject =
        suspendCancellableCoroutine { continuation ->
            val call = http.newCall(request)
            call.timeout().timeout(remaining, TimeUnit.MILLISECONDS)
            continuation.invokeOnCancellation { call.cancel() }
            call.enqueue(object : Callback {
                override fun onFailure(call: Call, e: IOException) {
                    if (continuation.isActive) continuation.resumeWith(Result.failure(networkFailure(e)))
                }

                override fun onResponse(call: Call, response: Response) {
                    val result = try {
                        response.use {
                            if (!it.isSuccessful) throw httpFailure(it.code)
                            val source = it.body?.source() ?: throw CatalogException("模型列表为空。")
                            if (source.request(4L * 1024 * 1024 + 1)) throw CatalogException("模型列表过大，请检查接口。")
                            Result.success(JSONObject(source.readUtf8()))
                        }
                    } catch (e: CatalogException) {
                        Result.failure(e)
                    } catch (e: IOException) {
                        Result.failure(networkFailure(e))
                    } catch (_: Exception) {
                        Result.failure(CatalogException("模型列表格式不正确，请检查接口。"))
                    } catch (_: StackOverflowError) {
                        Result.failure(CatalogException("模型列表格式不正确，请检查接口。"))
                    }
                    if (continuation.isActive) continuation.resumeWith(result)
                }
            })
        }

    private fun networkFailure(e: IOException) = CatalogException(
        if (e is InterruptedIOException) "获取模型超时，可稍后重试。" else "无法连接模型服务，请检查网络和地址。"
    )

    private fun httpFailure(code: Int): CatalogException {
        val hint = when (code) {
            400 -> "请检查接口版本"
            401, 403 -> "请检查密钥和空间权限"
            404, 405 -> "请检查接口或手动填写"
            429 -> "请稍后刷新"
            else -> "可稍后重试或手动填写"
        }
        return CatalogException("获取失败（HTTP $code），$hint", code)
    }

    private fun JSONObject?.values(key: String): Set<String> {
        val list: JSONArray = this?.optJSONArray(key) ?: return emptySet()
        return (0 until list.length()).mapNotNull { (list.opt(it) as? String)?.lowercase() }.toSet()
    }

    /** Prefer matches, while keeping opaque IDs discoverable on custom gateways. */
    private fun roles(type: ProviderType, name: String, row: JSONObject): Pair<Boolean, Boolean> {
        val caps = row.values("capabilities")
        val methods = row.values("supportedGenerationMethods")
        val meta = row.optJSONObject("inference_metadata") ?: row.optJSONObject("model_info")
        val inputs = row.values("input_modalities") + meta.values("request_modality")
        val outputs = row.values("output_modalities") + meta.values("response_modality")
        if (listOf("embed", "rerank", "realtime", "-tts", "whisper-live", "image-gen", "text-to-speech",
                "moderation", "video-gen", "filetrans", "native-audio", "audio-live", "live-", "diarize").any { it in name }
            || (outputs.isNotEmpty() && "text" !in outputs)) return false to false
        if (type == ProviderType.GEMINI) {
            val supported = methods.isEmpty() || methods.any {
                it in setOf("generatecontent", "generateinteraction", "createinteraction")
            }
            val audio = "transcribe" in name || name.startsWith("gemini-") && supported &&
                listOf("-image", "robotics", "computer-use", "deep-research").none { it in name }
            return audio to false
        }
        val speech = speechName(name)
        val audio = speech || "audio" in inputs || "asr" in caps || "multimodal-omni" in caps ||
            "audio" in name || "omni" in name
        val text = !speech && (inputs.isEmpty() || "text" in inputs) &&
            (caps.isEmpty() || "tg" in caps || "reasoning" in caps) &&
            listOf("dall-e", "image", "sora-", "veo-").none { it in name }
        return audio to text
    }
}
