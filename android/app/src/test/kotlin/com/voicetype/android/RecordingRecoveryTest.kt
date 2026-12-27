package com.voicetype.android

import com.voicetype.android.audio.RecordedPcm
import com.voicetype.android.audio.WavAudioRecorder
import com.voicetype.android.data.RecordingLibrary
import com.voicetype.android.data.RecordingState
import com.voicetype.android.data.TranscribeMode
import com.voicetype.android.transcriber.DeepSeekTranscriber
import com.voicetype.android.transcriber.TranscriptionException
import com.voicetype.android.transcriber.TranscriptionRequest
import com.voicetype.android.transcriber.httpError
import com.voicetype.android.transcriber.networkHint
import com.voicetype.android.transcriber.transcribeInParts
import kotlinx.coroutines.CancellationException
import okhttp3.OkHttpClient
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.MockWebServer
import okio.ByteString.Companion.encodeUtf8
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.net.SocketTimeoutException
import java.util.concurrent.TimeUnit

class RecordingRecoveryTest {
    @get:Rule val temp = TemporaryFolder()
    @get:Rule val server = MockWebServer()
    private fun service() = DeepSeekTranscriber("test", server.url("/").toString(), polishMinChars = 0,
        httpClient = OkHttpClient.Builder().callTimeout(6, TimeUnit.SECONDS).build())
    private fun recording(bytes: Int = 4_122_240): File {
        val file = temp.newFile()
        val data = ByteArray(bytes) { (it % 93).toByte() }
        if (bytes > 105 * 32000) data.fill(0, 104 * 32000, 105 * 32000)
        WavAudioRecorder.writeWavAtomic(file, data)
        return file
    }

    @Test fun exact128SecondsSplitAtPauseAllSamplesSurviveAndPolishOnce() {
        val file = recording()
        val original = file.readBytes()
        val progress = mutableListOf<Pair<Int,Int>>()
        for (part in listOf("今天", "下午")) server.enqueue(MockResponse().setBody("""{"text":"$part"}"""))
        server.enqueue(MockResponse().setBody("""{"choices":[{"message":{"content":"今天下午。"}}]}"""))
        val result = service().transcribe(TranscriptionRequest(file, progress = { i, n -> progress.add(i to n) }))
        assertEquals("今天下午。", result)
        assertEquals(listOf(1 to 2, 2 to 2), progress)
        assertEquals(3, server.requestCount)
        val data = java.io.ByteArrayOutputStream()
        repeat(2) { part ->
            val req = server.takeRequest()
            assertEquals("/v1/tools/asr", req.path)
            val body = req.body
            body.skip(body.indexOf("RIFF".encodeUtf8()))
            val header = body.readByteArray(44)
            val size = java.nio.ByteBuffer.wrap(header).order(java.nio.ByteOrder.LITTLE_ENDIAN).getInt(40)
            assertArrayEquals(WavAudioRecorder.buildWavHeader(size), header)
            assertTrue(size in 1..110*32000)
            if (part == 0) assertTrue(size in 104*32000..105*32000)
            data.write(body.readByteArray(size.toLong()))
        }
        assertArrayEquals(original.copyOfRange(44, original.size), data.toByteArray())
        assertArrayEquals(original, file.readBytes())
        assertTrue(server.takeRequest().body.readUtf8().contains("今天下午"))
        assertFalse(file.parentFile!!.listFiles()!!.any { it.name.startsWith("slice-") })
    }

    @Test fun overLimitAndTenMinuteBuffersAreLosslessAndBounded() {
        for (bytes in listOf(110*32000, 110*32000+2, 120*32000, 600*32000)) {
            val file = recording(bytes)
            val restored = java.io.ByteArrayOutputStream()
            val words = mutableListOf<String>()
            val text = transcribeInParts(TranscriptionRequest(file)) { part ->
                assertTrue(part.length() <= 110*32000+44)
                part.inputStream().use { it.skip(44); it.copyTo(restored) }
                words.add("test")
                "test"
            }
            assertEquals(words.joinToString(" "), text)
            assertArrayEquals(file.readBytes().copyOfRange(44, bytes+44), restored.toByteArray())
        }
    }

