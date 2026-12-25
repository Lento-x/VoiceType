package com.voicetype.android.data

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class TranscriptRecord(
    val id: Long,
    val timeLabel: String,
    val text: String,
)

/**
 * 本地转写防丢失备份库（最多保留最近 50 条）：
 * 每次语音转写完成后先落盘备份再写入目标输入框，确保你说过的每一段话都绝对不会丢失，随时可在首页一键复制找回。
 */
object TranscriptionHistory {
    private const val MAX_RECORDS = 50
    private val lock = Any()
    private val timeFmt = SimpleDateFormat("MM-dd HH:mm:ss", Locale.getDefault())

    @Volatile
    private var storageFile: File? = null

    private val _records = MutableStateFlow<List<TranscriptRecord>>(emptyList())
    val records: StateFlow<List<TranscriptRecord>> = _records.asStateFlow()

    fun init(context: Context) {
        if (storageFile != null) return
        synchronized(lock) {
            if (storageFile != null) return
            val file = File(context.applicationContext.filesDir, "transcript_history.json")
            storageFile = file
            loadFromDisk(file)
        }
    }

    fun record(context: Context, text: String) {
        val clean = text.trim()
        if (clean.isEmpty()) return
        init(context)
        synchronized(lock) {
            val now = System.currentTimeMillis()
            val entry = TranscriptRecord(
                id = now,
                timeLabel = timeFmt.format(Date(now)),
                text = clean,
            )
            val updated = (listOf(entry) + _records.value).take(MAX_RECORDS)
            _records.value = updated
            saveToDisk(updated)
        }
    }

    fun clear() {
        synchronized(lock) {
            _records.value = emptyList()
            try {
                storageFile?.delete()
            } catch (_: Throwable) {
            }
        }
    }

    private fun loadFromDisk(file: File) {
        if (!file.exists()) return
        try {
            val arr = JSONArray(file.readText(Charsets.UTF_8))
            val list = mutableListOf<TranscriptRecord>()
            for (i in 0 until arr.length()) {
                val obj = arr.optJSONObject(i) ?: continue
                val text = obj.optString("text", "")
                if (text.isBlank()) continue
                list.add(
                    TranscriptRecord(
                        id = obj.optLong("id", i.toLong()),
                        timeLabel = obj.optString("time", ""),
                        text = text,
                    )
                )
            }
            _records.value = list.take(MAX_RECORDS)
        } catch (_: Throwable) {
        }
    }

    private fun saveToDisk(list: List<TranscriptRecord>) {
        val file = storageFile ?: return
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
            val tmp = File(file.parentFile, "${file.name}.tmp")
            tmp.writeText(arr.toString(), Charsets.UTF_8)
            if (file.exists()) file.delete()
            if (!tmp.renameTo(file)) {
                tmp.copyTo(file, overwrite = true)
                tmp.delete()
            }
        } catch (_: Throwable) {
        }
    }
}
