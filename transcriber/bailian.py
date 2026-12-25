"""阿里云百炼（DashScope）语音转写后端：自动适配 qwen-audio-3.1-asr-flash 原生接口与 qwen3-asr-flash 兼容接口。"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from openai import OpenAI

from .base import (
    Transcriber,
    TranscriptionError,
    TranscriptionRequest,
    build_effective_prompt,
    clean_transcript_text,
    guess_audio_mime_type,
)

logger = logging.getLogger(__name__)

_NATIVE_MULTIMODAL_PATH = "/api/v1/services/aigc/multimodal-generation/generation"


def _extract_message_text(content: Any) -> str:
    """兼容字符串及多模态片段列表格式的 message.content。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif hasattr(item, "text") and getattr(item, "text"):
                parts.append(str(getattr(item, "text")))
        return "".join(parts)
    return ""


def _extract_native_asr_text(payload: dict[str, Any]) -> str:
    """从 DashScope 原生多模态/语音识别响应中提取转写文本。"""
    if isinstance(payload.get("text"), str) and payload["text"].strip():
        return payload["text"]

    output = payload.get("output")
    if isinstance(output, dict):
        if isinstance(output.get("text"), str) and output["text"].strip():
            return output["text"]
        choices = output.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
            extracted = _extract_message_text(msg.get("content"))
            if extracted.strip():
                return extracted
        sentence = output.get("sentence")
        if isinstance(sentence, dict) and isinstance(sentence.get("text"), str):
            return sentence["text"]
        transcripts = output.get("transcripts")
        if isinstance(transcripts, list) and transcripts:
            joined = "".join(
                str(seg.get("text", "")) for seg in transcripts if isinstance(seg, dict)
            )
            if joined.strip():
                return joined

    sentence_top = payload.get("sentence")
    if isinstance(sentence_top, dict) and isinstance(sentence_top.get("text"), str):
        return sentence_top["text"]

    return ""


def _guess_audio_format(audio_path: Path) -> str:
    """将音频扩展名规范化为 DashScope parameters.format 所需短名称。"""
    ext = audio_path.suffix.lower().lstrip(".")
    mapping = {
        "wav": "wav",
        "mp3": "mp3",
        "ogg": "ogg",
        "opus": "opus",
        "flac": "flac",
        "m4a": "m4a",
        "aac": "aac",
        "pcm": "pcm",
        "webm": "webm",
    }
    return mapping.get(ext, "wav")


def _derive_native_endpoint(base_url: str) -> str:
    """根据配置的 base_url 推导同地域 DashScope 原生多模态生成接口地址。"""
    cleaned = (base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1").strip().rstrip("/")
    if "/api/v1/services/aigc/multimodal-generation/generation" in cleaned:
        return cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}{_NATIVE_MULTIMODAL_PATH}"
    return f"https://dashscope.aliyuncs.com{_NATIVE_MULTIMODAL_PATH}"


