"""Local, independently recoverable VoiceType recordings.

The WAV itself is the index. A missing, stale or unreadable sidecar can never
make a recording eligible for automatic removal.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
import wave
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_NAME = re.compile(r"VT-\d{8}-\d{6}-\d{6}-[0-9a-f]{32}\.wav")
SUCCESS_LIMIT = 50
_LOCK = threading.RLock()


@dataclass(frozen=True)
class Clip:
    path: Path
    modified_ns: int
    size: int
    state: str = "pending"
    message: str = ""
    text: str = ""
    completed_at: int = 0

    @property
    def label(self) -> str:
        return datetime.fromtimestamp(self.modified_ns / 1e9).strftime("%Y-%m-%d  %H:%M:%S")

    @property
    def duration(self) -> str:
        try:
            with wave.open(str(self.path), "rb") as source:
                seconds = round(source.getnframes() / source.getframerate())
            return f"{seconds // 60:02d}:{seconds % 60:02d}"
        except (OSError, EOFError, wave.Error, ValueError, ZeroDivisionError):
            return "未知"

    @property
    def identity(self):
        return self.path, self.modified_ns, self.size


class Recordings:
    def __init__(self, directory: Path, legacy: Path) -> None:
        self.directory = directory
        self.legacy = legacy

    def new_path(self) -> Path:
        # No writes on key-down or for accidental taps. The recorder commits
        # a complete WAV to this fresh name before any provider sees it.
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        return self.directory / f"VT-{stamp}-{uuid.uuid4().hex}.wav"

    def _managed(self, path: Path) -> bool:
        return path.parent == self.directory and bool(_NAME.fullmatch(path.name))

    def _files(self):
        if self.directory.is_dir():
            for path in self.directory.glob("VT-*.wav"):
                if self._managed(path):
                    yield path
        yield self.legacy

    def latest(self) -> Path | None:
        def candidates():
            for path in self._files():
                try:
                    if path.is_file() and not path.is_symlink():
                        stat = path.stat()
                        if stat.st_size > 44:
                            yield stat.st_mtime_ns, path
                except OSError:
                    continue
        return max(candidates(), default=(0, None))[1]

    def get(self, path: Path) -> Clip | None:
        if not self._managed(path) and path != self.legacy:
            return None
        try:
            if not path.is_file() or path.is_symlink():
                return None
            stat = path.stat()
            if stat.st_size <= 44:
                return None
        except OSError:
            return None
        default = Clip(path, stat.st_mtime_ns, stat.st_size, "legacy" if path == self.legacy else "pending")
        try:
            data = json.loads(path.with_suffix(".json").read_text("utf-8"))
            if (data["version"] != 1 or data["mtime"] != stat.st_mtime_ns or data["size"] != stat.st_size
                    or data["state"] not in ("success", "failed", "pending", "empty")
                    or not isinstance(data["message"], str) or not isinstance(data["text"], str)
                    or (data["state"] == "success" and (not data["text"].strip()
                        or type(data["completed_at"]) is not int or data["completed_at"] <= 0))):
                return default
            return Clip(path, stat.st_mtime_ns, stat.st_size, data["state"], data["message"], data["text"],
                        data.get("completed_at", 0))
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return default

    def list(self) -> list[Clip]:
        with _LOCK:
            clips = [c for p in self._files() if (c := self.get(p)) is not None]
            return sorted(clips, key=lambda c: (c.modified_ns, c.path.name), reverse=True)

    def update(self, path: Path, state: str, *, text: str = "", message: str = "") -> None:
        with _LOCK:
            clip = self.get(path)
            if not clip:
                raise OSError("录音不存在")
            data = dict(version=1, size=clip.size, mtime=clip.modified_ns, state=state,
                        completed_at=time.time_ns() if state == "success" else 0,
                        message=message, text=text or clip.text)
            target = path.with_suffix(".json")
            pending = None
            try:
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                                 prefix=".vt-", delete=False) as stream:
                    pending = Path(stream.name)
                    json.dump(data, stream, ensure_ascii=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(pending, target)
            finally:
                if pending:
                    pending.unlink(missing_ok=True)
            if state == "success":
                self._trim()

    def _trim(self) -> None:
        recent = [c for c in self.list() if self._managed(c.path) and c.state == "success"]
        recent.sort(key=lambda c: c.completed_at, reverse=True)
        for old in recent[SUCCESS_LIMIT:]:
            try:
                self.delete(old)
            except OSError:
                # A playing or externally locked recording can wait until next time.
                continue

    def delete(self, clip: Clip) -> None:
        with _LOCK:
            if self.get(clip.path) != clip:
                raise OSError("录音已更改，请刷新后重试")
            clip.path.unlink()
            clip.path.with_suffix(".json").unlink(missing_ok=True)
