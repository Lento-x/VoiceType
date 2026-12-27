"""Lossless, silence-aware segmentation of VoiceType PCM recordings."""
from __future__ import annotations

import tempfile
import wave
from dataclasses import replace
from pathlib import Path
from typing import Callable

import numpy as np

from .base import TranscriptionError, TranscriptionRequest

MAX_SECONDS = 110
MAX_PCM_BYTES = 8 * 1024 * 1024 - 44


def _ranges(source: wave.Wave_read) -> list[tuple[int, int]]:
    """Return contiguous half-open frame ranges. Only read near potential cuts."""
    rate, total = source.getframerate(), source.getnframes()
    width = source.getnchannels() * source.getsampwidth()
    limit = min(rate * MAX_SECONDS, MAX_PCM_BYTES // width)
    if not limit:
        raise TranscriptionError("录音采样格式无效，请检查音频设置。")
    result = []
    start = 0
    while total - start > limit:
        # Keep the last phrase together, even when the file is just above the limit.
        end = min(start + limit, total - min(rate * 8, limit // 4))
        begin = max(start + limit // 2, end - rate * 12)
        step = max(1, rate // 50)
        count = (end - begin) // step
        if count >= 10:
            source.setpos(begin)
            audio = source.readframes(count * step)
            if len(audio) != count * step * width:
                raise TranscriptionError("录音文件不完整，无法安全分段。")
            # Quietest 200 ms in the final 12 s. Prefer the later cut on ties.
            pcm = np.frombuffer(audio, dtype="<i2").reshape(count, -1).astype(np.float64)
            energy = np.sum(pcm * pcm, axis=1)
            windows = np.convolve(energy, np.ones(10), mode="valid")
            best = len(windows) - 1 - int(np.argmin(windows[::-1]))
            end = begin + (best + 5) * step
        result.append((start, end))
        start = end
    result.append((start, total))
    return result


def join_results(parts: list[str]) -> str:
    result = ""
    for value in parts:
        text = value.strip()
        if not text:
            continue
        if result and result[-1].isascii() and text[0].isascii() and text[0].isalnum() and (
                result[-1].isalnum() or result[-1] in ".,;:!?"):
            result += " "
        result += text
    return result


def transcribe_in_parts(request: TranscriptionRequest,
                        recognize: Callable[[TranscriptionRequest], str]) -> str:
    """The original stays untouched. No partial result reaches the input field."""
    path = request.audio_path
    if path.suffix.lower() != ".wav" or path.stat().st_size < 16000:
        return recognize(request)
    try:
        source = wave.open(str(path), "rb")
    except (wave.Error, EOFError):
        raise TranscriptionError("无法读取 WAV 录音，请检查文件是否完整。") from None
    with source:
        if source.getsampwidth() != 2:
            raise TranscriptionError("录音需要 16 位 PCM WAV 格式。")
        ranges = _ranges(source)
        if len(ranges) == 1:
            return recognize(request)
        parts = []
        with tempfile.TemporaryDirectory(prefix="VoiceType-parts-") as folder:
            segment = Path(folder) / "recording.wav"
            for index, (start, end) in enumerate(ranges, 1):
                if request.progress:
                    request.progress(index, len(ranges))
                source.setpos(start)
                audio = source.readframes(end - start)
                if len(audio) != (end - start) * 2 * source.getnchannels():
                    raise TranscriptionError("录音文件不完整，已停止分段转写。")
                try:
                    with wave.open(str(segment), "wb") as output:
                        output.setparams(source.getparams()._replace(nframes=end - start))
                        output.writeframes(audio)
                    text = recognize(replace(request, audio_path=segment))
                    if not text.strip() and np.max(np.abs(np.frombuffer(audio, "<i2").astype(np.int32))) > 512:
                        raise TranscriptionError("该段有声音但未识别出文字，请试听后重试。")
                    parts.append(text)
                except TranscriptionError as exc:
                    raise TranscriptionError(f"第 {index}/{len(ranges)} 段失败 · {exc}") from None
                except OSError:
                    raise TranscriptionError(f"第 {index}/{len(ranges)} 段处理失败，请检查磁盘空间和网络。") from None
        return join_results(parts)
