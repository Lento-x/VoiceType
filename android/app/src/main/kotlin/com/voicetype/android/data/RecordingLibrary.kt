package com.voicetype.android.data

import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.nio.file.Files
import java.time.Instant
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import java.util.UUID

internal enum class RecordingState(val label: String) {
    PENDING("未完成"), FAILED("转写失败"), EMPTY("无文字"), SUCCESS("已转写"), LEGACY("旧版录音")
}

internal data class AudioClip(
    val file: File, val modifiedAt: Long, val size: Long,
    val state: RecordingState = RecordingState.PENDING, val message: String = "", val completedAt: Long = 0L,
) {
    val time: String get() = Instant.ofEpochMilli(modifiedAt).atZone(ZoneId.systemDefault())
        .format(DateTimeFormatter.ofPattern("yyyy-MM-dd HH:mm:ss", Locale.ROOT))
    val duration: String get() {
        val seconds = (size - 44 + 16000) / 32000
        return "%d:%02d".format(Locale.ROOT, seconds / 60, seconds % 60)
    }
    fun matches() = file.isFile && file.length() == size && file.lastModified() == modifiedAt
}

/** The WAV remains discoverable even if the process dies before writing its outcome. */
internal class RecordingLibrary(private val directory: File) {
    private val _clips = MutableStateFlow<List<AudioClip>>(emptyList())
    val clips = _clips.asStateFlow()
    private val pattern = Regex("VT-[0-9]+-[0-9a-f-]{36}[.]wav")
    private val legacy = File(directory, "legacy.wav")

    fun newFile() = File(directory, "VT-${System.currentTimeMillis()}-${UUID.randomUUID()}.wav")

    @Synchronized
    fun initialize(oldCache: File) {
        // The previous version has one cache file. Move it without ever replacing a prior import.
        if (oldCache.isFile && oldCache.length() > 44 && !legacy.exists()) {
            directory.mkdirs()
            try {
                Files.move(oldCache.toPath(), legacy.toPath())
            } catch (_: IOException) {
                // A read-only cache may still be usable. Do not delete the source.
                if (oldCache.isFile) legacyFallback = oldCache
            }
        }
        directory.listFiles()?.filter { it.name.startsWith("slice-") && it.extension == "wav" }
            ?.forEach { it.delete() }
        refresh()
    }

    private var legacyFallback: File? = null
    private fun sidecar(file: File) = File(directory, file.name + ".json")

    private fun read(file: File): AudioClip? {
        val old = file == legacy || file == legacyFallback
        if (!old && (file.parentFile != directory || !pattern.matches(file.name))) return null
        if (!file.isFile || file.length() <= 44 || Files.isSymbolicLink(file.toPath())) return null
        val clip = AudioClip(file, file.lastModified(), file.length(),
            if (old) RecordingState.LEGACY else RecordingState.PENDING)
        return try {
            val meta = JSONObject(sidecar(file).readText())
            if (meta.getLong("modified") != clip.modifiedAt || meta.getLong("size") != clip.size ||
                meta.getInt("version") != 1) return clip
            val state = RecordingState.valueOf(meta.getString("state"))
            val completed = meta.getLong("completedAt")
            if (state == RecordingState.SUCCESS && completed <= 0L) return clip
            clip.copy(state = state, message = meta.getString("message"), completedAt = completed)
        } catch (_: Exception) {
            clip
        }
    }

    @Synchronized
    fun refresh() {
        val files = directory.listFiles().orEmpty().toList() + listOfNotNull(legacyFallback)
        _clips.value = files.mapNotNull(::read)
            .sortedWith(compareByDescending<AudioClip> { it.modifiedAt }.thenByDescending { it.file.name })
    }

    @Synchronized
    fun update(file: File, state: RecordingState, message: String = ""): Boolean {
        val current = read(file) ?: return false
        val completed = if (state == RecordingState.SUCCESS) System.currentTimeMillis() else 0L
        return try {
            val meta = JSONObject().put("version", 1).put("modified", current.modifiedAt)
                .put("size", current.size).put("state", state.name).put("message", message).put("completedAt", completed)
            sidecar(file).replaceContents { it.write(meta.toString().toByteArray()) }
            refresh()
            if (state == RecordingState.SUCCESS) {
                val expired = clips.value.filter { it.state == RecordingState.SUCCESS }
                    .sortedByDescending { it.completedAt }.drop(50)
                expired.forEach { removeIfCurrent(it) }
                if (expired.isNotEmpty()) refresh()
            }
            true
        } catch (_: IOException) {
            refresh()
            false
        }
    }

    private fun removeIfCurrent(confirmed: AudioClip): Boolean {
        if (read(confirmed.file) != confirmed || !confirmed.file.delete()) return false
        sidecar(confirmed.file).delete()
        return true
    }

    @Synchronized
    fun delete(confirmed: AudioClip): Boolean {
        val deleted = removeIfCurrent(confirmed)
        refresh()
        return deleted
    }
}
