package com.voicetype.android

import com.voicetype.android.audio.TapPreparation
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.async
import kotlinx.coroutines.test.StandardTestDispatcher
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.coroutines.CoroutineContext

@OptIn(ExperimentalCoroutinesApi::class)
class TapPreparationTest {
    private var allocated = 0
    private val released = mutableListOf<Int>()

    private fun TestScope.input(create: () -> Int = { ++allocated }) = TapPreparation(
        this, create, { released.add(it) }, StandardTestDispatcher(testScheduler),
    )

    @Test fun downPreparesExactlyOnceAndOnlyClickTakesOwnership() = runTest {
        val input = input()
        input.prepare()
        input.prepare()
        assertEquals(0, allocated)
        runCurrent()
        assertEquals(1, allocated)
        assertFalse(input.starting)
        assertEquals(1, input.take())
        input.discardTouch()
        input.cancel()
        assertTrue(released.isEmpty())
        assertFalse(input.starting)
    }

    @Test fun dragOrLongPressDisposesReadyAndInFlightDevices() = runTest {
        val input = input()
        input.prepare()
        runCurrent()
        input.discardTouch()
        input.discardTouch()
        assertEquals(listOf(1), released)
        input.prepare()
        input.discardTouch()
        input.prepare()
        runCurrent()
        assertEquals(listOf(1, 2), released)
        assertEquals(3, input.take())
    }

    @Test fun fastTapWaitsOffTheUiThreadAndIgnoresTouchCleanup() = runTest {
        val input = input()
        input.prepare()
        val result = async(start = CoroutineStart.UNDISPATCHED) { input.take() }
        assertTrue(input.starting)
        input.discardTouch()
        assertFalse(result.isCompleted)
        runCurrent()
        assertEquals(1, result.await())
        assertFalse(input.starting)
        assertTrue(released.isEmpty())
    }

    @Test fun stopBeforeReadyCannotActivateNextRecordingOrLeakAnInput() = runTest {
        val input = input()
        val a = async(start = CoroutineStart.UNDISPATCHED) { input.take() }
        assertTrue(input.starting)
        input.cancel()
        assertFalse(input.starting)
        val b = async(start = CoroutineStart.UNDISPATCHED) { input.take() }
        runCurrent()
        assertTrue(a.isCancelled)
        assertEquals(2, b.await())
        assertEquals(listOf(1), released)
    }

    @Test fun failedPreparationDoesNotBlockNextClickWithoutTouchDown() = runTest {
        val input = input {
            if (++allocated == 1) throw IllegalStateException("unavailable")
            allocated
        }
        input.prepare()
        runCurrent()
        assertTrue(runCatching { input.take() }.exceptionOrNull() is IllegalStateException)
        assertFalse(input.starting)
        assertEquals(2, input.take())
        assertTrue(released.isEmpty())
    }

    @Test fun cancellingWaitingCallerDisposesUndeliveredInput() = runTest {
        val input = input()
        val tap = async(start = CoroutineStart.UNDISPATCHED) { input.take() }
        tap.cancel(CancellationException("lost window"))
        runCurrent()
        assertTrue(tap.isCancelled)
        assertFalse(input.starting)
        assertEquals(listOf(1), released)
    }

    @Test fun expiredClickReleasesLateDeviceAndCannotStealRetry() = runTest {
        val work = mutableListOf<Runnable>()
        val heldWorker = object : CoroutineDispatcher() {
            override fun dispatch(context: CoroutineContext, block: Runnable) { work.add(block) }
        }
        val input = TapPreparation(this, { ++allocated }, { released.add(it) }, heldWorker)
        // Virtual time advances without letting the driver return.
        val failure = runCatching { input.take() }.exceptionOrNull()
        assertTrue(failure is IllegalStateException)
        assertFalse(input.starting)
        val retry = async(start = CoroutineStart.UNDISPATCHED) { input.take() }
        work.removeAt(0).run()
        assertTrue(input.starting)
        assertEquals(listOf(1), released)
        work.removeAt(0).run()
        assertEquals(2, retry.await())
        assertFalse(input.starting)
    }
}
