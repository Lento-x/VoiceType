package com.voicetype.android

import com.voicetype.android.data.ProviderType
import com.voicetype.android.transcriber.CatalogException
import com.voicetype.android.transcriber.ModelDiscovery
import kotlinx.coroutines.*
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import java.util.concurrent.TimeUnit

class ModelDiscoveryTest {
    @get:Rule val server = MockWebServer()
    private val service = ModelDiscovery()
    private val secret = "UNIT-SECRET"

    private fun response(body: String, status: Int = 200) {
        server.enqueue(MockResponse().setResponseCode(status).setBody(body))
    }

    private fun url(path: String = "/") = server.url(path).toString()

    @Test fun deepSeekChecksAuthorizationAndIgnoresBadNames() = runBlocking {
        response("""{"data":[null,{"id":4},{"id":"chat"},{"id":"chat"},{"id":"multi line"},{"id":"ignore-$secret"},{"id":"embedding"}]}""")
        val catalog = service.fetch(ProviderType.DEEPSEEK, url(), secret)
        assertEquals(listOf("chat", "embedding"), catalog.ids)
        assertEquals(listOf("chat"), catalog.text)
        val req = server.takeRequest()
        assertEquals("GET", req.method)
        assertEquals(0L, req.bodySize)
        assertEquals("/models", req.path)
        assertEquals("Bearer $secret", req.getHeader("Authorization"))
    }

    @Test fun geminiPageTokenCannotRedirectTheCredential() = runBlocking {
        val token = "https://other.example/test?key=x&foo"
        response("""{"models":[{"name":"models/gemini-chat","supportedGenerationMethods":["generateContent"]}],"nextPageToken":"$token"}""")
        response("""{"models":[{"name":"models/gemini-embedding"},{"name":"models/gemini-transcribe"}],"nextPageToken":"$token"}""")
        val catalog = service.fetch(ProviderType.GEMINI, url("/v1beta"), secret)
        assertTrue(catalog.partial)
        assertEquals(listOf("gemini-chat", "gemini-transcribe"), catalog.audio)
        assertEquals(2, server.requestCount)
        repeat(2) { i ->
            val request = server.takeRequest()
            assertEquals(secret, request.getHeader("x-goog-api-key"))
            assertNull(request.getHeader("Authorization"))
            assertEquals("/v1beta/models", request.requestUrl!!.encodedPath)
            assertFalse(request.path!!.contains(secret))
            if (i == 1) assertEquals(token, request.requestUrl!!.queryParameter("pageToken"))
        }
    }

    @Test fun nativeBailianCapabilitiesAndPagination() = runBlocking {
        response("""{"output":{"models":[{"model":"opaque","capabilities":["ASR"]},{"model":"a-text","capabilities":["TG"]}],"total":4}}""")
        response("""{"output":{"models":[{"model":"voice","inference_metadata":{"request_modality":["audio"]}},{"model":"qwen-realtime-asr"}],"total":4}}""")
        val catalog = service.fetch(ProviderType.BAILIAN, url("/compatible-mode/v1"), secret)
        assertEquals(listOf("opaque", "voice"), catalog.audio)
        assertEquals(listOf("a-text"), catalog.text)
        assertEquals(listOf("opaque", "voice", "a-text", "qwen-realtime-asr"), catalog.ordered(true))
        assertFalse(catalog.partial)
        repeat(2) { page ->
            val req = server.takeRequest().requestUrl!!
            assertEquals("/api/v1/models", req.encodedPath)
            assertEquals((page + 1).toString(), req.queryParameter("page_no"))
            assertEquals(listOf("ASR", "Multimodal-Omni", "TG"), req.queryParameterValues("capabilities"))
        }
    }

    @Test fun bailianCompatibleFallbackKeepsPrefix() = runBlocking {
        response("not supported", 405)
        response("""{"data":[{"id":"qwen-audio"}]}""")
        assertEquals(listOf("qwen-audio"), service.fetch(ProviderType.BAILIAN, url("/test/v1"), secret).audio)
        assertEquals("/test/api/v1/models", server.takeRequest().requestUrl!!.encodedPath)
        assertEquals("/test/v1/models", server.takeRequest().path)
    }

