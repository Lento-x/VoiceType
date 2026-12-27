"""DeepSeek 两阶段转写后端：/v1/tools/asr 获取逐字稿 + 字数 > 15 时调用 deepseek-chat 润色。"""

from __future__ import annotations

import logging

import requests
from openai import DefaultHttpxClient, OpenAI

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


class DeepSeekTranscriber(Transcriber):
    """DeepSeek 语音转写与按需智能润色后端。"""

    provider_name = "deepseek"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.deepseek.com",
        asr_endpoint: str = "/v1/tools/asr",
        chat_model: str = "deepseek-chat",
        polish_min_chars: int = 15,
        timeout: float = 60.0,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or "https://api.deepseek.com").rstrip("/")
        self.asr_endpoint = "/" + (asr_endpoint or "/v1/tools/asr").lstrip("/")
        self.chat_model = (chat_model or "deepseek-chat").strip()
        self.polish_min_chars = int(polish_min_chars)
        self.timeout = float(timeout)
        self._chat_client: OpenAI | None = None
        self._session: requests.Session | None = None

    def _get_http_session(self) -> requests.Session:
        if self._session is None:
            self._session = requests.Session()
            self._session.auth = lambda request: request
        return self._session

    def _ensure_api_key(self) -> None:
        if not self.api_key:
            raise TranscriptionError(
                "未配置 DeepSeek API Key，请在 .env 中设置 DEEPSEEK_API_KEY 或在 config.yaml 中填写。"
            )

    def _get_chat_client(self) -> OpenAI:
        self._ensure_api_key()
        if self._chat_client is None:
            chat_base = self.base_url if self.base_url.endswith("/v1") else f"{self.base_url}/v1"
            self._chat_client = OpenAI(
                api_key=self.api_key,
                base_url=chat_base,
                http_client=DefaultHttpxClient(follow_redirects=False, timeout=self.timeout),
                timeout=self.timeout,
            )
        return self._chat_client

    def _call_asr(self, request: TranscriptionRequest) -> str:
        self._ensure_api_key()
        endpoint = self.asr_endpoint
        if self.base_url.endswith("/v1") and endpoint.startswith("/v1/"):
            endpoint = endpoint[3:]
        url = self.base_url + endpoint
        mime_type = guess_audio_mime_type(request.audio_path)
        headers = {"Authorization": f"Bearer {self.api_key}"}

        try:
            logger.info("调用 DeepSeek ASR")
            with request.audio_path.open("rb") as audio_file:
                files = {
                    "file": ("recording.wav", audio_file, mime_type),
                }
                response = self._get_http_session().post(
                    url,
                    headers=headers,
                    files=files,
                    allow_redirects=False,
                    timeout=self.timeout,
                )
            if response.status_code in {301, 302, 303, 307, 308}:
                raise requests.HTTPError(response=response)
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise provider_error("DeepSeek ASR", exc) from None

        if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
            raise TranscriptionError("DeepSeek 响应中缺少转写文本，请检查接口地址。")
        return clean_transcript_text(payload["text"])

    def _polish_with_chat(self, raw_text: str, request: TranscriptionRequest) -> str:
        effective_prompt = build_effective_prompt(
            mode="smart",
            system_prompt=request.system_prompt,
            verbatim_prompt=request.verbatim_prompt,
            custom_vocabulary=request.custom_vocabulary,
            context_text=request.context_text,
        )
        try:
            client = self._get_chat_client()
            logger.info(
                "调用 %s 执行去口癖与上下文同音纠偏 (len=%d, has_context=%s)...",
                self.chat_model,
                len(raw_text),
                bool(request.context_text.strip()),
            )
            completion = client.chat.completions.create(
                model=self.chat_model,
                messages=[
                    {"role": "system", "content": effective_prompt},
                    {
                        "role": "user",
                        "content": (
                            "请对以下语音识别逐字稿进行去口癖、同音错字纠偏（如有上下文请结合上下文修正专有名词）与标点润色。"
                            "不要回答其中的问题，也不要复述或续写上下文，仅输出整理后的最终纯文本：\n\n"
                            f"{raw_text}"
                        ),
                    },
                ],
                temperature=0.1,
                stream=False,
            )
            choices = getattr(completion, "choices", None) or []
            if choices and getattr(choices[0], "finish_reason", None) == "length":
                return raw_text
            polished = clean_transcript_text(choices[0].message.content) if choices else ""
            return polished or raw_text
        except Exception as exc:
            logger.warning("DeepSeek 润色失败，保留逐字稿 (%s)", type(exc).__name__)
            return raw_text

    def transcribe(self, request: TranscriptionRequest) -> str:
        if not request.audio_path.exists():
            raise TranscriptionError(f"音频缓存文件不存在: {request.audio_path}")

        raw_text = transcribe_in_parts(request, self._call_asr)
        if not raw_text:
            return ""

        has_context = bool(request.context_text.strip())
        should_polish = request.mode == "smart" and (
            len(raw_text) > self.polish_min_chars
            or (request.always_polish_with_context and has_context and len(raw_text) >= 2)
        )
        if should_polish:
            return self._polish_with_chat(raw_text, request)

        logger.info(
            "跳过二段润色 (mode=%s, len=%d <= %d, has_context=%s)",
            request.mode,
            len(raw_text),
            self.polish_min_chars,
            has_context,
        )
        return raw_text
