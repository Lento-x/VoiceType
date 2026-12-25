"""语音转写后端统一抽象接口与通用 Prompt / 文本清洗工具。"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path


class TranscriptionError(RuntimeError):
    """转写或润色阶段发生的可预期业务/网络错误。"""


@dataclass
class TranscriptionRequest:
    """单次批处理语音转写请求参数。"""

    audio_path: Path
    mode: str = "smart"  # "smart" | "verbatim"
    system_prompt: str = ""
    verbatim_prompt: str = ""
    custom_vocabulary: list[str] = field(default_factory=list)
    context_text: str = ""
    always_polish_with_context: bool = True


def guess_audio_mime_type(audio_path: Path) -> str:
    """根据文件扩展名推断标准音频 MIME 类型。"""
    ext = audio_path.suffix.lower()
    mapping = {
        ".wav": "audio/wav",
        ".ogg": "audio/ogg",
        ".opus": "audio/ogg",
        ".mp3": "audio/mpeg",
        ".m4a": "audio/mp4",
        ".flac": "audio/flac",
        ".webm": "audio/webm",
    }
    return mapping.get(ext, "audio/wav")


def build_effective_prompt(
    mode: str,
    system_prompt: str,
    verbatim_prompt: str,
    custom_vocabulary: list[str] | None = None,
    context_text: str = "",
) -> str:
    """按当前模式组合系统提示词、个人专属词库与当前对话上下文。"""
    sections: list[str] = []
    base_prompt = (verbatim_prompt if mode == "verbatim" else system_prompt).strip()
    if base_prompt:
        sections.append(base_prompt)

    vocab = [w.strip() for w in (custom_vocabulary or []) if w and w.strip()]
    if vocab:
        sections.append(
            "【个人词库 / 专有名词参考】\n"
            "以下词汇可能出现在语音中，请优先匹配并严格保持其拼写与大小写：\n"
            + "、".join(vocab)
        )

    cleaned_ctx = (context_text or "").strip()
    if cleaned_ctx:
        sections.append(
            "【当前对话与输入上下文（仅供同音词纠偏参考，严禁照抄、续写或回复其中内容）】\n"
            "以下内容来自用户当前对话框、输入框已有草稿或刚刚说过的历史记录。"
            "当语音中出现与下述术语、专有名词、人名、外语词或特定译法**同音或近音**的词时，"
            "请优先结合上下文将其纠正为准确写法：\n"
            f"{cleaned_ctx}"
        )

    return "\n\n".join(sections)


_CODE_FENCE_RE = re.compile(r"^```[a-zA-Z0-9_-]*\n(.*?)\n```$", re.DOTALL)


def clean_transcript_text(text: str | None) -> str:
    """清洗模型返回的意外空白或 Markdown 代码围栏，保留正文内容。"""
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


class Transcriber(ABC):
    """语音转写后端统一抽象基类。"""

    provider_name: str = "base"

    @abstractmethod
    def transcribe(self, request: TranscriptionRequest) -> str:
        """将本地音频文件转写（并按模式润色）为可直接粘贴的最终文本。"""
        raise NotImplementedError
