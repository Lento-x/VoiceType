package com.voicetype.android

import com.voicetype.android.audio.WavAudioRecorder
import com.voicetype.android.data.DefaultPrompts
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.service.ScreenContextExtractor
import com.voicetype.android.service.ScreenContextSnapshot
import com.voicetype.android.transcriber.BailianTranscriber
import com.voicetype.android.transcriber.DeepSeekTranscriber
import com.voicetype.android.transcriber.GeminiTranscriber
import com.voicetype.android.transcriber.PromptBuilder
import com.voicetype.android.transcriber.TranscriptionRequest
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.file.Files

class VoiceTypeCoreTest {

    private fun createTempWav(): File {
        val dir = Files.createTempDirectory("voicetype_test").toFile()
        val wav = File(dir, "sample.wav")
        val pcm = ByteArray(16000) // 0.5s silence at 16kHz 16-bit mono
        WavAudioRecorder.writeWavAtomic(wav, pcm, sampleRate = 16000)
        return wav
    }

    @Test
    fun wavHeaderHasValidRiffAnd16kMonoFormat() {
        val header = WavAudioRecorder.buildWavHeader(pcmByteCount = 32000, sampleRate = 16000)
        assertEquals(44, header.size)
        assertEquals("RIFF", String(header, 0, 4, Charsets.US_ASCII))
        assertEquals("WAVE", String(header, 8, 4, Charsets.US_ASCII))
        val bb = ByteBuffer.wrap(header).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(1.toShort(), bb.getShort(20)) // PCM
        assertEquals(1.toShort(), bb.getShort(22)) // Mono
        assertEquals(16000, bb.getInt(24)) // 16kHz
        assertEquals(16.toShort(), bb.getShort(34)) // 16-bit
        assertEquals(32000, bb.getInt(40)) // Data size
    }

    @Test
    fun promptBuilderInjectsVocabAndContextAndCleansFences() {
        val prompt = PromptBuilder.buildEffectivePrompt(
            mode = TranscribeMode.SMART,
            systemPrompt = "去口癖",
            verbatimPrompt = "逐字",
            customVocabulary = listOf("见在", "违在"),
            contextText = "presence 翻译成见在",
        )
        assertTrue(prompt.contains("去口癖"))
        assertTrue(prompt.contains("见在、违在"))
        assertTrue(prompt.contains("presence 翻译成见在"))
        assertEquals("你好世界", PromptBuilder.cleanOutput("```text\n你好世界\n```"))
    }

    @Test
    fun privacyFilterAndSnapshotFormattingWork() {
        assertTrue(
            ScreenContextExtractor.isPrivacyBlocked(
                packageName = "com.eg.android.AlipayGphone",
                sampleText = "付款",
                blacklist = DefaultPrompts.DEFAULT_PRIVACY_BLACKLIST,
            )
        )
        assertFalse(
            ScreenContextExtractor.isPrivacyBlocked(
                packageName = "com.tencent.mm",
                sampleText = "今天讨论见在和违在",
                blacklist = DefaultPrompts.DEFAULT_PRIVACY_BLACKLIST,
            )
        )
        val snap = ScreenContextSnapshot(
            packageName = "com.tencent.mm",
            dialogText = "把 presence 翻译成见在",
            draftText = "我觉得",
            recentHistory = listOf("absence 翻译成违在"),
        )
        val text = snap.formatForPrompt(500)
        assertTrue(text.contains("见在"))
        assertTrue(text.contains("我觉得"))
        assertTrue(text.contains("违在"))
    }

