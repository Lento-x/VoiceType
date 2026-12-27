"""Loopback-only wire tests with real installed HTTP clients and synthetic WAV data."""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit
import wave

from provider_catalog import fetch_catalog
from transcriber import (BailianTranscriber, CompatibleTranscriber, DeepSeekTranscriber, GeminiTranscriber,
                         TranscriptionRequest, TranscriptionError)


TOKEN = "fixture-api-key"


class LocalService(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _return(self, obj, status=200):
        content = json.dumps(obj).encode()
        self.send_response(status)
        if status == 307:
            self.send_header("Location", "/unintended")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        self.server.received.append(("GET", self.path, self.headers, b""))
        path = urlsplit(self.path).path
        if path == "/api/v1/models":
            self._return({"output": {"total": 1, "models": [{"model": "qwen3-asr-flash", "capabilities": ["ASR"]}]}})
        elif path == "/v1beta/models":
            self._return({"models": [{"name": "models/gemini-test"}]})
        else:
            self._return({"data": [{"id": "whisper-1" if path.startswith("/v1/") else "deepseek-chat"}]})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.received.append(("POST", self.path, self.headers, body))
        path = urlsplit(self.path).path
        if self.server.redirect:
            self._return({"text": "unexpected"}, 307)
        elif path.endswith("/tools/asr") or path.endswith("/audio/transcriptions"):
            self._return({"text": "听写。"})
        elif path.endswith("/chat/completions"):
            self._return({"id": "local", "object": "chat.completion", "created": 0, "model": "local",
                          "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "成稿。"}}]})
        elif path.endswith("/multimodal-generation/generation"):
            self._return({"output": {"text": "听写。"}})
        elif path.endswith("/interactions"):
            self._return({"id": "local", "object": "interaction", "status": "completed", "model": "gemini-test",
                          "steps": [{"type": "model_output", "content": [{"type": "text", "text": "成稿。"}]}]})
        else:
            self._return({}, 404)


class LocalServiceTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, NO_PROXY="*", no_proxy="*", GOOGLE_GENAI_USE_VERTEXAI="false",
                                     GOOGLE_API_KEY="", GEMINI_API_KEY="", GOOGLE_GEMINI_BASE_URL=""))
        # Refuse off-machine connections even if an SDK tries to ignore our configured root.
        resolve = socket.getaddrinfo
        def only_loopback(host, *args, **kwargs):
            if host not in ("127.0.0.1", b"127.0.0.1", "localhost", "::1"):
                raise OSError("external service blocked in unit test")
            return resolve(host, *args, **kwargs)
        self.enterContext(patch("socket.getaddrinfo", only_loopback))
        server = self.server = ThreadingHTTPServer(("127.0.0.1", 0), LocalService)
        server.received, server.redirect = [], False
        thread = threading.Thread(target=server.serve_forever, args=(.03,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        self.root = f"http://127.0.0.1:{server.server_port}"
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = base / "silence.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\0" * 3200)
        self.request = TranscriptionRequest(path, system_prompt="只输出文字")

    def test_all_directories_respect_endpoint_headers_and_no_audio(self):
        for provider, expected in (("bailian", "qwen3-asr-flash"), ("gemini", "gemini-test"),
                                   ("deepseek", "deepseek-chat"), ("custom_local", "whisper-1")):
            self.assertEqual((expected,), fetch_catalog(provider, self.root, TOKEN).ids)
            verb, url, headers, data = self.server.received[-1]
            self.assertEqual("GET", verb)
            self.assertEqual(b"", data)
            self.assertNotIn(TOKEN, url)
            if provider == "gemini":
                self.assertEqual(TOKEN, headers["x-goog-api-key"])
            else:
                self.assertEqual("Bearer " + TOKEN, headers["Authorization"])

    def test_long_audio_posts_in_order_and_polishes_merged_text_once(self):
        pcm = bytes(4_122_240)
        with wave.open(str(self.request.audio_path), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes(pcm)
        deep = DeepSeekTranscriber(TOKEN, self.root, polish_min_chars=0)
        self.assertEqual("成稿。", deep.transcribe(self.request))
        posts = self.server.received
        self.assertEqual([item[1] for item in posts], ["/v1/tools/asr", "/v1/tools/asr", "/v1/chat/completions"])
        restored = bytearray()
        for _, _, _, payload in posts[:2]:
            start = payload.index(b"RIFF")
            size = int.from_bytes(payload[start+40:start+44], "little")
            self.assertTrue(0 < size <= 110*32000)
            restored.extend(payload[start+44:start+44+size])
        self.assertEqual(restored, pcm)
        self.assertIn("听写。听写。", json.loads(posts[-1][3])["messages"][-1]["content"])

    def test_audio_posts_and_actual_sdk_calls(self):
        deep = DeepSeekTranscriber(TOKEN, self.root, polish_min_chars=0)
        self.assertEqual("成稿。", deep.transcribe(self.request))
        self.assertEqual(["/v1/tools/asr", "/v1/chat/completions"], [r[1] for r in self.server.received])
        self.assertIn(b"RIFF", self.server.received[0][3])
        native = BailianTranscriber(TOKEN, self.root, model="qwen-audio-3.1-asr-flash")
        self.assertEqual("听写。", native.transcribe(self.request))
        transcriber = BailianTranscriber(TOKEN, self.root, model="qwen3-asr-flash")
        self.assertEqual("成稿。", transcriber.transcribe(self.request))
        self.assertEqual("/compatible-mode/v1/chat/completions", self.server.received[-1][1])
        self.assertEqual("qwen3-asr-flash", json.loads(self.server.received[-1][3])["model"])
        compatible = CompatibleTranscriber(TOKEN, self.root, "whisper-1", "text")
        self.assertEqual("成稿。", compatible.transcribe(self.request))
        self.assertIn(b"whisper-1", self.server.received[-2][3])
        self.assertEqual("text", json.loads(self.server.received[-1][3])["model"])

    def test_bailian_gateway_prefix_shared_by_catalog_audio_and_polishing(self):
        base = self.root + "/team/compatible-mode/v1"
        fetch_catalog("bailian", base, TOKEN)
        target = BailianTranscriber(TOKEN, base, model="qwen-audio-3.1-asr-flash", polish_model="text")
        self.assertEqual("成稿。", target.transcribe(self.request))
        self.assertEqual(["/team/api/v1/models", "/team/api/v1/services/aigc/multimodal-generation/generation",
                          "/team/compatible-mode/v1/chat/completions"],
                         [urlsplit(r[1]).path for r in self.server.received])

    def test_unversioned_full_endpoint_stays_at_root(self):
        endpoint = self.root + "/audio/transcriptions"
        fetch_catalog("custom_local", endpoint, TOKEN)
        client = CompatibleTranscriber(TOKEN, endpoint, "whisper-1", "text")
        self.assertEqual("成稿。", client.transcribe(self.request))
        self.assertEqual(["/models", "/audio/transcriptions", "/chat/completions"],
                         [r[1] for r in self.server.received])

    def test_gemini_sdk_uses_configured_host_and_interaction_response(self):
        gemini = GeminiTranscriber(TOKEN, "gemini-test", timeout=3, base_url=self.root)
        self.assertEqual("成稿。", gemini.transcribe(self.request))
        method, url, headers, body = self.server.received[-1]
        self.assertEqual("POST", method)
        self.assertTrue(url.endswith("/interactions"), url)
        self.assertEqual(TOKEN, headers["x-goog-api-key"])
        self.assertEqual("gemini-test", json.loads(body)["model"])
        self.assertFalse(json.loads(body)["store"])

    def test_redirects_cannot_forward_voice_or_key(self):
        self.server.redirect = True
        for target in (DeepSeekTranscriber(TOKEN, self.root),
                       BailianTranscriber(TOKEN, self.root, model="qwen-audio-3.1-asr-flash"),
                       BailianTranscriber(TOKEN, self.root, model="qwen3-asr-flash"),
                       CompatibleTranscriber(TOKEN, self.root, "speech")):
            with self.subTest(service=target.provider_name):
                self.server.received.clear()
                with self.assertRaises(TranscriptionError):
                    target.transcribe(self.request)
                self.assertEqual(1, len(self.server.received))
                self.assertNotIn("/unintended", self.server.received[0][1])
