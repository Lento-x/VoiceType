"""Offline provider contracts. All requests are captured before touching a socket."""
from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests

from config import ConfigManager
from provider_catalog import BASE_URLS, CatalogError, fetch_catalog, normalized_base
from transcriber import CompatibleTranscriber, TranscriptionError, TranscriptionRequest, create_transcriber


SECRET = "TEST_ACCESS_01"


def response(body, status=200):
    reply = requests.Response()
    reply.status_code = status
    reply.raw = BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode("utf-8"))
    return reply


class OfflineRequests(unittest.TestCase):
    def setUp(self):
        self.sent = self.enterContext(patch.object(requests.Session, "send"))

    def sent_request(self, index=0):
        call = self.sent.call_args_list[index]
        self.assertFalse(call.kwargs["allow_redirects"])
        self.assertTrue(all(timeout > 0 for timeout in call.kwargs["timeout"]))
        request = call.args[0]
        self.assertNotIn(SECRET, request.url)
        return request


class CatalogTest(OfflineRequests):
    def test_urls_normalize_full_paths_and_reject_unsafe_values(self):
        for key, value, result in (
            ("gemini", "https://api.test/v1beta/interactions/", "https://api.test"),
            ("deepseek", "https://api.test/v1/tools/asr", "https://api.test"),
            ("bailian", "https://api.test/api/v1/models", "https://api.test/compatible-mode/v1"),
            ("custom_x", "https://api.test", "https://api.test/v1"),
            ("custom_x", "https://api.test/", "https://api.test/"),
            ("custom_x", "https://api.test/chat/completions/", "https://api.test/"),
            ("custom_x", "https://api.test/audio/transcriptions", "https://api.test/"),
            ("custom_x", "https://api.test/team/v2/chat/completions", "https://api.test/team/v2"),
            ("custom_x", "http://[::1]:5010/v1/audio/transcriptions", "http://[::1]:5010/v1"),
        ):
            self.assertEqual(result, normalized_base(key, value))
            self.assertEqual(result, normalized_base(key, result))
        for key, default in BASE_URLS.items():
            self.assertEqual(default, normalized_base(key, ""))
        for bad in ("", "://", "http://server.test", "https://key@host", "https://host/#key",
                    "https://host/path?key=x", "https://example.com:70000", "https://bad host",
                    "https://host\\@bad", "https://host:\n", "https://host:bad", "file:///x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalized_base("custom_x", bad)
        self.sent.assert_not_called()

    def test_deepseek_and_malformed_rows(self):
        self.sent.return_value = response({"data": [
            {"id": "talk-two"}, {"id": "talk-two"}, {"id": None}, {"id": "two words"},
            {"id": "test-" + SECRET}, {"id": SECRET}, 14, None, {"id": "embedding-1"},
        ]})
        result = fetch_catalog("deepseek", "", SECRET)
        self.assertEqual(("embedding-1", "talk-two"), result.ids)
        self.assertEqual(("talk-two",), result.text)
        request = self.sent_request()
        self.assertEqual("GET", request.method)
        self.assertIsNone(request.body)
        self.assertEqual("https://api.deepseek.com/models", request.url)
        self.assertEqual("Bearer " + SECRET, request.headers["Authorization"])

    def test_bailian_native_pagination_and_capabilities(self):
        rows = [{"model": "opaque-b", "capabilities": ["ASR"]},
                {"model": "a-text", "capabilities": ["TG"]}]
        self.sent.side_effect = [
            response({"output": {"total": 4, "models": rows}}),
            response({"output": {"total": 4, "models": [
                {"model": "mic", "inference_metadata": {"request_modality": ["audio"], "response_modality": ["text"]}},
                {"model": "qwen-realtime-asr"},
            ]}}),
        ]
        result = fetch_catalog("bailian", "https://asia.example.test/compatible-mode/v1", SECRET)
        self.assertEqual(("mic", "opaque-b"), result.audio)
        self.assertEqual(("a-text",), result.text)
        self.assertEqual(("mic", "opaque-b", "a-text", "qwen-realtime-asr"), result.choices("audio"))
        for index in range(2):
            url = urlsplit(self.sent_request(index).url)
            self.assertEqual(("asia.example.test", "/api/v1/models"), (url.netloc, url.path))
            self.assertEqual([str(index + 1)], parse_qs(url.query)["page_no"])
            self.assertEqual(["ASR", "Multimodal-Omni", "TG"], parse_qs(url.query)["capabilities"])

    def test_bailian_fallback_respects_selected_host_and_prefix(self):
        self.sent.side_effect = [response({}, 404), response({"data": [{"id": "qwen-audio-asr"}]})]
        self.assertTrue(fetch_catalog("bailian", "https://asia.test/team/v1", SECRET).audio)
        self.assertEqual("/team/api/v1/models", urlsplit(self.sent_request(0).url).path)
        self.assertEqual("https://asia.test/team/v1/models", self.sent_request(1).url)

    def test_gemini_pagination_key_in_header_and_no_cross_origin_tokens(self):
        token = "https://other.test/?x=1&y=2"
        self.sent.side_effect = [
            response({"models": [{"name": "models/gemini-a", "supportedGenerationMethods": ["generateContent"]}],
                      "nextPageToken": token}),
            response({"models": [{"name": "models/gemini-embedding"}, {"name": "models/gemini-b"}],
                      "nextPageToken": token}),
        ]
        result = fetch_catalog("gemini", "", SECRET)
        self.assertEqual(("gemini-a", "gemini-b"), result.audio)
        self.assertTrue(result.partial)
        self.assertEqual(2, self.sent.call_count)
        request = self.sent_request(1)
        self.assertEqual(SECRET, request.headers["x-goog-api-key"])
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual("generativelanguage.googleapis.com", urlsplit(request.url).hostname)
        self.assertEqual([token], parse_qs(urlsplit(request.url).query)["pageToken"])

    def test_custom_pagination_retains_previous_results_on_error(self):
        self.sent.side_effect = [
            response({"data": [{"id": "audio-transcribe"}], "has_more": True}), response({}, 429),
        ]
        result = fetch_catalog("custom_new", "https://gateway.test", SECRET)
        self.assertTrue(result.partial)
        self.assertEqual(("audio-transcribe",), result.ids)
        self.assertEqual("https://gateway.test/v1/models?after=audio-transcribe", self.sent_request(1).url)

    def test_audio_candidates_match_route_without_hiding_other_models(self):
        self.sent.return_value = response({"data": [
            {"id": "whisper-1"}, {"id": "audio-preview"}, {"id": "demo-transcribe"}, {"id": "other"},
        ]})
        result = fetch_catalog("custom_new", "https://gateway.test/audio/transcriptions", SECRET)
        self.assertEqual("https://gateway.test/models", self.sent_request(0).url)
        self.assertEqual(("demo-transcribe", "whisper-1"), result.preferred("audio", "transcriptions"))
        self.assertEqual(("audio-preview",), result.preferred("audio", "chat"))
        self.assertEqual(set(result.ids), set(result.choices("audio", "chat")))

    def test_cancelled_and_invalid_credentials_do_not_send(self):
        for key in ("", "line\nbreak", "无效", SECRET):
            with self.assertRaises(CatalogError):
                fetch_catalog("deepseek", "", key, lambda: key == SECRET)
        self.sent.assert_not_called()

    def test_safe_errors_and_no_unexpected_redirects(self):
        for item in [response({"error": SECRET}, 401), response({}, 307), response({}, 500),
                     response(b"not-json"), response([]), response({"data": []}),
                     response(b"x" * (4 * 1024 * 1024 + 1)), requests.Timeout(SECRET)]:
            self.sent.side_effect = [item]
            with self.assertRaises(CatalogError) as ctx:
                fetch_catalog("bailian", "", SECRET)
            self.assertNotIn(SECRET, str(ctx.exception))
            self.assertEqual(1, self.sent.call_count)
            self.sent_request()
            self.sent.reset_mock()

    def test_large_directories_are_bounded_and_marked_as_partial(self):
        self.sent.return_value = response({"data": [{"id": str(i)} for i in range(3200)]})
        result = fetch_catalog("deepseek", "", SECRET)
        self.assertTrue(result.partial)
        self.assertEqual(3000, len(result.ids))


class CompatibleTest(OfflineRequests):
    def setUp(self):
        super().setUp()
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.audio = base / "sample.wav"
        self.audio.write_bytes(b"RIFFaudio-fixture")
        self.req = TranscriptionRequest(self.audio, mode="smart", system_prompt="smart prompt",
                                        custom_vocabulary=["Timaeus"], context_text="example context")
        (base / ".env").write_text("VT_DEMO=" + SECRET, encoding="utf-8")
        self.cm = ConfigManager(base / "config.yaml", base / ".env")
        self.cm.data["provider"] = "custom_example"
        self.cm.data["providers"]["custom_example"] = {
            "type": "openai", "name": "离线测试", "base_url": "https://transcribe.test",
            "api_key": "${VT_DEMO}", "model": "stt-one", "polish_model": "text-two",
        }
        self.cm.save()
        self.cm.load()
        self.assertEqual("离线测试", self.cm.provider_labels()[self.cm.provider])
        self.transcriber = create_transcriber(self.cm)
        self.assertIsInstance(self.transcriber, CompatibleTranscriber)

    def test_file_then_polish_with_context(self):
        self.sent.side_effect = [
            response({"text": "转写原文"}),
            response({"choices": [{"message": {"content": [{"text": "润色"}, {"text": "结果。"}]}}]}),
        ]
        self.assertEqual("润色结果。", self.transcriber.transcribe(self.req))
        speech = self.sent_request()
        self.assertEqual("https://transcribe.test/v1/audio/transcriptions", speech.url)
        self.assertIn(b'name="file"; filename="recording.wav"', speech.body)
        self.assertIn(self.audio.read_bytes(), speech.body)
        self.assertIn(b"stt-one", speech.body)
        self.assertNotIn(b"example context", speech.body)
        self.assertEqual("Bearer " + SECRET, speech.headers["Authorization"])
        polish = self.sent_request(1)
        self.assertEqual("https://transcribe.test/v1/chat/completions", polish.url)
        payload = json.loads(polish.body)
        self.assertEqual("text-two", payload["model"])
        self.assertIn("Timaeus", payload["messages"][0]["content"])
        self.assertIn("example context", payload["messages"][0]["content"])
        self.assertEqual("转写原文", payload["messages"][1]["content"])

    def test_multimodal_sends_correct_wav_and_no_polish_in_verbatim_mode(self):
        self.req.mode = "verbatim"
        self.transcriber.audio_mode = "chat"
        self.sent.return_value = response({"choices": [{"message": {"content": "逐字稿"}}]})
        self.assertEqual("逐字稿", self.transcriber.transcribe(self.req))
        self.assertEqual(1, self.sent.call_count)
        payload = json.loads(self.sent_request().body)
        self.assertEqual("stt-one", payload["model"])
        audio = payload["messages"][1]["content"][1]["input_audio"]
        self.assertEqual("wav", audio["format"])
        self.assertEqual(self.audio.read_bytes(), base64.b64decode(audio["data"]))

    def test_keep_transcript_when_polish_fails(self):
        self.sent.side_effect = [response({"text": "原文"}), response({"error": SECRET}, 503)]
        self.assertEqual("原文", self.transcriber.transcribe(self.req))

    def test_reject_errors_malformed_success_and_orphan_provider(self):
        for item in (response({"text": [SECRET]}), response({"error": SECRET}, 401), response({}, 307)):
            self.sent.side_effect = [item]
            with self.assertRaises(TranscriptionError) as ctx:
                self.transcriber.transcribe(self.req)
            self.assertNotIn(SECRET, str(ctx.exception))
            self.sent_request()
            self.sent.reset_mock()
        self.cm.data["provider"] = "custom_missing"
        self.cm.save()
        self.cm.load()
        with self.assertRaises(TranscriptionError):
            create_transcriber(self.cm)
        self.sent.assert_not_called()
