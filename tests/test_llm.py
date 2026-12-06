import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import OpenAI

from pipeline import llm, planning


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
                                                   "REASONING_MODEL": MODEL,
                                                   "REASONING_RETRIES": "0",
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

    def test_missing_reasoning_credentials_fail_before_sending(self):
        with patch.dict(os.environ, {"REASONING_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "REASONING_API_KEY"):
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

    def test_planning_traces_identify_template_across_products_and_report_actual_usage(self):
        self.events = [completed('{"cards":[]}')]
        self.events[0]["response"]["usage"] = {"input_tokens": 14, "output_tokens": 6, "total_tokens": 20}
        with patch.object(llm, "observation", create=True) as start, patch.object(llm, "annotate", create=True) as update:
            for instruction, product in ((planning.EXTRACT, "private SKU"), (planning.EXTRACT, "second SKU"),
                                         (planning.TEXT_AUDIT, "private SKU")):
                self.assertEqual(planning._model_json(instruction, product, ["https://private.example/photo"]),
                                 {"cards":[]})
        self.assertEqual(len(start.call_args_list), 3)
        generations = [c.kwargs for c in start.call_args_list]
        self.assertEqual([c.args for c in start.call_args_list], [("astra.responses",)] * 3)
        self.assertEqual([g["metadata"]["call_kind"] for g in generations], ["extract", "extract", "text_audit"])
        hashes = [g["metadata"]["template_sha256"] for g in generations]
        self.assertRegex(hashes[0], r"^[0-9a-f]{64}$")
        self.assertEqual(hashes[0], hashes[1])
        self.assertNotEqual(hashes[0], hashes[2])
        self.assertEqual(generations[0]["model"], MODEL)
        self.assertEqual(generations[0]["input"]["image_count"], 1)
        self.assertEqual(generations[0]["model_parameters"]["max_output_tokens"], llm.DEFAULT_MAX_TOKENS)
        counts = [c.kwargs["usage_details"] for c in update.call_args_list if "usage_details" in c.kwargs]
        self.assertEqual(counts, [{"input": 14, "output": 6}] * 3)
        self.assertEqual(update.call_args.kwargs["output"], {"text_length": 12})
        trace = repr((start.call_args_list, update.call_args_list))
        for private in ("private SKU", "second SKU", "private.example", "reasoning-test", '{"cards":[]}',
                        planning.EXTRACT[:30], planning.SYSTEM[:30]):
            self.assertNotIn(private, trace)

    def test_generation_omits_usage_if_provider_returns_no_counts(self):
        with patch.object(llm, "observation", create=True), patch.object(llm, "annotate", create=True) as update:
            self.assertEqual(llm.chat("private request", max_tokens=100, temperature=0.5), "Готово")
        self.assertTrue(update.call_args)
        self.assertFalse(any("usage_details" in c.kwargs for c in update.call_args_list))

    def test_incomplete_response_reports_provider_usage_without_partial_reply(self):
        event = completed("private partial result")
        event.update(type="response.incomplete")
        event["response"].update(status="incomplete", incomplete_details={"reason": "max_output_tokens"},
                                 usage={"input_tokens": 17, "output_tokens": 3, "total_tokens": 20})
        self.events = [event]
        with patch.object(llm, "observation", create=True), patch.object(llm, "annotate", create=True) as update:
            with self.assertRaisesRegex(RuntimeError, "不完整"):
                llm.chat("do not trace this prompt")
        self.assertTrue(update.call_args)
        self.assertEqual(update.call_args.kwargs, {"usage_details": {"input": 17, "output": 3}})

    def test_http_failure_traces_only_numeric_gateway_status(self):
        for code in (401, 429):
            response = httpx.Response(code, headers={"x-private": "private-header", "x-should-retry": "false"},
                                      json={"error": {"message": "private error"}})
            with self.subTest(code=code), httpx.Client(transport=httpx.MockTransport(lambda r: response)) as http, \
                    patch("pipeline.llm.OpenAI", side_effect=lambda **kw: OpenAI(http_client=http, **kw)), \
                    patch.object(llm, "annotate") as update:
                with self.assertRaisesRegex(RuntimeError, f"HTTP {code}"):
                    llm.chat("private prompt")
                update.assert_called_once_with(metadata={"http_status": code})


CHAT_CHUNKS = [
    {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "k3.1-pro",
     "choices": [{"index": 0, "delta": {"content": "Готово"}, "finish_reason": None}]},
    {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "k3.1-pro",
     "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
     "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}},
]


class ChatProtocolTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "REASONING_MODEL": "k3.1-pro",
            "REASONING_API_KEY": "kimi-test", "REASONING_BASE_URL": "https://api.kimi.com/coding/v1"},
            clear=True))
        self.requests = []

    def send(self, body):
        def handler(request):
            self.requests.append(request)
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=("".join("data: " + json.dumps(c) + "\n\n" for c in CHAT_CHUNKS)
                                           + "data: [DONE]\n\n").encode())
        def client(**kw):
            return OpenAI(http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)
        with patch("pipeline.llm.OpenAI", side_effect=client):
            return llm.chat(body)

    def test_chat_model_streams_text_from_chat_completions(self):
        self.assertEqual(self.send("ping"), "Готово")
        req = self.requests[0]
        self.assertEqual(str(req.url), "https://api.kimi.com/coding/v1/chat/completions")
        self.assertEqual(json.loads(req.content)["model"], "k3.1-pro")

    def test_explicit_responses_protocol_overrides_detection(self):
        self.enterContext(patch.dict(os.environ, {"REASONING_API": "responses"}))
        body = "data: " + json.dumps(completed("Готово", model="k3.1-pro")) + "\n\n" + "data: [DONE]\n\n"
        def handler(request):
            self.requests.append(request)
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())
        def client(**kw):
            return OpenAI(http_client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)
        with patch("pipeline.llm.OpenAI", side_effect=client):
            self.assertEqual(llm.chat("ping"), "Готово")
        self.assertEqual(str(self.requests[0].url), "https://api.kimi.com/coding/v1/responses")


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "REASONING_MODEL": "k3.1-pro",
            "REASONING_API_KEY": "kimi-test", "REASONING_BASE_URL": "https://api.kimi.com/coding/v1",
            "REASONING_RETRIES": "2"}, clear=True))
        self.requests = []

    def run_with(self, handler):
        def record(request):
            self.requests.append(request)
            return handler(request)

        def client(**kw):
            return OpenAI(http_client=httpx.Client(transport=httpx.MockTransport(record)), **kw)
        with patch("pipeline.llm.OpenAI", side_effect=client):
            return llm.chat("ping")

    def test_transient_429_honours_retry_after_and_succeeds(self):
        body = "".join("data: " + json.dumps(c) + "\n\n" for c in CHAT_CHUNKS) + "data: [DONE]\n\n"
        def handler(request):
            if len(self.requests) == 1:
                return httpx.Response(429, headers={"retry-after": "0", "content-type": "application/json"},
                                      json={"error": {"message": "rate limit reached"}})
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body.encode())
        self.assertEqual(self.run_with(handler), "Готово")
        self.assertEqual(len(self.requests), 2)

    def test_quota_429_is_not_retried_by_the_outer_loop(self):
        def handler(request):
            return httpx.Response(429, headers={"retry-after": "0", "content-type": "application/json"},
                                  json={"error": {"message": "You've reached your 5-hour usage limit."}})
        with self.assertRaisesRegex(RuntimeError, "额度用尽"):
            self.run_with(handler)
        # The OpenAI SDK retries once internally; our loop must not add further attempts.
        self.assertLessEqual(len(self.requests), 2)
