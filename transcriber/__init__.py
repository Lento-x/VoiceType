"""语音转写后端包：提供统一接口与工厂方法，按配置一键切换后端。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from provider_catalog import is_custom

from .bailian import BailianTranscriber
from .base import (
    Transcriber,
    TranscriptionError,
    TranscriptionRequest,
    build_effective_prompt,
    clean_transcript_text,
    guess_audio_mime_type,
)
from .deepseek import DeepSeekTranscriber
from .compatible import CompatibleTranscriber
from .gemini import GeminiTranscriber

if TYPE_CHECKING:
    from config import ConfigManager

__all__ = [
    "Transcriber",
    "TranscriptionError",
    "TranscriptionRequest",
    "BailianTranscriber",
    "GeminiTranscriber",
    "DeepSeekTranscriber",
    "CompatibleTranscriber",
    "build_effective_prompt",
    "clean_transcript_text",
    "guess_audio_mime_type",
    "create_transcriber",
]


def create_transcriber(
    config_manager: "ConfigManager",
    provider_name: str | None = None,
) -> Transcriber:
    """根据当前配置构造对应的 Transcriber 实例。"""
    name = (provider_name or config_manager.provider).strip().lower()
    cfg = config_manager.get_provider_config(name)
    api_key = config_manager.get_api_key(name)

    if name == "bailian":
        return BailianTranscriber(
            api_key=api_key,
            base_url=str(cfg.get("base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1")),
            model=str(cfg.get("model", "qwen-audio-3.1-asr-flash")),
            language=str(cfg.get("language", "")),
            enable_itn=bool(cfg.get("enable_itn", True)),
            polish_model=str(cfg.get("polish_model", "")),
            timeout=float(cfg.get("timeout", 60)),
        )

    if name == "gemini":
        return GeminiTranscriber(
            api_key=api_key,
            base_url=str(cfg.get("base_url", "")),
            model=str(cfg.get("model", "gemini-helium")),
            timeout=float(cfg.get("timeout", 60)),
        )

    if name == "deepseek":
        return DeepSeekTranscriber(
            api_key=api_key,
            base_url=str(cfg.get("base_url", "https://api.deepseek.com")),
            asr_endpoint=str(cfg.get("asr_endpoint", "/v1/tools/asr")),
            chat_model=str(cfg.get("chat_model", "deepseek-chat")),
            polish_min_chars=int(cfg.get("polish_min_chars", 15)),
            timeout=float(cfg.get("timeout", 60)),
        )

    if is_custom(name) and cfg.get("type") == "openai":
        return CompatibleTranscriber(
            api_key=api_key, base_url=cfg.get("base_url", ""), model=cfg.get("model", ""),
            polish_model=cfg.get("polish_model", ""), audio_mode=cfg.get("audio_mode", "transcriptions"),
        )
    raise TranscriptionError("找不到该供应商，请在设置中重新选择。")
