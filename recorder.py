"""麦克风录音模块：录制 16kHz 单声道 16-bit PCM WAV，支持防误触时长过滤与原子缓存。"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd

logger = logging.getLogger(__name__)


@dataclass
class RecordingResult:
    """一次录音会话的结果。"""

    saved: bool
    duration: float
    audio_path: Path | None = None
    reason: str = "ok"  # "ok" | "too_short" | "empty" | "not_recording" | "error"
    error: str | None = None


@dataclass(frozen=True)
class _Input:
    stream: sd.InputStream
    token: object
    spec: tuple[int, int, int | str | None]


def resolve_input_device(device_spec: int | str | None) -> int | None:
    """将配置中的设备索引或名称子串解析为 sounddevice 设备索引。"""
    if device_spec is None or device_spec == "":
        return None
    if isinstance(device_spec, int):
        return device_spec
    if isinstance(device_spec, str):
        text = device_spec.strip()
        if not text:
            return None
        if text.isdigit():
            return int(text)
        keyword = text.lower()
        try:
            devices = sd.query_devices()
            for idx, dev in enumerate(devices):
                if dev.get("max_input_channels", 0) > 0 and keyword in str(dev.get("name", "")).lower():
                    logger.info("匹配到麦克风设备 [%d]: %s", idx, dev.get("name"))
                    return idx
        except Exception as exc:
            logger.warning("查询音频设备列表失败，使用系统默认麦克风: %s", exc)
    return None


class AudioRecorder:
    """非阻塞麦克风录音器（16kHz / 单声道 / int16 WAV）。"""

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        device: int | str | None = None,
        max_duration_seconds: float = 600.0,
        on_level: Callable[[float], None] | None = None,
        on_max_duration: Callable[[], None] | None = None,
        fast_start: bool = True,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.device_spec = device
        self.max_duration_seconds = float(max_duration_seconds)
        self._on_level = on_level
        self._on_max_duration = on_max_duration

        self._lock = threading.Lock()
        self._fast_start = fast_start
        self._prepared: _Input | None = None
        self._active_token: object | None = None
        self._stream: sd.InputStream | None = None
        self._session = 0
        self._active_format = (self.sample_rate, self.channels)
        self._frames: list[np.ndarray] = []
        self._is_recording: bool = False
        self._start_time: float = 0.0
        self._first_frame_time: float | None = None
        self._max_timer: threading.Timer | None = None
        self._last_level_ts: float = 0.0

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._is_recording

    def update_settings(
        self,
        sample_rate: int | None = None,
        channels: int | None = None,
        device: int | str | None = None,
        max_duration_seconds: float | None = None,
        fast_start: bool | None = None,
    ) -> None:
        with self._lock:
            if sample_rate is not None:
                self.sample_rate = int(sample_rate)
            if channels is not None:
                self.channels = int(channels)
            self.device_spec = device
            if fast_start is not None:
                self._fast_start = fast_start
            if max_duration_seconds is not None:
                self.max_duration_seconds = float(max_duration_seconds)

    def _audio_callback(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
        token: object | None = None,
    ) -> None:
        if status:
            logger.debug("音频采集状态提示: %s", status)

        with self._lock:
            if not self._is_recording or token is not self._active_token or not frames:
                return
            if self._first_frame_time is None:
                self._first_frame_time = time.monotonic()
            chunk = indata.copy()
            self._frames.append(chunk)

        if self._on_level is not None:
            now = time.monotonic()
            # 限制 UI 电平回调频率在 ~25fps，保持低 CPU 占用
            if now - self._last_level_ts >= 0.04:
                self._last_level_ts = now
                level = self._compute_normalized_level(chunk)
                try:
                    self._on_level(level)
                except Exception:
                    pass

    @staticmethod
    def _compute_normalized_level(chunk: np.ndarray) -> float:
        """计算 0.0 ~ 1.0 范围的感知音量电平，用于悬浮胶囊波形条展示。"""
        if chunk.size == 0:
            return 0.0
        float_samples = chunk.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(np.square(float_samples))))
        if rms <= 1e-6:
            return 0.0
        # 使用对数映射让正常说话音量区间更有层次感
        db = 20.0 * math.log10(rms)
        # -52 dB -> 0.0, -8 dB -> 1.0
        normalized = (db + 52.0) / 44.0
        return max(0.0, min(1.0, normalized))

    @staticmethod
    def _close_stream(stream, *, started=True) -> None:
        if stream is None:
            return
        for method in ((stream.stop, stream.close) if started else (stream.close,)):
            try:
                method()
            except Exception as exc:
                logger.warning("关闭音频输入流时出现异常: %s", exc)

    def _open_input(self, spec, *, standby: bool) -> _Input:
        rate, channels, device = spec
        resolved = resolve_input_device(device)
        options = {}
        if standby:
            # Only pre-open shared audio. Never leave an exclusive ASIO/KS
            # device reserved, or substitute another mic for an explicit one.
            if resolved is None:
                api = next((api for api in sd.query_hostapis() if api["name"] == "Windows WASAPI"), None)
                if not api or api["default_input_device"] < 0:
                    raise RuntimeError("WASAPI unavailable")
                resolved = api["default_input_device"]
            else:
                api = sd.query_hostapis(sd.query_devices(resolved)["hostapi"])
                if api["name"] not in ("Windows WASAPI", "Windows DirectSound", "MME"):
                    raise RuntimeError("Device requires on-demand open")
            if api["name"] == "Windows WASAPI":
                options["extra_settings"] = sd.WasapiSettings(exclusive=False, auto_convert=True)

        token = object()
        stream = sd.InputStream(
            samplerate=rate, channels=channels, dtype="int16", device=resolved,
            blocksize=0, latency="low",
            callback=lambda *args: self._audio_callback(*args, token=token), **options,
        )
        return _Input(stream, token, spec)

    def prepare(self) -> None:
        """在按键派发线程上预先打开停止态的输入流。只有 start 才能启动采集。"""
        with self._lock:
            if self._is_recording:
                return
            spec = (self.sample_rate, self.channels, self.device_spec)
            session, enabled = self._session, self._fast_start
            if enabled and self._prepared and self._prepared.spec == spec:
                return
            previous, self._prepared = self._prepared, None
        if previous:
            self._close_stream(previous.stream, started=False)
        if not enabled:
            return
        try:
            candidate = self._open_input(spec, standby=True)
        except Exception as exc:
            logger.debug("麦克风将在按键时打开 (%s)", type(exc).__name__)
            return
        with self._lock:
            if (self._fast_start and self._session == session and not self._is_recording
                    and self._prepared is None and spec == (self.sample_rate, self.channels, self.device_spec)):
                self._prepared = candidate
                return
        self._close_stream(candidate.stream, started=False)

    def start(self, *, on_max_duration: Callable[[], None] | None = None,
              still_requested: Callable[[], bool] | None = None) -> bool:
        """固定本次采样规格。启动和关闭设备时不能持有回调线程需要的锁。"""
        with self._lock:
            if self._is_recording:
                return False
            self._session += 1
            session = self._session
            self._frames = []
            self._last_level_ts = 0.0
            rate, channels = self._active_format = self.sample_rate, self.channels
            spec = (rate, channels, self.device_spec)
            duration = self.max_duration_seconds
            candidate, self._prepared = self._prepared, None
            ready = self._fast_start and candidate is not None and candidate.spec == spec
            self._is_recording = True
            self._start_time = time.monotonic()
            self._first_frame_time = self._active_token = None

        stream = None
        try:
            if candidate and not ready:
                self._close_stream(candidate.stream, started=False)
                candidate = None
            while True:
                if candidate is None:
                    candidate = self._open_input(spec, standby=False)
                stream = candidate.stream
                # Opening a cold device can outlast a whole key press. Do not
                # start delayed capture for a key that has already been released.
                requested = still_requested is None or still_requested()
                with self._lock:
                    cancelled = self._session != session or not self._is_recording
                    if not cancelled and not requested:
                        self._is_recording = False
                        cancelled = True
                    elif not cancelled:
                        self._active_token = candidate.token
                if cancelled:
                    self._close_stream(stream, started=False)
                    return False
                try:
                    stream.start()
                    break
                except Exception:
                    if not ready:
                        raise
                    # A suspended computer or unplugged headset can invalidate
                    # a prepared stream. Retry once through the normal driver.
                    with self._lock:
                        cancelled = self._session != session or not self._is_recording
                        if not cancelled:
                            self._active_token = self._first_frame_time = None
                            self._frames.clear()
                    self._close_stream(stream)
                    if cancelled:
                        return False
                    candidate = stream = None
                    ready = False
            # Neither starting a timer thread nor writing a log file should
            # hold up the driver's first callback.
            started_at = time.monotonic()
            callback = on_max_duration or self._on_max_duration
            timer = None
            if duration > 0 and callback is not None:
                timer = threading.Timer(duration, self._handle_max_duration, args=(session, callback))
                timer.daemon = True
            with self._lock:
                cancelled = self._session != session or not self._is_recording
                if not cancelled:
                    self._stream = stream
                    self._max_timer = timer
                    start_ms = (started_at - self._start_time) * 1000
            if cancelled:
                self._close_stream(stream)
                return False
            if timer is not None:
                timer.start()
            logger.info("开始录音 (rate=%dHz, ch=%d, prepared=%s, start=%.1fms)",
                        rate, channels, ready, start_ms)
            return True
        except Exception as exc:
            with self._lock:
                if self._session == session:
                    self._is_recording = False
                    self._active_token = None
                    self._stream = self._max_timer = None
                    self._frames.clear()
            self._close_stream(stream)
            raise RuntimeError(f"无法打开麦克风设备: {exc}") from exc

    def _handle_max_duration(self, session: int, callback: Callable[[], None]) -> None:
        with self._lock:
            if not self._is_recording or self._session != session:
                return
        try:
            callback()
        except Exception:
            logger.exception("最大录音时长回调异常")

    def stop(self, output_path: Path, min_duration_seconds: float = 0.4) -> RecordingResult:
        """停止录音；若满足最小时长则原子写入 WAV 文件，否则直接丢弃。"""
        with self._lock:
            if not self._is_recording:
                return RecordingResult(saved=False, duration=0.0, reason="not_recording")

            self._is_recording = False
            self._active_token = None
            hold_duration = max(0.0, time.monotonic() - self._start_time)
            first = self._first_frame_time
            start = self._start_time

            timer = self._max_timer
            self._max_timer = None
            stream = self._stream
            self._stream = None

            frames, self._frames = self._frames, []
            rate, channels = self._active_format
        if timer is not None:
            timer.cancel()
        self._close_stream(stream)
        if first is not None:
            logger.info("收到首帧用时 %.1fms", (first - start) * 1000)

        if hold_duration < min_duration_seconds:
            logger.info(
                "按住时长 %.2fs < %.2fs，视为误触并丢弃录音",
                hold_duration,
                min_duration_seconds,
            )
            return RecordingResult(saved=False, duration=hold_duration, reason="too_short")

        if not frames:
            logger.warning("录音结束但未采集到有效音频帧")
            return RecordingResult(saved=False, duration=hold_duration, reason="empty")

        try:
            pcm = np.concatenate(frames, axis=0)
            audio_duration = len(pcm) / float(rate)
            if audio_duration < min_duration_seconds * 0.5:
                logger.info("实际采集音频过短 (%.2fs)，丢弃", audio_duration)
                return RecordingResult(saved=False, duration=audio_duration, reason="too_short")

            self._write_wav_atomic(output_path, pcm, rate, channels)
            logger.info(
                "录音已缓存至 %s (按住 %.2fs / 音频 %.2fs / %.1f KB)",
                output_path,
                hold_duration,
                audio_duration,
                output_path.stat().st_size / 1024.0,
            )
            return RecordingResult(
                saved=True,
                duration=audio_duration,
                audio_path=output_path,
                reason="ok",
            )
        except Exception as exc:
            logger.exception("保存 WAV 音频失败")
            return RecordingResult(
                saved=False,
                duration=hold_duration,
                reason="error",
                error=str(exc),
            )

    def abort(self) -> None:
        """强制中止录音并丢弃缓存（程序退出时调用）。"""
        with self._lock:
            self._session += 1
            self._active_token = None
            prepared, self._prepared = self._prepared, None
            self._is_recording = False
            timer = self._max_timer
            self._max_timer = None
            stream = self._stream
            self._stream = None
            self._frames.clear()

        if timer is not None:
            timer.cancel()
        self._close_stream(stream)
        if prepared:
            self._close_stream(prepared.stream, started=False)

    @staticmethod
    def _write_wav_atomic(output_path: Path, pcm: np.ndarray, rate: int, channels: int) -> None:
        """先同步完整 WAV，在 Windows 上以不覆盖已有文件的方式发布。"""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if output_path.exists():
            raise FileExistsError("已有同名录音，已保留原文件")
        tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
        pcm_int16 = np.ascontiguousarray(pcm, dtype=np.int16)
        try:
            with tmp_path.open("wb") as stream:
                with wave.open(stream, "wb") as wf:
                    wf.setnchannels(channels)
                    wf.setsampwidth(2)
                    wf.setframerate(rate)
                    wf.writeframes(memoryview(pcm_int16).cast("B"))
                stream.flush()
                os.fsync(stream.fileno())
            os.rename(tmp_path, output_path)
        finally:
            tmp_path.unlink(missing_ok=True)
