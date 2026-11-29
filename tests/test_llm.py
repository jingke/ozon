import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import OpenAI

from pipeline import llm


MODEL = "gpt-6.2-astra"


def completed(text, model=MODEL):
    return {
        "type": "response.completed", "sequence_number": 4,
        "response": {
            "id": "resp_test", "model": model, "object": "response", "created_at": 1,
            "status": "completed", "tools": [], "tool_choice": "auto", "parallel_tool_calls": False,
            "output": [{"id": "msg_test", "type": "message", "role": "assistant", "status": "completed",
                        "content": [{"type": "output_text", "annotations": [], "text": text}]}],
        },
    }


class AstraClientTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1",
                                                   "REASONING_API_KEY": "reasoning-test",
                                                   "REASONING_BASE_URL": "https://www.nervgate.com/v1",
                                                   "IMAGE_API_KEY": "image-test"}, clear=True))
        self.requests = []
        self.events = [completed("Готово")]

        def send(request):
            self.requests.append(request)
            body = "".join("data: " + json.dumps(event) + "\n\n" for event in self.events)
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=(body + "data: [DONE]\n\n").encode())

        def client(**kwargs):
            return OpenAI(http_client=httpx.Client(transport=httpx.MockTransport(send)), **kwargs)
        self.enterContext(patch("pipeline.llm.OpenAI", side_effect=client))

    def test_text_uses_exact_model_and_streams_responses_on_configured_gateway(self):
        self.assertEqual(llm.chat("Проверить перевод", system="Audit", max_tokens=321), "Готово")
        self.assertEqual(len(self.requests), 1)
        req = self.requests[0]
        self.assertEqual(str(req.url), "https://www.nervgate.com/v1/responses")
        self.assertEqual(req.headers["Authorization"], "Bearer reasoning-test")
        data = json.loads(req.content)
        self.assertEqual((data["model"], data["stream"], data["max_output_tokens"]), (MODEL, True, 321))
        self.assertEqual(data["instructions"], "Audit")
        self.assertEqual(data["input"], [{"role": "user", "content": [{"type": "input_text", "text": "Проверить перевод"}]}])
        self.assertNotIn("temperature", data)

    def test_local_and_remote_photos_keep_their_order_and_contents(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"REASONING_BASE_URL": "https://gateway.example/v1",
                                                                           "REASONING_MODEL": MODEL}):
            image = Path(tmp) / "photo.png"
            image.write_bytes(b"png fixture")
            url = "https://example.com/reference.jpg"
            self.assertEqual(llm.chat("Extract facts", images=[image, url]), "Готово")
        req = self.requests[0]
        self.assertEqual(str(req.url), "https://gateway.example/v1/responses")
        content = json.loads(req.content)["input"][0]["content"]
        self.assertEqual(content[0], {"type": "input_text", "text": "Extract facts"})
        self.assertEqual([(p["type"],p["image_url"]) for p in content[1:]], [
            ("input_image", "data:image/png;base64," + base64.b64encode(b"png fixture").decode()),
            ("input_image", url)])

    def test_legacy_settings_and_missing_reasoning_credentials_fail_before_sending(self):
        for setting in ({"REASONING_MODEL": "k3"}, {"REASONING_BASE_URL": "https://api.kimi.com/coding/v1"},
                        {"REASONING_API_KEY": ""}):
            with self.subTest(setting=list(setting)), patch.dict(os.environ, setting):
                with self.assertRaisesRegex(ValueError, "REASONING_"):
                    llm.chat("test")
        self.assertEqual(self.requests, [])

    def test_key_without_a_provider_address_is_never_forwarded_to_a_new_gateway(self):
        os.environ.pop("REASONING_BASE_URL")
        with self.assertRaisesRegex(ValueError, "REASONING_BASE_URL"):
            llm.chat("test")
        self.assertEqual(self.requests, [])

    def test_rejects_insecure_or_credential_bearing_api_base(self):
        for url in ("http://gateway.example/v1", "https://user@relay.invalid/v1",
                    "https://relay.invalid/v1?key=private", "https://relay.invalid/v1#fragment"):
            with self.subTest(url=url), patch.dict(os.environ, {"REASONING_BASE_URL": url}):
                with self.assertRaisesRegex(ValueError, "REASONING_BASE_URL"):
                    llm.chat("test")
        self.assertEqual(self.requests, [])

    def test_socket_failure_mid_stream_is_a_recoverable_run_error(self):
        class Interrupted(httpx.SyncByteStream):
            def __iter__(self):
                yield b'data: {"type":"response.output_text.delta","delta":"partial"}\n\n'
                raise httpx.ReadError("connection closed")

        def send(request):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Interrupted())

        with httpx.Client(transport=httpx.MockTransport(send)) as http, \
                patch("pipeline.llm.OpenAI", side_effect=lambda **kw: OpenAI(http_client=http, **kw)):
            with self.assertRaisesRegex(RuntimeError, "连接中断"):
                llm.chat("test")

    def test_partial_stream_empty_text_or_wrong_model_never_becomes_a_plan(self):
        delta = {"type": "response.output_text.delta", "output_index": 0, "content_index": 0,
                 "item_id": "msg_test", "sequence_number": 2, "delta": '{"facts":[]}'}
        incomplete = completed("partial")
        incomplete.update(type="response.incomplete")
        incomplete["response"].update(status="incomplete", incomplete_details={"reason":"max_output_tokens"})
        for events in ([delta], [delta,incomplete], [completed("  ")], [completed("looks valid", model="another-model")]):
            with self.subTest(last=events[-1]["type"]):
                self.events = events
                with self.assertRaises(RuntimeError):
                    llm.chat("test")