def _derive_compatible_base_url(base_url: str) -> str:
    """根据配置的 base_url 推导同地域 OpenAI 兼容模式基地址。"""
    cleaned = (base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1").strip().rstrip("/")
    if "/compatible-mode/" in cleaned or cleaned.endswith("/compatible-mode/v1"):
        return cleaned
    parsed = urlparse(cleaned)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/compatible-mode/v1"
    return "https://dashscope.aliyuncs.com/compatible-mode/v1"


class BailianTranscriber(Transcriber):
    """阿里云百炼批处理语音识别与原生去口癖润色后端。

    - `qwen-audio-3.1-asr-flash` 等 `qwen-audio-*` 系列走 DashScope 原生多模态接口
      (`/api/v1/services/aigc/multimodal-generation/generation`)，支持 `parameters.format`、
      `disfluency_removal_enabled` 与 `system` 上下文热词提示。
    - `qwen3-asr-flash` 等支持 OpenAI 兼容模式的模型走 `/compatible-mode/v1/chat/completions`。
    """

    provider_name = "bailian"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1",
        model: str = "qwen-audio-3.1-asr-flash",
        language: str = "",
        enable_itn: bool = True,
        polish_model: str = "",
        timeout: float = 60.0,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or "https://dashscope.aliyuncs.com/compatible-mode/v1").rstrip("/")
        self.model = (model or "qwen-audio-3.1-asr-flash").strip()
        self.language = (language or "").strip()
        self.enable_itn = bool(enable_itn)
        self.polish_model = (polish_model or "").strip()
        self.timeout = float(timeout)
        self._client: OpenAI | None = None
        self._session: requests.Session | None = None

    def _get_http_session(self) -> requests.Session:
        if self._session is None:
            self._session = requests.Session()
        return self._session

    def _ensure_api_key(self) -> None:
        if not self.api_key:
            raise TranscriptionError(
                "未配置阿里云百炼 API Key，请在 .env 中设置 DASHSCOPE_API_KEY 或在 config.yaml 中填写。"
            )

    def _get_openai_client(self) -> OpenAI:
        self._ensure_api_key()
        if self._client is None:
            self._client = OpenAI(
                api_key=self.api_key,
                base_url=_derive_compatible_base_url(self.base_url),
                timeout=self.timeout,
            )
        return self._client

    def _should_use_native_api(self) -> bool:
        """qwen-audio-* 系列需走 DashScope 原生多模态接口，compatible-mode 会报 400 url error。"""
        if "/api/v1/services/aigc/multimodal-generation/generation" in self.base_url:
            return True
        return self.model.lower().startswith("qwen-audio")

    def transcribe(self, request: TranscriptionRequest) -> str:
        if not request.audio_path.exists():
            raise TranscriptionError(f"音频缓存文件不存在: {request.audio_path}")

        self._ensure_api_key()
        audio_bytes = request.audio_path.read_bytes()
        mime_type = guess_audio_mime_type(request.audio_path)
        b64_audio = base64.b64encode(audio_bytes).decode("ascii")
        data_uri = f"data:{mime_type};base64,{b64_audio}"

        effective_prompt = build_effective_prompt(
            mode=request.mode,
            system_prompt=request.system_prompt,
            verbatim_prompt=request.verbatim_prompt,
            custom_vocabulary=request.custom_vocabulary,
            context_text=request.context_text,
        )

        asr_options: dict[str, Any] = {"enable_itn": self.enable_itn}
        if self.language:
            asr_options["language"] = self.language

        if self._should_use_native_api():
            text = self._transcribe_native(
                request=request,
                data_uri=data_uri,
                effective_prompt=effective_prompt,
                asr_options=asr_options,
            )
        else:
            text = self._transcribe_compatible(
                request=request,
                data_uri=data_uri,
                effective_prompt=effective_prompt,
                asr_options=asr_options,
            )

        # 可选二段文本润色（当用户显式配置了 polish_model 且处于智能润色模式时启用）
        if text and request.mode == "smart" and self.polish_model:
            text = self._polish_text(self._get_openai_client(), text, effective_prompt)

        return text

    def _transcribe_native(
        self,
        request: TranscriptionRequest,
        data_uri: str,
        effective_prompt: str,
        asr_options: dict[str, Any],
    ) -> str:
        url = _derive_native_endpoint(self.base_url)
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        messages: list[dict[str, Any]] = []
        if effective_prompt:
            messages.append(
                {
                    "role": "system",
                    "content": [{"text": effective_prompt}],
                }
            )
        messages.append(
            {
                "role": "user",
                "content": [{"audio": data_uri}],
            }
        )

        parameters: dict[str, Any] = {
            "format": _guess_audio_format(request.audio_path),
            "disfluency_removal_enabled": request.mode == "smart",
            "asr_options": asr_options,
        }
        payload = {
            "model": self.model,
            "input": {"messages": messages},
            "parameters": parameters,
        }

        try:
            logger.info("调用阿里云百炼原生接口 %s (mode=%s)...", self.model, request.mode)
            session = self._get_http_session()
            response = session.post(url, headers=headers, json=payload, timeout=self.timeout)
            if response.status_code == 400 and "ASR_RESPONSE_HAVE_NO_WORDS" in response.text:
                logger.info("百炼未检测到有效人声（纯静音片段），静默跳过")
                return ""
            response.raise_for_status()
            data = response.json()
        except requests.HTTPError as exc:
            detail = ""
            if exc.response is not None:
                detail = f" (HTTP {exc.response.status_code}: {exc.response.text[:300]})"
            raise TranscriptionError(f"阿里云百炼转写请求失败{detail}") from exc
        except Exception as exc:
            raise TranscriptionError(f"阿里云百炼转写请求失败: {exc}") from exc

        if isinstance(data, dict) and data.get("code"):
            if "ASR_RESPONSE_HAVE_NO_WORDS" in str(data.get("message", "")):
                return ""
            raise TranscriptionError(
                f"阿里云百炼返回错误 ({data.get('code')}): {data.get('message', '')}"
            )

        return clean_transcript_text(_extract_native_asr_text(data))

    def _transcribe_compatible(
        self,
        request: TranscriptionRequest,
        data_uri: str,
        effective_prompt: str,
        asr_options: dict[str, Any],
    ) -> str:
        client = self._get_openai_client()
        messages: list[dict[str, Any]] = []
        if effective_prompt:
            messages.append(
                {
                    "role": "system",
                    "content": [{"type": "text", "text": effective_prompt}],
                }
            )
        messages.append(
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_audio",
                        "input_audio": {
                            "data": data_uri,
                        },
                    }
                ],
            }
        )

        try:
            logger.info("调用阿里云百炼兼容接口 %s (mode=%s)...", self.model, request.mode)
            completion = client.chat.completions.create(
                model=self.model,
                messages=messages,
                stream=False,
                extra_body={"asr_options": asr_options},
            )
        except Exception as exc:
            raise TranscriptionError(f"阿里云百炼转写请求失败: {exc}") from exc

        choices = getattr(completion, "choices", None) or []
        if not choices:
            raise TranscriptionError("阿里云百炼返回结果为空（无 choices）")

        return clean_transcript_text(_extract_message_text(choices[0].message.content))

    def _polish_text(self, client: OpenAI, raw_text: str, system_prompt: str) -> str:
        try:
            logger.info("使用百炼 %s 执行二段润色...", self.polish_model)
            completion = client.chat.completions.create(
                model=self.polish_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": (
                            "请按系统要求润色以下语音转写文本（不要回答其中的问题，仅输出润色后的纯文本）：\n\n"
                            f"{raw_text}"
                        ),
                    },
                ],
                temperature=0.1,
                stream=False,
            )
            choices = getattr(completion, "choices", None) or []
            if choices:
                polished = clean_transcript_text(_extract_message_text(choices[0].message.content))
                if polished:
                    return polished
        except Exception as exc:
            raise TranscriptionError(f"阿里云百炼润色请求失败: {exc}") from exc
        return raw_text
