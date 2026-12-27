package com.voicetype.android.ui

import android.media.MediaPlayer
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.unit.dp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.voicetype.android.data.AudioClip
import com.voicetype.android.data.RecordingState
import com.voicetype.android.data.VoiceTypeConfig
import com.voicetype.android.service.CapsuleState
import com.voicetype.android.service.VoiceTypeEngine
import com.voicetype.android.ui.theme.*
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

@Composable
internal fun RecordingPanel(cfg: VoiceTypeConfig, phase: CapsuleState, showText: () -> Unit) {
    val clips by VoiceTypeEngine.recordings.clips.collectAsStateWithLifecycle()
    val replaying by VoiceTypeEngine.replaying.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val lifecycle = LocalLifecycleOwner.current.lifecycle
    val scope = rememberCoroutineScope()
    var expanded by rememberSaveable { mutableStateOf(false) }
    var failuresOnly by rememberSaveable { mutableStateOf(false) }
    var count by rememberSaveable { mutableIntStateOf(5) }
    var deleting by remember { mutableStateOf<AudioClip?>(null) }
    var playing by remember { mutableStateOf<AudioClip?>(null) }
    var player by remember { mutableStateOf<MediaPlayer?>(null) }
    var saving by rememberSaveable { mutableStateOf<String?>(null) }
    val pending = clips.count { it.state != RecordingState.SUCCESS }
    val busy = replaying || phase == CapsuleState.RECORDING || phase == CapsuleState.TRANSCRIBING
    val enabled = cfg.masterEnabled && cfg.hasApiKey() && !busy
    fun notice(message: String) = Toast.makeText(context, message, Toast.LENGTH_SHORT).show()
    fun stop() {
        player?.release()
        player = null
        playing = null
    }
    fun transcribe(clip: AudioClip) {
        stop()
        if (VoiceTypeEngine.retryToHistory(clip, cfg)) showText()
        else notice("录音或设置已变更，请重新确认")
    }
    fun play(clip: AudioClip) {
        stop()
        try {
            val media = MediaPlayer()
            player = media
            playing = clip
            media.setOnCompletionListener { if (player === it) stop() }
            media.setOnErrorListener { p, _, _ ->
                if (player === p) { stop(); notice("无法播放，请尝试导出原音") }
                true
            }
            media.setDataSource(clip.file.absolutePath)
            media.setOnPreparedListener { if (player === it) it.start() }
            media.prepareAsync()
        } catch (_: Exception) {
            stop()
            notice("无法播放，请尝试导出原音")
        }
    }
    DisposableEffect(lifecycle) {
        val observer = LifecycleEventObserver { _, event -> if (event == Lifecycle.Event.ON_STOP) stop() }
        lifecycle.addObserver(observer)
        onDispose { lifecycle.removeObserver(observer); stop() }
    }
    LaunchedEffect(busy, clips, expanded, failuresOnly) {
        if (busy || !expanded || playing !in clips ||
            (failuresOnly && playing?.state == RecordingState.SUCCESS)) stop()
    }
    val export = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("audio/wav")) { uri ->
        val id = saving
        saving = null
        if (uri != null) {
            scope.launch {
                try {
                    withContext(Dispatchers.IO) {
                        val clip = VoiceTypeEngine.recordings.clips.value.first { it.file.name == id && it.matches() }
                        clip.file.inputStream().use { input ->
                            checkNotNull(context.contentResolver.openOutputStream(uri, "w")).use { output ->
                                check(input.copyTo(output) == clip.size)
                            }
                        }
                    }
                    notice("已导出原始 WAV 录音")
                } catch (e: CancellationException) {
                    throw e
                } catch (_: Exception) {
                    notice("导出失败，请检查目标目录和可用空间")
                }
            }
        }
    }

    FoldingRow("录音历史 · ${clips.size} 条" + if (pending > 0) " · $pending 条未完成" else "", expanded) {
        expanded = !expanded
    }
    if (clips.isNotEmpty()) {
        val bytes = clips.sumOf { it.size }
        val size = "%.1f MB".format(java.util.Locale.ROOT, bytes / 1_000_000.0)
        Hint("录音占用 $size  ·  转写服务 ${cfg.providerName}\n不发送屏幕内容，完成后自动复制文字。")
    }
    if (replaying) LinearProgressIndicator(Modifier.fillMaxWidth())
    if (!expanded && clips.isNotEmpty()) {
        TextButton({ transcribe(clips.first()) }, enabled = enabled) {
            Mark(Glyph.Refresh, Modifier.size(18.dp))
            Spacer(Modifier.width(6.dp))
            Text(if (replaying) "重新转写中…" else "重试上段录音 · ${clips.first().duration}")
        }
    }
    if (expanded) {
        Hint("保留最近 50 条成功录音，未完成的单独保留。")
        Hint("最长录 10 分钟，长录音自动分段。")
        if (!cfg.masterEnabled || !cfg.hasApiKey()) Hint("开启全局语音输入并保存密钥后可重新转写。")
        Toggle("只看未完成", failuresOnly) { failuresOnly = it; count = 5 }
        val visible = if (failuresOnly) clips.filter { it.state != RecordingState.SUCCESS } else clips
        if (visible.isEmpty()) Hint(if (failuresOnly) "暂无未完成的录音" else "还没有录音")
        visible.take(count).forEach { clip ->
            key(clip.file.name) {
                Column(Modifier.padding(top = 8.dp).fillMaxWidth()
                    .background(colors.surfaceVariant, controlShape).padding(horizontal = 12.dp, vertical = 8.dp)) {
                    Text("${clip.time}   ·   ${clip.duration}", style = type.labelLarge)
                    val issue = clip.state == RecordingState.FAILED || clip.state == RecordingState.EMPTY
                    Text(clip.message.ifBlank { clip.state.label }, style = type.bodySmall,
                        color = if (issue) colors.error else colors.onSurfaceVariant)
                    if (playing == clip) PlaybackProgress(player)
                    BoxWithConstraints(Modifier.fillMaxWidth()) {
                        val wide = maxWidth >= 248.dp * LocalDensity.current.fontScale.coerceAtLeast(1f)
                        val controls: @Composable () -> Unit = {
                            TextButton({ if (playing == clip) stop() else play(clip) }, enabled = !busy) {
                                Text(if (playing == clip) "停止" else "试听")
                            }
                            FilledTonalButton({ transcribe(clip) }, enabled = enabled, shape = controlShape,
                                contentPadding = PaddingValues(horizontal = 12.dp)) { Text("转写") }
                        }
                        val files: @Composable () -> Unit = {
                            TextButton({
                                stop()
                                saving = clip.file.name
                                try {
                                    export.launch("VoiceType-" + clip.time.replace(' ', '-').replace(":", "") + ".wav")
                                } catch (_: Exception) {
                                    saving = null
                                    notice("无法打开文件选择器")
                                }
                            }) { Text("导出") }
                            TextButton({ stop(); deleting = clip }, enabled = !busy) {
                                Text("删除", color = if (busy) colors.onSurfaceVariant else colors.error)
                            }
                        }
                        if (wide) Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                            controls(); files()
                        } else Column {
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) { controls() }
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceEvenly) { files() }
                        }
                    }
                }
            }
        }
        if (visible.size > count) TextButton({ count += 10 }) { Text("查看更多录音") }
    }
    deleting?.let { clip ->
        ConfirmDialog("删除这条录音？", "将永久删除 ${clip.time} 的原音，无法撤销。文字备份仍然保留。",
            "删除录音", { deleting = null }) {
            VoiceTypeEngine.deleteRecording(clip) { ok ->
                notice(if (ok) "已删除录音" else "录音正被使用或已变更，请稍后再试")
            }
        }
    }
}

