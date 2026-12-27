package com.voicetype.android.transcriber

import com.voicetype.android.audio.WavAudioRecorder
import kotlinx.coroutines.CancellationException
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.abs

private const val RATE = 16_000
private const val LIMIT = 110 * RATE
private const val HEADER = 44

/** VoiceType writes 16-bit mono PCM with a canonical header. Keep the source immutable. */
internal fun transcribeInParts(request: TranscriptionRequest, recognize: (File) -> String): String {
    val file = request.audioFile
    if (!file.isFile) throw TranscriptionException("录音文件不存在")
    if (file.length() <= HEADER + LIMIT * 2) return recognize(file)
    return RandomAccessFile(file, "r").use { input ->
        val bytes = input.length() - HEADER
        val header = ByteArray(HEADER).also { input.readFully(it) }
        if (bytes !in 1..Int.MAX_VALUE.toLong() || bytes % 2 != 0L ||
            !header.contentEquals(WavAudioRecorder.buildWavHeader(bytes.toInt()))) {
            throw TranscriptionException("录音文件不完整或格式异常，请导出原音检查")
        }
        val ranges = planSegments(input, bytes.toInt() / 2)
        val results = StringBuilder()
        // Only one bounded part is live, always in the private scratch directory.
        val scratch = File.createTempFile("slice-", ".wav", file.parentFile)
        try {
            ranges.forEachIndexed { i, range ->
                request.progress?.invoke(i + 1, ranges.size)
                val index = "第 ${i + 1}/${ranges.size} 段"
                try {
                    val data = ByteArray((range.last + 1 - range.first) * 2)
                    input.seek(HEADER + range.first * 2L)
                    input.readFully(data)
                    scratch.outputStream().use {
                        it.write(WavAudioRecorder.buildWavHeader(data.size))
                        it.write(data)
                    }
                    val text = recognize(scratch).trim()
                    if (text.isEmpty() && hasSignal(data)) {
                        throw TranscriptionException("该段有声音但未识别出文字，请试听后重试")
                    }
                    val prev = results.lastOrNull()
                    val next = text.firstOrNull()
                    if (prev != null && next != null && prev.code < 128 && next.code < 128 &&
                        (prev.isLetterOrDigit() || prev in ".,;:!?") && next.isLetterOrDigit()) results.append(' ')
                    results.append(text)
                } catch (e: CancellationException) {
                    throw e
                } catch (e: TranscriptionException) {
                    throw TranscriptionException("${index}失败 · ${e.message}")
                } catch (e: IOException) {
                    throw TranscriptionException("${index}失败 · ${networkHint(e)}")
                }
            }
            results.toString()
        } finally {
            scratch.delete()
        }
    }
}

private fun hasSignal(data: ByteArray): Boolean {
    val samples = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
    while (samples.hasRemaining()) if (abs(samples.get().toInt()) > 512) return true
    return false
}

/** Half-open intervals, aligned to samples. Search the last 12 s for the quietest 200 ms. */
internal fun planSegments(input: RandomAccessFile, total: Int): List<IntRange> {
    val ranges = mutableListOf<IntRange>()
    var start = 0
    while (total - start > LIMIT) {
        val end = minOf(start + LIMIT, total - 8 * RATE)
        val begin = end - 12 * RATE
        val step = RATE / 50
        val data = ByteArray((end - begin) * 2)
        input.seek(HEADER + begin * 2L)
        input.readFully(data)
        val samples = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
        var energy = 0L
        val ring = LongArray(10)
        var best = Long.MAX_VALUE
        var cut = end
        for (i in 0 until (end - begin) / step) {
            var sum = 0L
            repeat(step) {
                val s = samples.get().toInt()
                sum += s * s
            }
            energy += sum - ring[i % 10]
            ring[i % 10] = sum
            if (i >= 9 && energy <= best) {
                best = energy
                cut = begin + (i - 4) * step
            }
        }
        ranges += start until cut
        start = cut
    }
    ranges += start until total
    return ranges
}

internal fun httpError(service: String, code: Int): TranscriptionException {
    val hint = when (code) {
        400 -> "服务拒绝了请求，请核对音频格式、时长、接口和模型"
        401 -> "密钥无效或已过期，请检查 API 密钥"
        402 -> "余额不足，请充值或更换供应商"
        403 -> "访问被拒绝，请检查密钥和模型权限"
        404, 405 -> "请检查接口地址、类型和模型名"
        408 -> "上传超时，请检查网络后重试"
        413 -> "音频超出供应商的文件大小限制"
        415 -> "音频格式不受支持，请核对模型和接口"
        422 -> "请求参数无效，请检查音频格式、时长和模型"
        429 -> "请求过于频繁或额度已用尽，请检查额度后重试"
        500, 502, 503 -> "服务暂时不可用，请稍后重试"
        504 -> "服务处理超时，请稍后重试"
        else -> "请检查供应商接口后重试"
    }
    return TranscriptionException("$service 请求失败（HTTP $code），$hint")
}

internal fun networkHint(error: Throwable): String = when (error) {
    is java.net.SocketTimeoutException, is java.io.InterruptedIOException -> "请求超时，请检查网络后重试"
    is javax.net.ssl.SSLException -> "无法验证安全连接，请检查证书与系统时间"
    is java.net.UnknownHostException -> "无法解析服务地址，请检查网络和接口域名"
    is java.io.FileNotFoundException -> "无法读取或写入录音，请检查文件和可用空间"
    is IllegalArgumentException -> "请检查密钥和接口地址格式"
    else -> "请求失败，请检查网络和接口设置"
}
