"""Provider addresses and model discovery. No audio, prompts or persistent cache."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import time
from typing import Callable
from urllib.parse import urlsplit

import requests


BASE_URLS = {
    "deepseek": "https://api.deepseek.com",
    "bailian": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "gemini": "https://generativelanguage.googleapis.com",
}
BUILTINS = {"deepseek": "DeepSeek", "bailian": "阿里云百炼", "gemini": "Google Gemini"}
AUDIO_MODES = {"transcriptions": "语音转写  ·  /audio/transcriptions", "chat": "多模态  ·  /chat/completions"}
_MAX_BYTES = 4 * 1024 * 1024
_MAX_PAGES = 30


def is_custom(key) -> bool:
    return isinstance(key, str) and bool(re.fullmatch(r"custom_[a-z0-9_-]{1,64}", key))


def custom_profiles(providers: dict) -> dict[str, dict]:
    return {k: v for k, v in providers.items() if is_custom(k) and isinstance(v, dict)
            and v.get("type") == "openai"}


def bailian_routes(address: str) -> tuple[str, str]:
    """Preserve a tenant or reverse-proxy prefix on both DashScope API families."""
    url = urlsplit(address.strip() or BASE_URLS["bailian"])
    if url.scheme not in ("http", "https") or not url.hostname:
        raise ValueError("请检查百炼的接口地址")
    origin = f"{url.scheme}://{url.netloc}"
    path = url.path.rstrip("/").removesuffix("/services/aigc/multimodal-generation/generation")
    path = path.removesuffix("/chat/completions").removesuffix("/models")
    if not path or path.endswith("/api/v1"):
        prefix = path.removesuffix("/api/v1")
        path = prefix + "/compatible-mode/v1"
    elif "/compatible-mode/" in path:
        prefix = path.rsplit("/compatible-mode/", 1)[0]
    else:
        prefix = path.removesuffix("/v1")
    return origin + prefix + "/api/v1", origin + path


def normalized_base(provider: str, address: str) -> str:
    """Accept a base or common full endpoint. Never follow a host supplied in a response."""
    raw = address.strip() or BASE_URLS.get(provider, "")
    base = raw.rstrip("/")
    error = "请填写可信的 HTTPS 接口地址，不要带账号、密钥、查询参数或片段。"
    try:
        url = urlsplit(base)
        valid = (url.hostname and url.port != 0 and url.username is None and not url.netloc.endswith(":") and
                 not any(ch.isspace() or ord(ch) < 32 or ch in "\\?#" for ch in base))
    except ValueError:
        raise ValueError(error) from None
    if not valid or not (url.scheme == "https" or
                         (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1"))):
        raise ValueError(error)
    origin = f"{url.scheme}://{url.netloc}"
    suffixes = {
        "gemini": ("/v1beta/interactions", "/v1beta/models", "/v1beta", "/v1/interactions", "/v1/models", "/v1"),
        "deepseek": ("/v1/tools/asr", "/chat/completions", "/models"),
        "bailian": ("/chat/completions", "/models"),
    }.get(provider, ("/audio/transcriptions", "/chat/completions", "/models"))
    path = url.path.rstrip("/")
    for suffix in suffixes:
        if path.endswith(suffix):
            path = path[:-len(suffix)].rstrip("/")
            break
    if provider == "bailian" and path in ("", "/api/v1"):
        path = "/compatible-mode/v1"
    if provider not in BASE_URLS and not path:
        # Bare host = default version. An explicit root or a full unversioned
        # endpoint must survive saving, reopening and re-normalizing.
        path = "/" if url.path or raw.endswith("/") else "/v1"
    return origin + path


class CatalogError(Exception):
    """Contains a safe, actionable message only."""
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def _status_error(status: int) -> CatalogError:
    label = {
        400: "请检查接口版本", 401: "请检查密钥", 403: "请检查密钥和空间权限",
        404: "请检查接口地址，或手动填写模型", 405: "该地址未提供模型列表",
        429: "请求频繁，请稍后刷新",
    }.get(status, "请稍后重试或手动填写")
    return CatalogError(f"无法获取模型（HTTP {status}），{label}", status)


@dataclass(frozen=True)
class Catalog:
    ids: tuple[str, ...]
    audio: tuple[str, ...]
    text: tuple[str, ...]
    partial: bool = False

    def preferred(self, role: str, mode: str = "") -> tuple[str, ...]:
        if role != "audio":
            return self.text
        if mode == "transcriptions":
            return tuple(m for m in self.audio if _speech_name(m.lower()) or
                         not any(word in m.lower() for word in ("audio", "omni")))
        if mode == "chat":
            return tuple(m for m in self.audio if not _speech_name(m.lower()))
        return self.audio

    def choices(self, role: str, mode: str = "") -> tuple[str, ...]:
        selected = self.preferred(role, mode)
        # Some gateways publish only opaque IDs. Keep the other names selectable.
        return tuple(dict.fromkeys((*selected, *self.ids)))


def _strings(value) -> set[str]:
    return {s.lower() for s in value if isinstance(s, str)} if isinstance(value, list) else set()


def _speech_name(name: str) -> bool:
    return any(s in name for s in ("-asr", "asr-", "whisper", "transcri", "speech-to-text"))


def _roles(provider: str, model: str, item: dict) -> tuple[bool, bool]:
    name = model.lower()
    caps = _strings(item.get("capabilities"))
    methods = _strings(item.get("supportedGenerationMethods"))
    info = item.get("inference_metadata") or item.get("model_info") or {}
    info = info if isinstance(info, dict) else {}
    inputs = _strings(item.get("input_modalities")) | _strings(info.get("request_modality"))
    outputs = _strings(item.get("output_modalities")) | _strings(info.get("response_modality"))
    special = any(s in name for s in ("embed", "rerank", "realtime", "-tts", "whisper-live",
                                      "image-gen", "text-to-speech", "moderation", "video-gen", "filetrans",
                                      "native-audio", "audio-live", "live-", "diarize"))
    if special or (outputs and "text" not in outputs):
        return False, False
    speech = _speech_name(name)
    if provider == "gemini":
        supported = not methods or bool(methods & {"generatecontent", "generateinteraction", "createinteraction"})
        return ("transcribe" in name or name.startswith("gemini-") and supported and
                not any(t in name for t in ("-image", "robotics", "computer-use", "deep-research"))), False
    audio = (speech or "audio" in inputs or bool(caps & {"asr", "multimodal-omni"})
             or "audio" in name or "omni" in name)
    text = (not speech and (not inputs or "text" in inputs)
            and (not caps or "tg" in caps or "reasoning" in caps)
            and not any(s in name for s in ("dall-e", "image", "veo-", "sora-")))
    return audio, text


def _json_page(session, url, headers, params, deadline, cancelled) -> dict:
    timeout = max(.5, min(8, deadline-time.monotonic()))
    try:
        with session.get(url, headers=headers, params=params, timeout=(min(4, timeout), timeout),
                         stream=True, allow_redirects=False) as resp:
            if not 200 <= resp.status_code < 300:
                raise _status_error(resp.status_code)
            raw = bytearray()
            for chunk in resp.iter_content(chunk_size=16384):
                if cancelled():
                    raise CatalogError("已取消获取模型")
                if time.monotonic() >= deadline:
                    raise CatalogError("获取模型超时，请重试或手动填写。")
                raw.extend(chunk)
                if len(raw) > _MAX_BYTES:
                    raise CatalogError("模型列表过大，请检查接口地址。")
            value = json.loads(raw)
    except CatalogError:
        raise
    except requests.Timeout:
        raise CatalogError("获取模型超时，请重试或手动填写。") from None
    except (ValueError, RecursionError):
        raise CatalogError("模型列表格式不正确，请检查接口地址。") from None
    except Exception:
        raise CatalogError("无法连接模型服务，请检查网络和接口地址。") from None
    if not isinstance(value, dict):
        raise CatalogError("未收到可识别的模型列表。")
    return value


def fetch_catalog(provider: str, address: str, key: str, cancelled: Callable[[], bool] = lambda: False) -> Catalog:
    """Fetch the selected profile, with bounded pagination and same-host fallback."""
    if not key.strip() or not re.fullmatch(r"[\x21-\x7e]+", key.strip()):
        raise CatalogError("请检查 API 密钥。")
    key = key.strip()
    try:
        base = normalized_base(provider, address).rstrip("/")
    except ValueError as exc:
        raise CatalogError(str(exc)) from None
    auth = {"x-goog-api-key": key} if provider == "gemini" else {"Authorization": "Bearer " + key}
    headers = {"Accept": "application/json", **auth}
    native = provider == "bailian"
    if native:
        native_base, base = bailian_routes(base)
        endpoint = native_base + "/models"
    else:
        endpoint = base + ("/v1beta/models" if provider == "gemini" else "/models")
    all_ids: dict[str, tuple[bool, bool]] = {}
    visited = set()
    token, count, page, partial = "", 0, 1, False
    deadline = time.monotonic() + 24
    with requests.Session() as session:
        # A session may be configured to use system proxy settings. Do not use .netrc
        # credentials as a replacement for explicit per-provider API keys.
        session.auth = lambda request: request
        while True:
            if cancelled():
                raise CatalogError("已取消获取模型")
            if page > _MAX_PAGES or len(all_ids) >= 3000 or time.monotonic() >= deadline:
                partial = True
                break
            params = []
            if provider == "gemini":
                params = [("pageSize", 500)]
                if token:
                    params.append(("pageToken", token))
            elif native:
                params = [("page_no", page), ("page_size", 50), ("language", "zh-CN")]
                params += [("capabilities", value) for value in ("ASR", "Multimodal-Omni", "TG")]
            elif token:
                params = [("after", token)]
            try:
                doc = _json_page(session, endpoint, headers, params, deadline, cancelled)
            except CatalogError as exc:
                if native and page == 1 and exc.status in (400, 404, 405, 501):
                    native = False
                    endpoint = base + "/models"
                    continue
                if not all_ids:
                    raise
                partial = True
                break

            output = doc.get("output") if native else None
            rows = (output.get("models") if isinstance(output, dict)
                    else doc.get("models") if provider == "gemini" else doc.get("data"))
            if not isinstance(rows, list):
                if all_ids:
                    partial = True
                    break
                raise CatalogError("未找到模型列表，可手动填写或检查接口。")
            before = len(all_ids)
            last_id = ""
            for raw in rows:
                item = {"id": raw} if isinstance(raw, str) else raw
                if not isinstance(item, dict):
                    continue
                name = item.get("id") or item.get("model") or item.get("name")
                if not isinstance(name, str):
                    continue
                name = name.strip()
                if provider == "gemini":
                    name = name.removeprefix("models/")
                if (not name or len(name) > 200 or any(c.isspace() or not c.isprintable() for c in name)
                        or name == key or (len(key) >= 8 and key in name)):
                    continue
                last_id = name
                if name not in all_ids:
                    if len(all_ids) == 3000:
                        partial = True
                        break
                    all_ids[name] = _roles(provider, name, item)
            count += len(rows)
            if partial:
                break
            if provider == "gemini":
                token = doc.get("nextPageToken")
                if not token:
                    break
            elif isinstance(output, dict):
                try:
                    if count >= int(output.get("total", count)):
                        break
                except (TypeError, ValueError, OverflowError):
                    partial = True
                    break
                token = str(page)
            elif doc.get("has_more") is True:
                token = doc.get("last_id") or last_id
            else:
                break
            if (not isinstance(token, str) or not token or len(token) > 4096 or token in visited
                    or len(all_ids) == before):
                partial = True
                break
            visited.add(token)
            page += 1

    if not all_ids:
        raise CatalogError("没有返回可选模型，可以手动填写。")
    ids = tuple(sorted(all_ids, key=str.casefold))
    return Catalog(ids, tuple(i for i in ids if all_ids[i][0]), tuple(i for i in ids if all_ids[i][1]), partial)