    @Test fun secondPartFailedNoPartialTextNoPolishFileStillRetryable() {
        val file = recording()
        val before = file.readBytes()
        server.enqueue(MockResponse().setBody("""{"text":"第一部分"}"""))
        server.enqueue(MockResponse().setResponseCode(402).setBody("private"))
        val failure = assertThrows(TranscriptionException::class.java) {
            service().transcribe(TranscriptionRequest(file))
        }
        assertTrue(failure.message!!.contains("2/2"))
        assertTrue(failure.message!!.contains("余额"))
        assertFalse(failure.message!!.contains("private"))
        assertEquals(2, server.requestCount)
        assertArrayEquals(before, file.readBytes())
        assertEquals(listOf(file), temp.root.listFiles()!!.toList())
        server.enqueue(MockResponse().setBody("""{"text":"重复"}"""))
        server.enqueue(MockResponse().setBody("""{"text":"重复"}"""))
        assertEquals("重复重复", service().transcribe(TranscriptionRequest(file, mode = TranscribeMode.VERBATIM)))
    }

    @Test fun silentVsMissingWordsAndCancellationAreNotConfused() {
        val file = recording()
        assertThrows(TranscriptionException::class.java) {
            transcribeInParts(TranscriptionRequest(file)) { "" }
        }
        var calls = 0
        assertThrows(CancellationException::class.java) {
            transcribeInParts(TranscriptionRequest(file, progress = { n, _ ->
                if (n == 2) throw CancellationException()
            })) { calls++; "test" }
        }
        assertEquals(1, calls)
        WavAudioRecorder.writeWavAtomic(file, ByteArray(120*32000))
        assertEquals("", transcribeInParts(TranscriptionRequest(file)) { "" })
        assertEquals(listOf(file), temp.root.listFiles()!!.toList())
    }

    @Test fun pagesWriteOnceAndNeverOverwriteExistingAudio() {
        val buffer = RecordedPcm(16000)
        val block = ByteArray(320) { it.toByte() }
        repeat(12882) { buffer.write(block, 320) }
        val file = File(temp.root, "pages.wav")
        buffer.save(file)
        assertEquals(128.82, buffer.seconds, 0.0001)
        val data = file.readBytes()
        assertEquals(4_122_284, data.size)
        for (i in 0 until 12882 step 127) {
            assertArrayEquals(block, data.copyOfRange(44+i*320, 44+(i+1)*320))
        }
        assertThrows(IllegalStateException::class.java) { RecordedPcm(16000).save(file) }
        assertArrayEquals(data, file.readBytes())
    }

    @Test fun failedInterruptedCorruptAndLegacyFilesSurviveRotationAndRestart() {
        val directory = temp.newFolder("recordings")
        val library = RecordingLibrary(directory)
        val old = recording(1024)
        library.initialize(old)
        val legacy = library.clips.value.single()
        assertEquals(RecordingState.LEGACY, legacy.state)
        fun add() = library.newFile().also { WavAudioRecorder.writeWavAtomic(it, ByteArray(32000)) }
        val failed = add()
        val empty = add()
        val interrupted = add()
        val corrupt = add()
        library.update(failed, RecordingState.FAILED, "网络中断")
        library.update(empty, RecordingState.EMPTY)
        File(directory, corrupt.name + ".json").writeText("""{"state":"SUCCESS"}""")
        repeat(54) { assertTrue(library.update(add(), RecordingState.SUCCESS)) }
        val restored = RecordingLibrary(directory)
        restored.initialize(old)
        assertEquals(55, restored.clips.value.size)
        assertEquals(50, restored.clips.value.count { it.state == RecordingState.SUCCESS })
        assertTrue(listOf(legacy.file, failed, empty, interrupted, corrupt).all { it.exists() })
        val selected = restored.clips.value.first { it.file == failed }
        assertTrue(restored.update(failed, RecordingState.SUCCESS))
        assertFalse(restored.delete(selected)) // stale confirmation
        assertTrue(restored.delete(restored.clips.value.first { it.file == failed }))
        assertFalse(failed.exists())
        assertTrue(interrupted.exists())
    }

    @Test fun statusHintsDescribeTheCauseNotTheResponseBody() {
        for ((code, hint) in mapOf(400 to "时长", 401 to "密钥", 402 to "余额", 403 to "权限",
            408 to "超时", 413 to "大小", 429 to "额度", 503 to "服务", 504 to "超时")) {
            assertTrue(httpError("test", code).message!!.contains(hint))
        }
        assertTrue(networkHint(SocketTimeoutException("secret")).contains("超时"))
        assertFalse(networkHint(SocketTimeoutException("secret")).contains("secret"))
    }
}
