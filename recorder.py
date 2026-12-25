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
        max_duration_seconds: float = 120.0,
        on_level: Callable[[float], None] | None = None,
        on_max_duration: Callable[[], None] | None = None,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.channels = int(channels)
        self.device_spec = device
        self.max_duration_seconds = float(max_duration_seconds)
        self._on_level = on_level
        self._on_max_duration = on_max_duration

        self._lock = threading.Lock()
        self._stream: sd.InputStream | None = None
        self._frames: list[np.ndarray] = []
        self._is_recording: bool = False
        self._start_time: float = 0.0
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
    ) -> None:
        with self._lock:
            if sample_rate is not None:
                self.sample_rate = int(sample_rate)
            if channels is not None:
                self.channels = int(channels)
            self.device_spec = device
            if max_duration_seconds is not None:
                self.max_duration_seconds = float(max_duration_seconds)

    def _audio_callback(
        self,
        indata: np.ndarray,
        frames: int,
        time_info: object,
        status: sd.CallbackFlags,
    ) -> None:
        if status:
            logger.debug("音频采集状态提示: %s", status)

        chunk = indata.copy()
        with self._lock:
            if not self._is_recording:
                return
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

    def start(self) -> bool:
        """开始采集麦克风音频。若已在录音则返回 False。"""
        with self._lock:
            if self._is_recording:
                return False

            self._frames = []
            self._last_level_ts = 0.0
            resolved_device = resolve_input_device(self.device_spec)

            try:
                stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=self.channels,
                    dtype="int16",
                    device=resolved_device,
                    blocksize=int(self.sample_rate * 0.03),  # 30ms 块，低延迟
                    callback=self._audio_callback,
                )
                stream.start()
            except Exception as exc:
                logger.error("启动麦克风录音失败: %s", exc)
                raise RuntimeError(f"无法打开麦克风设备: {exc}") from exc

            self._stream = stream
            self._is_recording = True
            self._start_time = time.monotonic()

            if self.max_duration_seconds > 0 and self._on_max_duration is not None:
                timer = threading.Timer(self.max_duration_seconds, self._handle_max_duration)
                timer.daemon = True
                timer.start()
                self._max_timer = timer

            logger.info(
                "开始录音 (rate=%dHz, ch=%d, device=%s)",
                self.sample_rate,
                self.channels,
                resolved_device if resolved_device is not None else "default",
            )
            return True

    def _handle_max_duration(self) -> None:
        logger.info("达到最大录音时长 %.1fs，自动触发停止", self.max_duration_seconds)
        if self._on_max_duration is not None:
            try:
                self._on_max_duration()
            except Exception as exc:
                logger.error("最大录音时长回调异常: %s", exc)

    def stop(self, output_path: Path, min_duration_seconds: float = 0.4) -> RecordingResult:
        """停止录音；若满足最小时长则原子写入 WAV 文件，否则直接丢弃。"""
        with self._lock:
            if not self._is_recording:
                return RecordingResult(saved=False, duration=0.0, reason="not_recording")

            self._is_recording = False
            hold_duration = max(0.0, time.monotonic() - self._start_time)

            timer = self._max_timer
            self._max_timer = None
            stream = self._stream
            self._stream = None

        if timer is not None:
            timer.cancel()

        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception as exc:
                logger.warning("关闭音频输入流时出现异常: %s", exc)

        with self._lock:
            frames = list(self._frames)
            self._frames.clear()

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
            audio_duration = len(pcm) / float(self.sample_rate)
            if audio_duration < min_duration_seconds * 0.5:
                logger.info("实际采集音频过短 (%.2fs)，丢弃", audio_duration)
                return RecordingResult(saved=False, duration=audio_duration, reason="too_short")

            self._write_wav_atomic(output_path, pcm)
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
            self._is_recording = False
            timer = self._max_timer
            self._max_timer = None
            stream = self._stream
            self._stream = None
            self._frames.clear()

        if timer is not None:
            timer.cancel()
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def _write_wav_atomic(self, output_path: Path, pcm: np.ndarray) -> None:
        """以原子替换方式写入 16-bit PCM WAV，避免中断导致旧缓存损坏。"""
        output_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
        pcm_int16 = np.ascontiguousarray(pcm, dtype=np.int16)
        with wave.open(str(tmp_path), "wb") as wf:
            wf.setnchannels(self.channels)
            wf.setsampwidth(2)  # 16-bit PCM
            wf.setframerate(self.sample_rate)
            wf.writeframes(pcm_int16.tobytes())
        os.replace(tmp_path, output_path)
