package com.voicetype.android

import com.voicetype.android.audio.WavAudioRecorder
import com.voicetype.android.data.*
import com.voicetype.android.transcriber.*
import okhttp3.*
import okhttp3.ResponseBody.Companion.toResponseBody
import okio.Buffer
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.util.Base64

class CompatibleTest {
    @get:Rule val temp = TemporaryFolder()
    private val key = "TEST-FAKE-LOCAL"
    private val profile = CustomProvider(name = "演示服务", baseUrl = "https://voice.example.test/team/v1",
        apiKey = key, model = "listen-1", polishModel = "write-1")
    private val request by lazy {
        val file = temp.newFile("test.wav")
        WavAudioRecorder.writeWavAtomic(file, ByteArray(3200), sampleRate = 16000)
        TranscriptionRequest(file, systemPrompt = "纠偏", contextText = "输入草稿", customVocabulary = listOf("Timaeus"))
    }

    private val received = mutableListOf<Request>()
    private val fixtures = ArrayDeque<Pair<Int, String>>()
    private val client = OkHttpClient.Builder().addInterceptor { chain ->
        val req = chain.request()
        received.add(req)
        val (status, body) = fixtures.removeFirst()
        Response.Builder().protocol(Protocol.HTTP_1_1).request(req).message("fixture").code(status)
            .body(body.toResponseBody()).build()
    }.build()

    private fun reply(body: String, status: Int = 200) { fixtures.add(status to body) }
    private fun Request.payload() = Buffer().also { body!!.writeTo(it) }.readUtf8()

    private fun make(item: CustomProvider = profile): Transcriber {
        val cfg = VoiceTypeConfig(provider = ProviderType.CUSTOM, customProviders = listOf(item),
            customProviderId = item.id, deepseekApiKey = "do-not-use")
        return TranscriberFactory.create(cfg, client)
    }

    @Test fun fileThenPolishSendsTheSelectedModelsAndNoContextInFileStage() {
        reply("""{"text":"语音稿"}""")
        reply("""{"choices":[{"message":{"content":[{"text":"润色"},{"text":"完成。"}]}}]}""")
        assertEquals("润色完成。", make().transcribe(request))
        assertEquals(2, received.size)
        assertEquals("https://voice.example.test/team/v1/audio/transcriptions", received[0].url.toString())
        assertTrue(received[0].payload().contains("RIFF"))
        assertTrue(received[0].payload().contains("listen-1"))
        assertFalse(received[0].payload().contains("输入草稿"))
        assertEquals("https://voice.example.test/team/v1/chat/completions", received[1].url.toString())
        val second = JSONObject(received[1].payload())
        assertEquals("write-1", second.getString("model"))
        assertTrue(second.toString().contains("输入草稿"))
        assertTrue(second.toString().contains("Timaeus"))
        assertTrue(second.toString().contains("语音稿"))
        for (req in received) assertEquals("Bearer $key", req.header("Authorization"))
    }

    @Test fun unversionedEndpointRemainsAtRootAcrossBothRequests() {
        reply("""{"text":"单句"}""")
        reply("""{"choices":[{"message":{"content":"成稿"}}]}""")
        assertEquals("成稿", make(profile.withUrl("https://voice.example.test/audio/transcriptions")).transcribe(request))
        assertEquals(listOf("/audio/transcriptions", "/chat/completions"), received.map { it.url.encodedPath })
    }

    @Test fun audioChatUsesBase64WavAndSkipsPolishForVerbatim() {
        reply("""{"choices":[{"message":{"content":"逐字稿"}}]}""")
        assertEquals("逐字稿", make(profile.copy(route = AudioRoute.CHAT))
            .transcribe(request.copy(mode = TranscribeMode.VERBATIM)))
        val body = JSONObject(received.single().payload())
        assertEquals("listen-1", body.getString("model"))
        val audio = body.getJSONArray("messages").getJSONObject(1)
            .getJSONArray("content").getJSONObject(1).getJSONObject("input_audio")
        assertEquals("wav", audio.getString("format"))
        assertArrayEquals(request.audioFile.readBytes(), Base64.getDecoder().decode(audio.getString("data")))
    }

    @Test fun failedOrEmptyPolishCannotDestroyValidTranscript() {
        for (bad in listOf("invalid", "{}", """{"choices":[{"message":{"content":""}}]}""")) {
            reply("""{"text":"保留"}""")
            reply(bad)
            assertEquals("保留", make().transcribe(request))
        }
        reply("""{"text":"保留"}""")
        reply("error", 503)
        assertEquals("保留", make().transcribe(request))
    }

    @Test fun failedFirstPassRedactsBodyAndRetainsRetryOpportunity() {
        for (code in listOf(200, 307, 401, 429, 500)) {
            reply("""{"error":"$key"}""", code)
            val failure = assertThrows(TranscriptionException::class.java) { make().transcribe(request) }
            assertFalse(failure.stackTraceToString().contains(key))
        }
        assertEquals(5, received.size)
        assertThrows(TranscriptionException::class.java) { make(profile.copy(apiKey = "")).transcribe(request) }
        assertThrows(TranscriptionException::class.java) { make(profile.copy(baseUrl = "http://bad.test")) }
        assertEquals(5, received.size)
    }

    @Test fun customGeminiRootAffectsActualTranscription() {
        reply("""{"output_text":"识别结果"}""")
        val cfg = VoiceTypeConfig(provider = ProviderType.GEMINI, geminiApiKey = key,
            geminiModel = "gemini-test", geminiBaseUrl = "https://studio.test/team/v1beta/models")
        assertEquals("识别结果", TranscriberFactory.create(cfg, client).transcribe(request))
        val req = received.single()
        assertEquals("https://studio.test/team/v1beta/interactions", req.url.toString())
        assertEquals(key, req.header("x-goog-api-key"))
        assertEquals("gemini-test", JSONObject(req.payload()).getString("model"))
    }
}
