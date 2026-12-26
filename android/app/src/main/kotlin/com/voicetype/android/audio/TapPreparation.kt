package com.voicetype.android.audio

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

/**
 * One stopped input for the current touch, never a running microphone.
 * All lifecycle methods run on the main thread. Only the constructor runs on
 * the worker. A drag/cancel can race it, so undelivered handles must be closed.
 */
internal class TapPreparation<T : Any>(
    private val scope: CoroutineScope,
    private val create: () -> T,
    private val release: (T) -> Unit,
    private val worker: CoroutineDispatcher = Dispatchers.IO,
) {
    private var pending: Channel<Result<T>>? = null
    var starting: Boolean = false
        private set

    fun prepare() {
        if (pending != null) return
        val slot = Channel<Result<T>>(1, onUndeliveredElement = { it.getOrNull()?.let(release) })
        pending = slot
        scope.launch(worker) {
            val result = runCatching(create)
            // trySend doesn't run the undelivered handler on failure.
            if (slot.trySend(result).isFailure) result.getOrNull()?.let(release)
        }
    }

    suspend fun take(): T {
        check(!starting)
        prepare() // Accessibility clicks need not have a touch-down event.
        val slot = checkNotNull(pending)
        starting = true
        // Some drivers block during construction. Expire this particular
        // request so a very late result can never switch on the microphone.
        val timeout = scope.launch {
            delay(5_000)
            slot.close(IllegalStateException("麦克风初始化超时"))
        }
        return try {
            val result = slot.receive()
            if (pending !== slot) {
                result.getOrNull()?.let(release)
                throw CancellationException("Recording request superseded")
            }
            result.getOrThrow()
        } finally {
            timeout.cancel()
            if (pending === slot) {
                pending = null
                starting = false
            }
            slot.cancel()
        }
    }

    fun discardTouch() {
        if (!starting) cancel()
    }

    fun cancel() {
        val slot = pending
        pending = null
        starting = false
        slot?.cancel()
    }
}
