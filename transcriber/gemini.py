"""Google Gemini 语音转写与一步润色后端（基于官方 google-genai SDK Interactions API）。"""

from __future__ import annotations

import base64
import logging
from typing import Any

from google import genai

from provider_catalog import BASE_URLS, normalized_base

from .segments import transcribe_in_parts
from .base import (
    Transcriber,
    TranscriptionError,
    TranscriptionRequest,
    build_effective_prompt,
    clean_transcript_text,
    guess_audio_mime_type,
    provider_error,
)

logger = logging.getLogger(__name__)

# 小于 15MB 直接走内联 Base64 音频，省去 Files API 上传往返以降低延迟
_INLINE_AUDIO_LIMIT_BYTES = 15 * 1024 * 1024


class GeminiTranscriber(Transcriber):
    """Google GenAI SDK 后端。

    - 默认使用当前最新快速多模态模型 `gemini-helium`（替代已弃用的 `gemini-2.5-flash`），
      通过 Interactions API 将音频与 System Prompt 一步发送，直接完成听写与去口癖润色。
    - 若用户在 config.yaml 中将 model 设为 `gemini-transcribe-1`，则自动切换到专用
      v1beta 听写配置（支持 smart / verbatim 模式与最多 1000 条 custom_vocabulary）。
    """

    provider_name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-helium",
        timeout: float = 60.0,
        base_url: str = "",
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = (model or "gemini-helium").strip()
        self.timeout = float(timeout)
        self.base_url = normalized_base("gemini", base_url)
        self._client: genai.Client | None = None
        self._beta_client: genai.Client | None = None

    def _get_client(self, use_v1beta: bool = False) -> genai.Client:
        if not self.api_key:
            raise TranscriptionError(
                "未配置 Google Gemini API Key，请在 .env 中设置 GEMINI_API_KEY 或在 config.yaml 中填写。"
            )
        timeout_ms = max(1000, int(self.timeout * 1000))
        options = {"timeout": timeout_ms, "client_args": {"follow_redirects": False}}
        if self.base_url != BASE_URLS["gemini"]:
            options["base_url"] = self.base_url
        if use_v1beta:
            if self._beta_client is None:
                self._beta_client = genai.Client(
                    api_key=self.api_key,
                    http_options={**options, "api_version": "v1beta"},
                )
            return self._beta_client

        if self._client is None:
            self._client = genai.Client(
                api_key=self.api_key,
                http_options=options,
            )
        return self._client

    def transcribe(self, request: TranscriptionRequest) -> str:
        if not request.audio_path.is_file():
            raise TranscriptionError("录音文件不存在，可能已移动或删除。")
        return transcribe_in_parts(request, self._transcribe_part)

    def _transcribe_part(self, request: TranscriptionRequest) -> str:
        if not request.audio_path.exists():
            raise TranscriptionError(f"音频缓存文件不存在: {request.audio_path}")

        if self.model.startswith("gemini-transcribe"):
            return self._transcribe_with_dedicated_model(request)
        return self._transcribe_with_multimodal_model(request)

    def _transcribe_with_multimodal_model(self, request: TranscriptionRequest) -> str:
        client = self._get_client(use_v1beta=False)
        mime_type = guess_audio_mime_type(request.audio_path)
        effective_prompt = build_effective_prompt(
            mode=request.mode,
            system_prompt=request.system_prompt,
            verbatim_prompt=request.verbatim_prompt,
            custom_vocabulary=request.custom_vocabulary,
            context_text=request.context_text,
        )

        user_instruction = (
            "请忠实逐字转写这段音频，仅输出转写文本。"
            if request.mode == "verbatim"
            else "请转写并按系统指令润色这段音频，仅输出最终可粘贴的纯文本。"
        )

        file_size = request.audio_path.stat().st_size
        uploaded_file: Any = None
        try:
            logger.info("调用 Google Gemini %s (mode=%s)...", self.model, request.mode)
            if file_size <= _INLINE_AUDIO_LIMIT_BYTES:
                audio_b64 = base64.b64encode(request.audio_path.read_bytes()).decode("ascii")
                audio_item: dict[str, Any] = {
                    "type": "audio",
                    "data": audio_b64,
                    "mime_type": mime_type,
                }
            else:
                uploaded_file = client.files.upload(file=str(request.audio_path))
                audio_item = {
                    "type": "audio",
                    "uri": uploaded_file.uri,
                    "mime_type": getattr(uploaded_file, "mime_type", None) or mime_type,
                }

            interaction = client.interactions.create(
                model=self.model,
                system_instruction=effective_prompt,
                input=[
                    {"type": "text", "text": user_instruction},
                    audio_item,
                ],
                store=False,
            )
            result = getattr(interaction, "output_text", None)
            if not isinstance(result, str):
                raise TranscriptionError("Gemini 响应中缺少转写文本")
            return clean_transcript_text(result)
        except TranscriptionError:
            raise
        except Exception as exc:
            raise provider_error("Google Gemini", exc) from None
        finally:
            if uploaded_file is not None and getattr(uploaded_file, "name", None):
                try:
                    client.files.delete(name=uploaded_file.name)
                except Exception:
                    pass

    def _transcribe_with_dedicated_model(self, request: TranscriptionRequest) -> str:
        """支持专用听写模型 gemini-transcribe-1（需要 v1beta 与 transcription_config）。"""
        client = self._get_client(use_v1beta=True)
        mime_type = guess_audio_mime_type(request.audio_path)
        uploaded_file: Any = None
        try:
            logger.info("调用 Google Gemini 专用听写模型 %s (mode=%s)...", self.model, request.mode)
            uploaded_file = client.files.upload(file=str(request.audio_path))
            transcription_cfg: dict[str, Any] = {
                "mode": "smart" if request.mode == "smart" else "verbatim",
            }
            vocab = [w.strip() for w in request.custom_vocabulary if w.strip()]
            if vocab:
                transcription_cfg["custom_vocabulary"] = vocab[:1000]

            interaction = client.interactions.create(
                model=self.model,
                input=[
                    {
                        "type": "audio",
                        "uri": uploaded_file.uri,
                        "mime_type": getattr(uploaded_file, "mime_type", None) or mime_type,
                    }
                ],
                generation_config={"transcription_config": transcription_cfg},
                store=False,
            )
            result = getattr(interaction, "output_text", None)
            if not isinstance(result, str):
                raise TranscriptionError("Gemini 响应中缺少转写文本")
            return clean_transcript_text(result)
        except TranscriptionError:
            raise
        except Exception as exc:
            raise provider_error("Google Gemini", exc) from None
        finally:
            if uploaded_file is not None and getattr(uploaded_file, "name", None):
                try:
                    client.files.delete(name=uploaded_file.name)
                except Exception:
                    pass
