package com.voicetype.android.util

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** 轻量内存+本地崩溃诊断日志，方便在 App 首页直接查看无障碍服务状态与异常原因。 */
object AppDiagnostics {
    private const val MAX_LINES = 30
    private val lock = Any()
    private val buffer = ArrayDeque<String>(MAX_LINES)
    private val timeFmt = SimpleDateFormat("HH:mm:ss", Locale.getDefault())

    private val _logs = MutableStateFlow<List<String>>(emptyList())
    val logs: StateFlow<List<String>> = _logs.asStateFlow()

    @Volatile
    private var crashFile: File? = null

    fun init(context: Context) {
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
                    "[${timeFmt.format(Date())}] Thread=${thread.name}\n" +
                        throwable.stackTraceToString().take(2000)
                )
            } catch (_: Exception) {
            }
            prevHandler?.uncaughtException(thread, throwable)
        }
    }

    fun log(message: String) {
        val line = "${timeFmt.format(Date())}  $message"
        synchronized(lock) {
            if (buffer.size >= MAX_LINES) buffer.removeFirst()
            buffer.addLast(line)
            _logs.value = buffer.toList()
        }
    }

    fun logError(tag: String, t: Throwable) {
        log("⚠ $tag: ${t.javaClass.simpleName} - ${t.message ?: "无详情"}")
    }

    fun clear() {
        synchronized(lock) {
            buffer.clear()
            _logs.value = emptyList()
        }
    }
}
