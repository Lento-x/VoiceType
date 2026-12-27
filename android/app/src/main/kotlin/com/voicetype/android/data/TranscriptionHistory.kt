package com.voicetype.android.data

import android.content.Context
import com.voicetype.android.util.AppDiagnostics
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

data class TranscriptRecord(
    val id: Long,
    val timeLabel: String,
    val text: String,
)

/**
 * 本地转写防丢失备份库（最多保留最近 50 条）：
 * 转写完成后先落盘备份再写入目标输入框。写入失败时，仍可在进程内从首页复制。
 */
object TranscriptionHistory {
    private const val MAX_RECORDS = 50
    private val lock = Any()
    private val timeFmt = DateTimeFormatter.ofPattern("MM-dd HH:mm:ss", Locale.ROOT)

    @Volatile
    private var storageFile: File? = null

    private val _records = MutableStateFlow<List<TranscriptRecord>>(emptyList())
    val records: StateFlow<List<TranscriptRecord>> = _records.asStateFlow()

    fun init(context: Context) {
        if (storageFile != null) return
        synchronized(lock) {
            if (storageFile != null) return
            val file = File(context.applicationContext.filesDir, "transcript_history.json")
            loadFromDisk(file)
            storageFile = file
        }
    }

    fun record(context: Context, text: String): Boolean {
        val clean = text.trim()
        if (clean.isEmpty()) return false
        init(context)
        synchronized(lock) {
            val now = System.currentTimeMillis()
            val entry = TranscriptRecord(
                id = now,
                timeLabel = Instant.ofEpochMilli(now).atZone(ZoneId.systemDefault()).format(timeFmt),
                text = clean,
            )
            val updated = (listOf(entry) + _records.value).take(MAX_RECORDS)
            _records.value = updated
            return saveToDisk(updated)
        }
    }

    fun clear(): Boolean = synchronized(lock) {
        val file = storageFile
        try {
            if (file != null && file.exists() && !file.delete()) return@synchronized false
            _records.value = emptyList()
            true
        } catch (_: Exception) {
            false
        }
    }

    private fun loadFromDisk(file: File) {
        if (!file.exists()) return
        try {
            val arr = JSONArray(file.readText(Charsets.UTF_8))
            val list = mutableListOf<TranscriptRecord>()
            for (i in 0 until arr.length()) {
                if (list.size == MAX_RECORDS) break
                val obj = arr.optJSONObject(i) ?: continue
                val text = obj.opt("text") as? String ?: continue
                if (text.isBlank()) continue
                list.add(
                    TranscriptRecord(
                        id = obj.optLong("id", i.toLong()),
                        timeLabel = obj.opt("time") as? String ?: "",
                        text = text,
                    )
                )
            }
            _records.value = list
        } catch (_: Exception) {
            AppDiagnostics.log("⚠ 读取本地转写备份失败")
        }
    }

    private fun saveToDisk(list: List<TranscriptRecord>): Boolean {
        val file = storageFile ?: return false
        try {
            val arr = JSONArray()
            for (item in list) {
                arr.put(
                    JSONObject().apply {
                        put("id", item.id)
                        put("time", item.timeLabel)
                        put("text", item.text)
                    }
                )
            }
            file.replaceContents { it.write(arr.toString().toByteArray(Charsets.UTF_8)) }
            return true
        } catch (_: Exception) {
            AppDiagnostics.log("⚠ 转写备份未能写入文件，请在关闭应用前从首页复制")
            return false
        }
    }
}
