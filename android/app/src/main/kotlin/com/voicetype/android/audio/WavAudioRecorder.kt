package com.voicetype.android.audio

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.SystemClock
import java.io.ByteArrayOutputStream
import java.io.File
import com.voicetype.android.data.replaceContents
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

data class RecordingResult(
    val saved: Boolean,
    val file: File? = null,
    val durationSec: Double = 0.0,
    val reason: String = "ok", // ok | too_short | empty | cancelled | error
    val errorMessage: String? = null,
)

/**
 * 原生 16kHz / 单声道 / 16-bit PCM WAV 录音器，兼容 DeepSeek / 阿里云百炼 / Gemini 三家后端。
 */
class WavAudioRecorder(
    private val sampleRate: Int = 16000,
    private val maxDurationMs: Long = 180_000L,
) {
    private val isRecordingFlag = AtomicBoolean(false)
    @Volatile private var audioRecord: AudioRecord? = null
    private var captureThread: Thread? = null
    private val pcmLock = Any()
    private var pcmBuffer = ByteArrayOutputStream()
    private var startElapsedMs: Long = 0L

    val isRecording: Boolean
        get() = isRecordingFlag.get()

    @SuppressLint("MissingPermission")
    fun start(
        onLevel: (Float) -> Unit,
        onDurationTick: (Long) -> Unit,
        onMaxDurationReached: () -> Unit,
        onCaptureInterrupted: (() -> Unit)? = null,
    ): Boolean {
        if (!isRecordingFlag.compareAndSet(false, true)) {
            return false
        }

        val channelConfig = AudioFormat.CHANNEL_IN_MONO
        val encoding = AudioFormat.ENCODING_PCM_16BIT
        val minBufSize = try {
            AudioRecord.getMinBufferSize(sampleRate, channelConfig, encoding)
        } catch (e: Exception) {
            isRecordingFlag.set(false)
            throw e
        }
        if (minBufSize <= 0) {
            isRecordingFlag.set(false)
            throw IllegalStateException("设备不支持 16kHz 单声道录音 (minBufSize=$minBufSize)")
        }

        val bufferSize = max(minBufSize * 2, sampleRate * 2 / 5) // 至少 200ms 缓冲
        val recorder = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                sampleRate,
                channelConfig,
                encoding,
                bufferSize,
            ).let { candidate ->
                if (candidate.state == AudioRecord.STATE_INITIALIZED) {
                    candidate
                } else {
                    candidate.release()
                    AudioRecord(
                        MediaRecorder.AudioSource.MIC,
                        sampleRate,
                        channelConfig,
                        encoding,
                        bufferSize,
                    )
                }
            }
        } catch (e: Exception) {
            isRecordingFlag.set(false)
            throw IllegalStateException("初始化麦克风失败: ${e.message}", e)
        }

        if (recorder.state != AudioRecord.STATE_INITIALIZED) {
            recorder.release()
            isRecordingFlag.set(false)
            throw IllegalStateException("麦克风初始化未就绪，请检查录音权限是否已授予")
        }

        synchronized(pcmLock) {
            pcmBuffer = ByteArrayOutputStream(sampleRate * 2 * 10)
        }

        audioRecord = recorder
        startElapsedMs = SystemClock.elapsedRealtime()
        try {
            recorder.startRecording()
            check(recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING) { "麦克风未进入录音状态" }
        } catch (e: Exception) {
            cancel()
            throw e
        }

        captureThread = Thread({
            val chunk = ShortArray(sampleRate / 25) // 40ms 块 -> ~25fps 流畅波形
            val byteBuf = ByteArray(chunk.size * 2)
            var lastTickMs = 0L
            var unexpectedBreak = false
            try {
                while (isRecordingFlag.get() && audioRecord === recorder) {
                    val readCount = recorder.read(chunk, 0, chunk.size)
                    // 部分厂商的阻塞 read 会在下一次录音开始后才返回。
                    if (audioRecord !== recorder || !isRecordingFlag.get()) break
                    if (readCount < 0) {
                        unexpectedBreak = isRecordingFlag.get()
                        break
                    }
                    if (readCount > 0) {
                        var sumSq = 0.0
                        for (i in 0 until readCount) {
                            val s = chunk[i].toInt()
                            byteBuf[i * 2] = (s and 0xFF).toByte()
                            byteBuf[i * 2 + 1] = ((s ushr 8) and 0xFF).toByte()
                            val norm = s / 32768.0
                            sumSq += norm * norm
                        }
                        synchronized(pcmLock) {
                            if (audioRecord === recorder) pcmBuffer.write(byteBuf, 0, readCount * 2)
                        }
                        val rms = sqrt(sumSq / readCount)
                        val level = computePerceptualLevel(rms)
                        onLevel(level)
                    }

                    val elapsed = SystemClock.elapsedRealtime() - startElapsedMs
                    if (elapsed - lastTickMs >= 200L) {
                        lastTickMs = elapsed
                        onDurationTick(elapsed)
                    }
                    if (elapsed >= maxDurationMs) {
                        onMaxDurationReached()
                        break
                    }
                }
            } catch (_: Throwable) {
                unexpectedBreak = isRecordingFlag.get()
            } finally {
                val interrupted = synchronized(pcmLock) {
                    if (unexpectedBreak && audioRecord === recorder && isRecordingFlag.compareAndSet(true, false)) {
                        audioRecord = null
                        pcmBuffer = ByteArrayOutputStream()
                        true
                    } else false
                }
                if (interrupted) {
                    try {
                        recorder.stop()
                    } catch (_: Throwable) {
                    }
                    try {
                        recorder.release()
                    } catch (_: Throwable) {
                    }
                    onCaptureInterrupted?.invoke()
                }
            }
        }, "VoiceTypeAudioCapture").apply {
            isDaemon = true
            start()
        }
        return true
    }

    fun stop(outputFile: File, minDurationSec: Double = 0.4): RecordingResult {
        if (!isRecordingFlag.compareAndSet(true, false)) {
            return RecordingResult(saved = false, reason = "not_recording")
        }

        val elapsedSec = max(0.0, (SystemClock.elapsedRealtime() - startElapsedMs) / 1000.0)
        releaseRecorder()

        val pcmBytes = synchronized(pcmLock) {
            val bytes = pcmBuffer.toByteArray()
            pcmBuffer = ByteArrayOutputStream()
            bytes
        }

        if (elapsedSec < minDurationSec) {
            return RecordingResult(saved = false, durationSec = elapsedSec, reason = "too_short")
        }
        if (pcmBytes.isEmpty()) {
            return RecordingResult(saved = false, durationSec = elapsedSec, reason = "empty")
        }

        val audioSec = pcmBytes.size.toDouble() / (sampleRate * 2.0)
        if (audioSec < minDurationSec * 0.5) {
            return RecordingResult(saved = false, durationSec = audioSec, reason = "too_short")
        }

        return try {
            writeWavAtomic(outputFile, pcmBytes, sampleRate)
            RecordingResult(saved = true, file = outputFile, durationSec = audioSec, reason = "ok")
        } catch (e: Exception) {
            RecordingResult(saved = false, durationSec = audioSec, reason = "error", errorMessage = e.message)
        }
    }

    fun cancel() {
        isRecordingFlag.set(false)
        releaseRecorder()
        synchronized(pcmLock) {
            pcmBuffer = ByteArrayOutputStream()
        }
    }

    private fun releaseRecorder() {
        val rec = synchronized(pcmLock) { audioRecord.also { audioRecord = null } }
        try {
            rec?.stop()
        } catch (_: Exception) {
        }
        try {
            captureThread?.join(600L)
        } catch (_: Exception) {
        }
        captureThread = null
        try {
            rec?.release()
        } catch (_: Exception) {
        }
    }

    companion object {
        fun computePerceptualLevel(rms: Double): Float {
            if (rms <= 1e-6) return 0f
            val db = 20.0 * log10(rms)
            val norm = (db + 52.0) / 44.0
            return min(1.0, max(0.0, norm)).toFloat()
        }

        fun buildWavHeader(pcmByteCount: Int, sampleRate: Int = 16000, channels: Int = 1, bitsPerSample: Int = 16): ByteArray {
            val byteRate = sampleRate * channels * bitsPerSample / 8
            val blockAlign = (channels * bitsPerSample / 8).toShort()
            val totalDataLen = pcmByteCount + 36
            val buf = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
            buf.put("RIFF".toByteArray(Charsets.US_ASCII))
            buf.putInt(totalDataLen)
            buf.put("WAVE".toByteArray(Charsets.US_ASCII))
            buf.put("fmt ".toByteArray(Charsets.US_ASCII))
            buf.putInt(16) // PCM fmt chunk size
            buf.putShort(1) // AudioFormat = PCM
            buf.putShort(channels.toShort())
            buf.putInt(sampleRate)
            buf.putInt(byteRate)
            buf.putShort(blockAlign)
            buf.putShort(bitsPerSample.toShort())
            buf.put("data".toByteArray(Charsets.US_ASCII))
            buf.putInt(pcmByteCount)
            return buf.array()
        }

        fun writeWavAtomic(target: File, pcmBytes: ByteArray, sampleRate: Int = 16000) {
            target.replaceContents { out ->
                out.write(buildWavHeader(pcmBytes.size, sampleRate = sampleRate))
                out.write(pcmBytes)
            }
        }
    }
}
