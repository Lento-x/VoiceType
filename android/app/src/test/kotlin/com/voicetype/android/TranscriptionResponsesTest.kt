package com.voicetype.android

import com.voicetype.android.audio.WavAudioRecorder
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.transcriber.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.util.concurrent.TimeUnit

/** 只使用本机 MockWebServer、临时测试密钥和合成静音 WAV。 */
class TranscriptionResponsesTest {
    @get:Rule val temp = TemporaryFolder()
    @get:Rule val server = MockWebServer()
    private val client = OkHttpClient.Builder().callTimeout(3, TimeUnit.SECONDS).build()
    private val request by lazy {
        val file = temp.newFile("test.wav")
        WavAudioRecorder.writeWavAtomic(file, ByteArray(3200), sampleRate = 16000)
        TranscriptionRequest(file)
    }

    private fun response(json: String, status: Int = 200) {
        server.enqueue(MockResponse().setResponseCode(status).setBody(json))
    }

    private fun bailian(native: Boolean = false, polish: String = "") = BailianTranscriber(
        apiKey = "unit-test", baseUrl = server.url("/compatible-mode/v1").toString(),
        model = if (native) "qwen-audio-3.1-asr-flash" else "qwen3-asr-flash",
        polishModel = polish, httpClient = client,
    )

    @Test fun bailianGatewayPrefixSurvivesNativeTranscriptionAndCompatiblePolishing() {
        val base = server.url("/team/compatible-mode/v1").toString()
        val service = BailianTranscriber("unit-test", base, model = "qwen-audio-3.1-asr-flash",
            polishModel = "text", httpClient = client)
        response("""{"output":{"text":"首段"}}""")
        response("""{"choices":[{"message":{"content":"次段"}}]}""")
        assertEquals("次段", service.transcribe(request))
        assertEquals("/team/api/v1/services/aigc/multimodal-generation/generation", server.takeRequest().path)
        assertEquals("/team/compatible-mode/v1/chat/completions", server.takeRequest().path)
    }

    @Test fun deepSeekVersionedRootAndExactThreshold() {
        val ds = DeepSeekTranscriber("unit-test", server.url("/v1/").toString(), polishMinChars = 2, httpClient = client)
        response("""{"text":"你好"}""")
        assertEquals("你好", ds.transcribe(request))
        assertEquals(1, server.requestCount)
        assertEquals("/v1/tools/asr", server.takeRequest().path)
        response("""{"text":"你好啊"}""")
        response("""{"choices":[{"message":{"content":[{"text":"你好啊。"}]}}]}""")
        assertEquals("你好啊。", ds.transcribe(request))
        assertEquals("/v1/tools/asr", server.takeRequest().path)
        assertEquals("/v1/chat/completions", server.takeRequest().path)
    }

    @Test fun verbatimAndOptedOutShortUtterancesDoNotSendContextToPolish() {
        val ds = DeepSeekTranscriber("unit-test", server.url("/").toString(), polishMinChars = 2, httpClient = client)
        response("""{"text":"这句超过两字"}""")
        assertEquals("这句超过两字", ds.transcribe(request.copy(mode = TranscribeMode.VERBATIM, contextText = "草稿")))
        response("""{"text":"你好"}""")
        assertEquals("你好", ds.transcribe(request.copy(alwaysPolishWithContext = false, contextText = "草稿")))
        assertEquals(2, server.requestCount)
    }

    @Test fun deepSeekRequiresTextAndKeepsRawOnBrokenPolish() {
        val ds = DeepSeekTranscriber("unit-test", server.url("/").toString(), polishMinChars = 0, httpClient = client)
        for (invalid in listOf("""{"text":null}""", """{"text":123}""", "secret-response", "{}")) {
            response(invalid)
            val ex = assertThrows(TranscriptionException::class.java) { ds.transcribe(request) }
            assertFalse(ex.stackTraceToString().contains("secret-response"))
        }
        response("""{"text":""}""")
        assertEquals("", ds.transcribe(request))
        response("""{"text":"保留逐字稿"}""")
        response("bad-gateway")
        assertEquals("保留逐字稿", ds.transcribe(request))
    }

    @Test fun cancellationBetweenStagesNeverStartsPolish() {
        val owner = Job()
        val cancelAfterSpeech = client.newBuilder().addInterceptor { chain ->
            chain.proceed(chain.request()).also { owner.cancel() }
        }.build()
        val ds = TranscriberFactory.create(
            VoiceTypeConfig(deepseekApiKey = "unit-test", deepseekBaseUrl = server.url("/").toString(), deepseekPolishMinChars = 0),
            client = cancelAfterSpeech, owner = owner,
        )
        response("""{"text":"已取消"}""")
        assertThrows(CancellationException::class.java) { ds.transcribe(request) }
        assertEquals(1, server.requestCount)
    }

    @Test fun bailianNativeTranscriptsAndExplicitSilence() {
        val native = bailian(native = true)
        response("""{"text":null,"output":{"transcripts":[{"text":"第一句。"},{"text":"第二句。"}]}}""")
        assertEquals("第一句。第二句。", native.transcribe(request))
        response("""{"output":{"sentence":{"text":""}}}""")
        assertEquals("", native.transcribe(request))
        response("""{"output":{"choices":[{"message":{"content":[{"text":"分段"},{"text":"内容"}]}}]}}""")
        assertEquals("分段内容", native.transcribe(request))
    }

    @Test fun bailianDistinguishesMissingDataAndSilence() {
        for (transcriber in listOf(bailian(), bailian(native = true))) {
            response("""{"code":"ASR_RESPONSE_HAVE_NO_WORDS"}""", 400)
            assertEquals("", transcriber.transcribe(request))
            response("""{"code":"ASR_RESPONSE_HAVE_NO_WORDS"}""")
            assertEquals("", transcriber.transcribe(request))
            for (invalid in listOf("""{"text":null}""", """{"output":{}}""", """{"choices":[{"message":{"content":[{"text":4}]}}]}""")) {
                response(invalid)
                assertThrows(TranscriptionException::class.java) { transcriber.transcribe(request) }
            }
        }
    }

    @Test fun optionalBailianPolishNeverLosesFirstPass() {
        val service = bailian(polish = "test-model")
        for (broken in listOf("bad gateway", "{}", """{"choices":[{"message":{"content":null}}]}""")) {
            response("""{"choices":[{"message":{"content":"原文"}}]}""")
            response(broken)
            assertEquals("原文", service.transcribe(request))
        }
        assertEquals(6, server.requestCount)
    }

    @Test fun geminiAcceptsOutputsAndDedicatedModeButRejectsMalformedData() {
        val service = GeminiTranscriber(
            apiKey = "unit-test", model = "gemini-transcribe-1",
            endpointUrl = server.url("/v1beta/interactions").toString(), httpClient = client,
        )
        response("""{"outputs":[{"type":"text","text":"第"},{"type":"text","text":"一句"}]}""")
        assertEquals("第一句", service.transcribe(request.copy(mode = TranscribeMode.VERBATIM)))
        val data = server.takeRequest().body.readUtf8()
        assertTrue(data.contains("transcription_config"))
        assertTrue(data.contains("verbatim"))
        response("""{"output_text":""}""")
        assertEquals("", service.transcribe(request))
        for (body in listOf("""{"output_text":null}""", "{}", "not json", """{"outputs":[{"type":"text","text":12}]}""")) {
            response(body)
            assertThrows(TranscriptionException::class.java) { service.transcribe(request) }
        }
    }
}