    @Test
    fun deepSeekShortUtterancePolishesWhenContextPresent() {
        val server = MockWebServer()
        server.start()
        try {
            val wav = createTempWav()
            val baseUrl = server.url("/").toString().trimEnd('/')
            val ds = DeepSeekTranscriber(
                apiKey = "sk-test",
                baseUrl = baseUrl,
                polishMinChars = 15,
                httpClient = OkHttpClient(),
            )

            // 1) 短句且无上下文 -> 仅调用 ASR，不调 chat
            server.enqueue(MockResponse().setBody("""{"text":"你好今天不错"}"""))
            val shortOut = ds.transcribe(TranscriptionRequest(audioFile = wav, mode = TranscribeMode.SMART))
            assertEquals("你好今天不错", shortOut)
            assertEquals(1, server.requestCount)

            // 2) 短句但存在上下文 -> 触发 chat 同音纠偏
            server.enqueue(MockResponse().setBody("""{"text":"这个现在怎么理解"}"""))
            server.enqueue(
                MockResponse().setBody(
                    """{"choices":[{"message":{"content":"这个见在怎么理解？"}}]}"""
                )
            )
            val ctxOut = ds.transcribe(
                TranscriptionRequest(
                    audioFile = wav,
                    mode = TranscribeMode.SMART,
                    systemPrompt = "去口癖",
                    contextText = "presence 翻译为见在",
                    alwaysPolishWithContext = true,
                )
            )
            assertEquals("这个见在怎么理解？", ctxOut)
            assertEquals(3, server.requestCount)

            // 3) 二阶段润色接口故障(HTTP 500)时，自动保底返回一阶段 ASR 原文，绝不丢稿
            server.enqueue(MockResponse().setBody("""{"text":"这是一段超过十五个字的长语音内容用来测试保底返回"}"""))
            server.enqueue(MockResponse().setResponseCode(500).setBody("""{"error":"overloaded"}"""))
            val fallbackOut = ds.transcribe(TranscriptionRequest(audioFile = wav, mode = TranscribeMode.SMART))
            assertEquals("这是一段超过十五个字的长语音内容用来测试保底返回", fallbackOut)
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun bailianNativeAndCompatibleRoutingAndSilenceHandling() {
        val server = MockWebServer()
        server.start()
        try {
            val wav = createTempWav()
            val baseUrl = server.url("/compatible-mode/v1").toString()

            // 1) qwen-audio-3.1-asr-flash 自动走原生接口 + format=wav
            val nativeT = BailianTranscriber(
                apiKey = "sk-b",
                baseUrl = baseUrl,
                model = "qwen-audio-3.1-asr-flash",
                httpClient = OkHttpClient(),
            )
            server.enqueue(MockResponse().setBody("""{"text":"原生转写成功。"}"""))
            assertEquals("原生转写成功。", nativeT.transcribe(TranscriptionRequest(audioFile = wav)))
            val req1 = server.takeRequest()
            assertEquals("/api/v1/services/aigc/multimodal-generation/generation", req1.path)
            assertTrue(req1.body.readUtf8().contains(""""format":"wav""""))

            // 2) 纯静音 ASR_RESPONSE_HAVE_NO_WORDS 静默返回空
            server.enqueue(
                MockResponse().setResponseCode(400)
                    .setBody("""{"code":"CLIENT_ERROR","message":"ASR_RESPONSE_HAVE_NO_WORDS"}""")
            )
            assertEquals("", nativeT.transcribe(TranscriptionRequest(audioFile = wav)))
            server.takeRequest()

            // 3) qwen3-asr-flash 走兼容接口
            val compatT = BailianTranscriber(
                apiKey = "sk-b",
                baseUrl = baseUrl,
                model = "qwen3-asr-flash",
                httpClient = OkHttpClient(),
            )
            server.enqueue(MockResponse().setBody("""{"choices":[{"message":{"content":"兼容模式成功。"}}]}"""))
            assertEquals("兼容模式成功。", compatT.transcribe(TranscriptionRequest(audioFile = wav)))
            val req3 = server.takeRequest()
            assertEquals("/compatible-mode/v1/chat/completions", req3.path)
        } finally {
            server.shutdown()
        }
    }

    @Test
    fun geminiInteractionsParsesModelOutputSteps() {
        val server = MockWebServer()
        server.start()
        try {
            val wav = createTempWav()
            val g = GeminiTranscriber(
                apiKey = "AIza-test",
                model = "gemini-helium",
                endpointUrl = server.url("/v1beta/interactions").toString(),
                httpClient = OkHttpClient(),
            )
            server.enqueue(
                MockResponse().setBody(
                    """{
                      "id": "int_1",
                      "steps": [
                        {"type": "model_output", "content": [{"type": "text", "text": "Gemini 一步润色成功。"}]}
                      ]
                    }"""
                )
            )
            val res = g.transcribe(
                TranscriptionRequest(
                    audioFile = wav,
                    mode = TranscribeMode.SMART,
                    systemPrompt = "去口癖",
                    contextText = "见在",
                )
            )
            assertEquals("Gemini 一步润色成功。", res)
            val req = server.takeRequest()
            assertEquals("AIza-test", req.getHeader("x-goog-api-key"))
            val body = req.body.readUtf8()
            assertTrue(body.contains(""""model":"gemini-helium""""))
            assertTrue(body.contains(""""store":false"""))
            assertTrue(body.contains("见在"))
        } finally {
            server.shutdown()
        }
    }
}
