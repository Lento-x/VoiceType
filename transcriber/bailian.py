"""阿里云百炼（DashScope）语音转写后端：自动适配 qwen-audio-3.1-asr-flash 原生接口与 qwen3-asr-flash 兼容接口。"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

import requests
from openai import DefaultHttpxClient, OpenAI

from provider_catalog import bailian_routes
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

def _extract_message_text(content: Any) -> str | None:
    """区分静音空串和没有文本的异常响应，避免将 None、字典等粘贴到用户文档。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            value = item.get("text") if isinstance(item, dict) else getattr(item, "text", None)
            if isinstance(value, str):
                parts.append(value)
        if parts:
            return "".join(parts)
    return None


def _extract_native_asr_text(payload: dict[str, Any]) -> str:
    """兼容 DashScope 原生文本、消息片段、分句和多段转写。"""
    output = payload.get("output")
    output = output if isinstance(output, dict) else {}
    choices = output.get("choices")
    message = None
    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
        message = choices[0].get("message")

    def sentence_text(data):
        sentence = data.get("sentence")
        return sentence.get("text") if isinstance(sentence, dict) else None

    candidates = [
        payload.get("text"), output.get("text"),
        _extract_message_text(message.get("content")) if isinstance(message, dict) else None,
        sentence_text(output), _extract_message_text(output.get("transcripts")), sentence_text(payload),
    ]
    texts = [text for text in candidates if isinstance(text, str)]
    if not texts:
        raise TranscriptionError("百炼响应中缺少转写文本")
    return next((text for text in texts if text.strip()), "")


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
    try:
        native, _ = bailian_routes(base_url)
        return native + "/services/aigc/multimodal-generation/generation"
    except ValueError:
        raise TranscriptionError("请检查百炼的接口地址") from None


def _derive_compatible_base_url(base_url: str) -> str:
    try:
        return bailian_routes(base_url)[1]
    except ValueError:
        raise TranscriptionError("请检查百炼的接口地址") from None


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
            self._session.auth = lambda request: request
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
                http_client=DefaultHttpxClient(follow_redirects=False, timeout=self.timeout),
                timeout=self.timeout,
            )
        return self._client

    def _should_use_native_api(self) -> bool:
        """qwen-audio-* 系列需走 DashScope 原生多模态接口，compatible-mode 会报 400 url error。"""
        if "/api/v1/services/aigc/multimodal-generation/generation" in self.base_url:
            return True
        return self.model.lower().startswith("qwen-audio")

    def transcribe(self, request: TranscriptionRequest) -> str:
        if not request.audio_path.is_file():
            raise TranscriptionError("录音文件不存在，可能已移动或删除。")
        return transcribe_in_parts(request, self._transcribe_part)

    def _transcribe_part(self, request: TranscriptionRequest) -> str:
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
            try:
                text = self._polish_text(self._get_openai_client(), text, effective_prompt) or text
            except Exception as exc:
                logger.warning("百炼二段润色失败，保留逐字稿 (%s)", type(exc).__name__)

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
            response = session.post(url, headers=headers, json=payload, timeout=self.timeout, allow_redirects=False)
            if response.status_code in {301, 302, 303, 307, 308}:
                raise requests.HTTPError(response=response)
            if response.status_code == 400 and "ASR_RESPONSE_HAVE_NO_WORDS" in response.text:
                logger.info("百炼未检测到有效人声（纯静音片段），静默跳过")
                return ""
            response.raise_for_status()
            data = response.json()
        except Exception as exc:
            raise provider_error("阿里云百炼", exc) from None

        if not isinstance(data, dict):
            raise TranscriptionError("百炼未返回有效的转写数据")
        if data.get("code"):
            if "ASR_RESPONSE_HAVE_NO_WORDS" in (str(data["code"]) + str(data.get("message", ""))):
                return ""
            raise TranscriptionError("百炼接口返回错误，请检查密钥、模型与额度。")
        return clean_transcript_text(_extract_native_asr_text(data))

    def _transcribe_compatible(
        self,
        request: TranscriptionRequest,
        data_uri: str,
        effective_prompt: str,
        asr_options: dict[str, Any],
    ) -> str:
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
            client = self._get_openai_client()
            logger.info("调用阿里云百炼兼容接口 %s (mode=%s)...", self.model, request.mode)
            completion = client.chat.completions.create(
                model=self.model,
                messages=messages,
                stream=False,
                extra_body={"asr_options": asr_options},
            )
        except Exception as exc:
            if "ASR_RESPONSE_HAVE_NO_WORDS" in str(exc) and getattr(exc, "status_code", 400) == 400:
                return ""
            raise provider_error("阿里云百炼", exc) from None

        choices = getattr(completion, "choices", None) or []
        if not choices:
            raise TranscriptionError("阿里云百炼返回结果为空（无 choices）")

        content = getattr(getattr(choices[0], "message", None), "content", None)
        text = _extract_message_text(content)
        if text is None:
            raise TranscriptionError("百炼响应中缺少转写文本")
        return clean_transcript_text(text)

    def _polish_text(self, client: OpenAI, raw_text: str, system_prompt: str) -> str:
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
        return raw_text