    @Test fun customCursorKeepsPartialResults() = runBlocking {
        response("""{"data":[{"id":"whisper-1"}],"has_more":true}""")
        response("temporary", 503)
        val result = service.fetch(ProviderType.CUSTOM, url().trimEnd('/'), secret)
        assertTrue(result.partial)
        assertEquals(listOf("whisper-1"), result.audio)
        assertEquals("/v1/models", server.takeRequest().path)
        assertEquals("/v1/models?after=whisper-1", server.takeRequest().path)
    }

    @Test fun customRouteChangesRankingWithoutRemovingChoices() = runBlocking {
        response("""{"data":[{"id":"audio-preview"},{"id":"whisper-1"},{"id":"demo-transcribe"},{"id":"other"}]}""")
        val result = service.fetch(ProviderType.CUSTOM, url("/audio/transcriptions"), secret)
        assertEquals("/models", server.takeRequest().path)
        val file = result.forRoute(com.voicetype.android.data.AudioRoute.FILE)
        val chat = result.forRoute(com.voicetype.android.data.AudioRoute.CHAT)
        assertEquals(listOf("demo-transcribe", "whisper-1"), file.audio)
        assertEquals(listOf("audio-preview"), chat.audio)
        assertEquals(result.ids.toSet(), chat.ordered(true).toSet())
    }

    @Test fun missingKeysAndUnsafeHostsNeverStartAnHttpCall() {
        for ((address, key) in listOf(url() to "", url() to "abc\ndef", "http://outside.test" to secret,
                url("/?token=$secret") to secret)) {
            val error = assertThrows(CatalogException::class.java) {
                runBlocking { service.fetch(ProviderType.CUSTOM, address, key) }
            }
            assertFalse(error.stackTraceToString().contains(secret))
        }
        assertEquals(0, server.requestCount)
    }

    @Test fun rejectsRedirectsLargeRepliesAndInvalidResponsesWithoutLeakingData() {
        server.enqueue(MockResponse().setResponseCode(307).addHeader("Location", url("/redirect")))
        response("{}", 401)
        response("bad-$secret")
        response("""{"models":[]}""")
        response("x".repeat(4194305))
        repeat(5) {
            val error = assertThrows(CatalogException::class.java) {
                runBlocking { service.fetch(ProviderType.GEMINI, url(), secret) }
            }
            assertFalse(error.stackTraceToString().contains(secret))
            assertEquals(it + 1, server.requestCount)
        }
    }

    @Test fun cancelInFlightCatalogDoesNotDeliverLateResults() = runBlocking {
        server.enqueue(MockResponse().setBody("""{"data":["old"]}""").setBodyDelay(2, TimeUnit.SECONDS))
        val read = async(Dispatchers.Default) { service.fetch(ProviderType.DEEPSEEK, url(), secret) }
        assertNotNull(server.takeRequest(3, TimeUnit.SECONDS))
        withTimeout(1500) { read.cancelAndJoin() }
        assertTrue(read.isCancelled)
    }

    @Test fun emptyBaseUsesOfficialHostsWithCredentialsOnlyInHeaders() = runBlocking {
        val seen = mutableListOf<String>()
        val offline = ModelDiscovery(OkHttpClient.Builder().addInterceptor { chain ->
            val req = chain.request()
            seen += req.url.host
            check(secret !in req.url.toString())
            val body = """{"data":["voice-test"],"models":["gemini-test"]}"""
            Response.Builder().request(req).code(200).message("OK")
                .protocol(Protocol.HTTP_1_1).body(body.toResponseBody()).build()
        }.build())
        for (type in listOf(ProviderType.DEEPSEEK, ProviderType.BAILIAN, ProviderType.GEMINI)) {
            offline.fetch(type, "", secret)
        }
        assertEquals(listOf("api.deepseek.com", "dashscope.aliyuncs.com", "generativelanguage.googleapis.com"), seen)
    }
}
