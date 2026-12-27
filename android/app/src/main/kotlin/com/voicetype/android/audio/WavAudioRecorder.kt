package com.voicetype.android.audio

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.SystemClock
import java.io.File
import com.voicetype.android.data.replaceContents
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/** Fixed-size pages avoid doubling a large buffer at stop and keep disk I/O off the audio thread. */
internal class RecordedPcm(private val sampleRate: Int) {
    private val pages = mutableListOf<ByteArray>()
    var size = 0
        private set
    val seconds get() = size.toDouble() / (2 * sampleRate)

    fun write(data: ByteArray, count: Int) {
        var offset = 0
        while (offset < count) {
            val position = size % PAGE
            if (position == 0) pages.add(ByteArray(PAGE))
            val take = min(PAGE - position, count - offset)
            data.copyInto(pages.last(), position, offset, offset + take)
            offset += take
            size += take
        }
    }

    fun save(file: File) {
        check(!file.exists()) { "目标录音已存在" }
        file.replaceContents { out ->
            out.write(WavAudioRecorder.buildWavHeader(size, sampleRate))
            pages.forEachIndexed { i, page -> out.write(page, 0, min(size - i * PAGE, PAGE)) }
            out.fd.sync()
        }
    }

    private companion object { const val PAGE = 64 * 1024 }
}

/**
 * 原生 16kHz / 单声道 / 16-bit PCM WAV 录音器，兼容 DeepSeek / 阿里云百炼 / Gemini 三家后端。
 */
class WavAudioRecorder(
    private val sampleRate: Int = 16000,
    private val maxDurationMs: Long = 600_000L,
) {
    private val isRecordingFlag = AtomicBoolean(false)
    @Volatile private var audioRecord: AudioRecord? = null
    private var captureThread: Thread? = null
    private val pcmLock = Any()
    private var pcmBuffer = RecordedPcm(sampleRate)
    private var startElapsedMs: Long = 0L

    val isRecording: Boolean
        get() = isRecordingFlag.get()

    /** Constructed off the UI thread on touch-down, still in RECORDSTATE_STOPPED. */
    @SuppressLint("MissingPermission")
    internal fun prepareInput(): AudioRecord {
        val channel = AudioFormat.CHANNEL_IN_MONO
        val encoding = AudioFormat.ENCODING_PCM_16BIT
        val minSize = AudioRecord.getMinBufferSize(sampleRate, channel, encoding)
        check(minSize > 0) { "设备不支持 16kHz 单声道录音" }
        // Keep headroom for scheduler stalls. The read size below, not the
        // capacity of this ring buffer, controls when the first PCM is delivered.
        val capacity = max(minSize * 2, sampleRate * 2 / 5)
        for (source in intArrayOf(MediaRecorder.AudioSource.VOICE_RECOGNITION, MediaRecorder.AudioSource.MIC)) {
            val input = try {
                AudioRecord(source, sampleRate, channel, encoding, capacity)
            } catch (_: IllegalArgumentException) {
                continue
            }
            if (input.state == AudioRecord.STATE_INITIALIZED) return input
            input.release()
        }
        throw IllegalStateException("麦克风初始化未就绪，请检查录音权限是否已授予")
    }

    internal fun start(
        recorder: AudioRecord,
        onLevel: (Float) -> Unit,
        onDurationTick: (Long) -> Unit,
        onMaxDurationReached: () -> Unit,
        onCaptureInterrupted: (() -> Unit)? = null,
    ): Boolean {
        if (!isRecordingFlag.compareAndSet(false, true)) {
            recorder.release()
            return false
        }
        audioRecord = recorder
        try {
            recorder.startRecording()
            check(recorder.recordingState == AudioRecord.RECORDSTATE_RECORDING) { "麦克风未进入录音状态" }
            startElapsedMs = SystemClock.elapsedRealtime()
            synchronized(pcmLock) {
                pcmBuffer = RecordedPcm(sampleRate)
            }
        } catch (e: Exception) {
            cancel()
            throw e
        }

        captureThread = Thread({
            runCatching { android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_AUDIO) }
            val chunk = ShortArray(max(1, sampleRate / 100)) // 首块 10ms，音量仍最多每 40ms 刷新
            val byteBuf = ByteArray(chunk.size * 2)
            var lastLevelMs = -40L
            var levelSamples = 0
            var levelEnergy = 0.0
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
                    val elapsed = SystemClock.elapsedRealtime() - startElapsedMs
                    if (readCount > 0) {
                        for (i in 0 until readCount) {
                            val s = chunk[i].toInt()
                            byteBuf[i * 2] = (s and 0xFF).toByte()
                            byteBuf[i * 2 + 1] = ((s ushr 8) and 0xFF).toByte()
                            levelEnergy += (s * s).toDouble()
                        }
                        levelSamples += readCount
                        synchronized(pcmLock) {
                            if (audioRecord === recorder) pcmBuffer.write(byteBuf, readCount * 2)
                        }
                        if (elapsed - lastLevelMs >= 40L) {
                            lastLevelMs = elapsed
                            onLevel(computePerceptualLevel(sqrt(levelEnergy / levelSamples) / 32768.0))
                            levelSamples = 0
                            levelEnergy = 0.0
                        }
                    }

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
                        pcmBuffer = RecordedPcm(sampleRate)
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

    internal fun finish(minDurationSec: Double = 0.4): RecordedPcm? {
        if (!isRecordingFlag.compareAndSet(true, false)) return null
        val elapsedSec = max(0.0, (SystemClock.elapsedRealtime() - startElapsedMs) / 1000.0)
        releaseRecorder()
        val pcm = synchronized(pcmLock) {
            pcmBuffer.also { pcmBuffer = RecordedPcm(sampleRate) }
        }
        return pcm.takeIf { elapsedSec >= minDurationSec && it.size > 0 && it.seconds >= minDurationSec * 0.5 }
    }

    fun cancel() {
        isRecordingFlag.set(false)
        releaseRecorder()
        synchronized(pcmLock) {
            pcmBuffer = RecordedPcm(sampleRate)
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
