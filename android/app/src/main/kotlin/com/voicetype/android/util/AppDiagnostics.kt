package com.voicetype.android.util

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.io.File
import java.time.LocalTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/** 轻量内存+本地崩溃诊断日志，方便在 App 首页直接查看无障碍服务状态与异常原因。 */
object AppDiagnostics {
    private const val MAX_LINES = 30
    private val lock = Any()
    private val buffer = ArrayDeque<String>(MAX_LINES)
    private val timeFmt = DateTimeFormatter.ofPattern("HH:mm:ss", Locale.ROOT)

    private val _logs = MutableStateFlow<List<String>>(emptyList())
    val logs: StateFlow<List<String>> = _logs.asStateFlow()

    @Volatile
    private var crashFile: File? = null

    @Synchronized
    fun init(context: Context) {
        // Activity 重建、引擎启动和服务重连都可能进入这里。只注册一次，避免处理器链无限增长。
        if (crashFile != null) return
        val file = File(context.applicationContext.filesDir, "last_crash.txt")
        crashFile = file
        if (file.exists()) {
            try {
                val prev = file.readText().trim()
                if (prev.isNotEmpty()) {
                    log("上次异常退出记录：\n${prev.take(400)}")
                }
                file.delete()
            } catch (_: Exception) {
            }
        }

        val prevHandler = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, throwable ->
            try {
                file.writeText(
                    "[${LocalTime.now().format(timeFmt)}] Thread=${thread.name}\n" +
                        crashSummary(throwable)
                )
            } catch (_: Exception) {
            }
            prevHandler?.uncaughtException(thread, throwable)
        }
    }

    fun log(message: String) {
        synchronized(lock) {
            val line = "${LocalTime.now().format(timeFmt)}  $message"
            if (buffer.size >= MAX_LINES) buffer.removeFirst()
            buffer.addLast(line)
            _logs.value = buffer.toList()
        }
    }

    // 请求失败时，异常及其 cause 的 message 可能包含原始响应、密钥或输入框内容。
    internal fun crashSummary(t: Throwable): String =
        (t.javaClass.name + "\n" + t.stackTrace.take(18).joinToString("\n")).take(2000)

    fun logError(tag: String, t: Throwable) {
        log("⚠ $tag · ${t.javaClass.simpleName}")
    }

    fun clear() {
        synchronized(lock) {
            buffer.clear()
            _logs.value = emptyList()
        }
    }
}