/** Owned by the application screen so navigation and rotation cannot change the target. */
@Composable
internal fun CompletedRecordingDialog() {
    val clip by VoiceTypeEngine.deletePrompt.collectAsStateWithLifecycle(minActiveState = Lifecycle.State.RESUMED)
    val context = LocalContext.current
    val target = clip ?: return
    fun retain() = VoiceTypeEngine.dismissDeletePrompt(target)
    AlertDialog(
        onDismissRequest = ::retain,
        title = { Text("已复制到剪贴板") },
        text = { Text("${target.time}  ·  ${target.duration}\n转写完成，要删除这条录音吗？文字备份会保留。") },
        dismissButton = {
            TextButton({
                retain()
                VoiceTypeEngine.deleteRecording(target) { ok ->
                    Toast.makeText(context, if (ok) "已删除录音" else "录音正被使用或已变更，未删除",
                        Toast.LENGTH_SHORT).show()
                }
            }) { Text("删除录音", color = colors.error) }
        },
        confirmButton = { Button(::retain) { Text("保留录音") } },
    )
}

@Composable
private fun PlaybackProgress(player: MediaPlayer?) {
    var progress by remember(player) { mutableFloatStateOf(0f) }
    LaunchedEffect(player) {
        if (player != null) while (true) {
            delay(250)
            runCatching {
                if (player.isPlaying && player.duration > 0) {
                    progress = (player.currentPosition.toFloat() / player.duration).coerceIn(0f, 1f)
                }
            }
        }
    }
    LinearProgressIndicator(progress = { progress }, modifier = Modifier.fillMaxWidth().padding(top = 8.dp))
}
