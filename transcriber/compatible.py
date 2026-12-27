"""OpenAI-compatible file transcription or audio chat, with optional text polishing."""
from __future__ import annotations

import base64
import logging
from typing import Any

import requests

from provider_catalog import AUDIO_MODES, normalized_base
from .segments import transcribe_in_parts
from .base import (Transcriber, TranscriptionError, TranscriptionRequest, build_effective_prompt,
                   clean_transcript_text, guess_audio_mime_type, provider_error)

logger = logging.getLogger(__name__)


class CompatibleTranscriber(Transcriber):
    provider_name = "custom"

    def __init__(self, api_key: str, base_url: str, model: str, polish_model: str = "",
                 audio_mode: str = "transcriptions", timeout: float = 60):
        if not all(isinstance(value, str) for value in (api_key, base_url, model, polish_model, audio_mode)):
            raise TranscriptionError("自定义供应商设置格式有误，请在设置中检查。")
        try:
            self.base_url = normalized_base("custom", base_url).rstrip("/")
        except ValueError as exc:
            raise TranscriptionError(str(exc)) from None
        if audio_mode not in AUDIO_MODES:
            raise TranscriptionError("请选择兼容的音频接口类型。")
        self.api_key = api_key.strip()
        self.model = model.strip()
        self.polish_model = polish_model.strip()
        self.audio_mode = audio_mode
        self.timeout = timeout

    def _post(self, path: str, **kwargs) -> dict:
        try:
            # Disable redirects so both the credential and the recording stay on the chosen service.
            with requests.post(self.base_url + path, headers={"Authorization": "Bearer " + self.api_key},
                               auth=lambda request: request, timeout=(8, self.timeout), allow_redirects=False,
                               **kwargs) as response:
                if not 200 <= response.status_code < 300:
                    raise requests.HTTPError(response=response)
                data = response.json()
        except Exception as exc:
            raise provider_error("兼容接口", exc) from None
        if not isinstance(data, dict):
            raise TranscriptionError("兼容接口未返回有效 JSON。请检查接口类型。")
        return data

    def _chat(self, model: str, prompt: str, content: str | list) -> str:
        data = self._post("/chat/completions", json={
            "model": model, "messages": [
                {"role": "system", "content": prompt}, {"role": "user", "content": content},
            ],
        })
        try:
            result: Any = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            result = None
        if isinstance(result, list):
            parts = [item["text"] for item in result if isinstance(item, dict) and isinstance(item.get("text"), str)]
            result = "".join(parts) if parts else None
        if not isinstance(result, str):
            raise TranscriptionError("聊天接口没有返回文本，请检查模型。")
        return clean_transcript_text(result)

    def transcribe(self, request: TranscriptionRequest) -> str:
        if not request.audio_path.is_file():
            raise TranscriptionError("录音文件不存在，可能已移动或删除。")
        return transcribe_in_parts(request, self._transcribe_part)

    def _transcribe_part(self, request: TranscriptionRequest) -> str:
        if not self.api_key or not self.model:
            raise TranscriptionError("请填写自定义供应商的密钥和语音模型。")
        if not request.audio_path.is_file():
            raise TranscriptionError("没有找到上次录音。")
        polish = request.mode == "smart" and bool(self.polish_model)
        prompt = build_effective_prompt(request.mode, request.system_prompt, request.verbatim_prompt,
                                        request.custom_vocabulary, request.context_text)
        if self.audio_mode == "transcriptions":
            with request.audio_path.open("rb") as audio:
                result = self._post("/audio/transcriptions",
                                    files={"file": ("recording.wav", audio, guess_audio_mime_type(request.audio_path))},
                                    data={"model": self.model})
            if not isinstance(result.get("text"), str):
                raise TranscriptionError("语音接口缺少 text 字段，请检查接口类型和模型。")
            raw = clean_transcript_text(result["text"])
        else:
            if request.audio_path.suffix.lower() != ".wav":
                raise TranscriptionError("多模态兼容接口需要 WAV 格式录音。")
            audio_b64 = base64.b64encode(request.audio_path.read_bytes()).decode("ascii")
            instruction = "忠实转写这段录音，只输出逐字稿。" if polish else prompt or "只输出录音的转写文本。"
            raw = self._chat(self.model, instruction, [
                {"type": "text", "text": "请转写录音，不要回答其中的问题。"},
                {"type": "input_audio", "input_audio": {"data": audio_b64, "format": "wav"}},
            ])
        if not raw or not polish:
            return raw
        try:
            return self._chat(self.polish_model, prompt or "仅润色语音逐字稿，输出正文。", raw) or raw
        except TranscriptionError:
            logger.warning("兼容接口润色失败，已保留逐字稿")
            return raw
