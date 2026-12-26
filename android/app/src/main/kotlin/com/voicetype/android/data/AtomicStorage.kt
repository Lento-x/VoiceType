package com.voicetype.android.data

import java.io.File
import java.io.FileOutputStream
import java.nio.file.AtomicMoveNotSupportedException
import java.nio.file.Files
import java.nio.file.StandardCopyOption.ATOMIC_MOVE
import java.nio.file.StandardCopyOption.REPLACE_EXISTING

/** 在同一目录完整写好再替换。录音或历史写入失败时保留上一个可用版本。 */
internal fun File.replaceContents(write: (FileOutputStream) -> Unit) {
    val directory = requireNotNull(absoluteFile.parentFile)
    directory.mkdirs()
    val pending = File.createTempFile("vt-", ".tmp", directory)
    try {
        FileOutputStream(pending).use { stream ->
            write(stream)
            stream.flush()
        }
        try {
            Files.move(pending.toPath(), toPath(), ATOMIC_MOVE, REPLACE_EXISTING)
        } catch (_: AtomicMoveNotSupportedException) {
            Files.move(pending.toPath(), toPath(), REPLACE_EXISTING)
        }
    } finally {
        pending.delete()
    }
}
