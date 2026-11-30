import base64
import hashlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image


class NervGateTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("pipeline.nervgate"), "Missing image provider")
        from pipeline.nervgate import generate_image
        self.generate = generate_image
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ref = self.root / "input.png"
        Image.new("RGB", (20, 30), "red").save(self.ref)
        response = io.BytesIO()
        Image.new("RGB", (48, 64), "blue").save(response, "JPEG")
        self.jpeg = response.getvalue()
        self.env = {"IMAGE_API_KEY": "unit-test-secret", "IMAGE_BASE_URL": "https://gateway.example/v1",
                    "IMAGE_MODEL": "GPT-Image-2.5-Flare"}
        self.enterContext(patch.dict(os.environ, self.env))
        self.calls = []

    def invoke(self, handler, prompt="product on a white background", polls=0):
        def record(request):
            self.calls.append(request)
            return handler(request)
        with httpx.Client(transport=httpx.MockTransport(record)) as client:
            target = self.root / "output.png"
            self.generate(prompt, self.ref, target, self.root / "private", client=client, poll_limit=polls)
            return target

    def success(self, request):
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(self.jpeg).decode()}]})

    def test_sends_reference_and_caches_verified_png_for_identical_operation(self):
        target = self.invoke(self.success)
        with Image.open(target) as result:
            self.assertEqual((result.format, result.size), ("PNG", (48, 64)))
        req = self.calls[0]
        body = json.loads(req.content)
        self.assertEqual(body["model"], self.env["IMAGE_MODEL"])
        self.assertTrue(body["image"][0].startswith("data:image/"))
        image = Image.open(io.BytesIO(base64.b64decode(body["image"][0].split(",")[1])))
        self.assertEqual(image.size, (20, 30))
        self.assertEqual(req.headers["Authorization"], "Bearer unit-test-secret")
        self.invoke(self.success)
        self.assertEqual(len(self.calls), 1)
        state = (self.root / "private" / "state.json").read_text()
        self.assertNotIn("unit-test-secret", state)
        self.assertNotIn("base64,", state)
        with self.assertRaisesRegex(ValueError, "输入|changed"):
            self.invoke(self.success, prompt="different")
        self.assertEqual(len(self.calls), 1)

    def test_timeout_queries_hash_of_original_key_instead_of_resubmitting(self):
        def timeout(request):
            raise httpx.ReadTimeout("unknown", request=request)
        with self.assertRaises(RuntimeError):
            self.invoke(timeout)
        self.invoke(self.success)
        post, lookup = self.calls
        digest = hashlib.sha256(post.headers["Idempotency-Key"].encode()).hexdigest()
        self.assertEqual(lookup.method, "GET")
        self.assertEqual(lookup.url.path, "/v1/images/requests/nerv-idem-" + digest)

    def test_processing_uses_same_origin_receipt_and_unsigned_result_download(self):
        def run(request):
            if request.method == "POST":
                return httpx.Response(202, headers={"X-Nerv-Image-Receipt": "nervr_42", "Retry-After": "0"},
                                      json={"status": "processing"})
            if request.url.host == "gateway.example":
                self.assertEqual(request.url.path, "/v1/images/results/nervr_42")
                return httpx.Response(200, json={"data": [{"url": "https://cdn.example/result"}]})
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(200, content=self.jpeg)
        self.assertTrue(self.invoke(run, polls=1).is_file())
        self.assertEqual([r.method for r in self.calls], ["POST", "GET", "GET"])

    def test_untrusted_poll_url_does_not_receive_auth_and_corrupt_200_is_rejected(self):
        def pending(request):
            return httpx.Response(202, json={"poll_url": "https://elsewhere.example/v1/images/results/bad"})
        with self.assertRaises(RuntimeError):
            self.invoke(pending)
        with self.assertRaises(RuntimeError):
            self.invoke(lambda r: httpx.Response(200, json={"data": [{"b64_json": "YnJva2Vu"}]}))
        self.assertEqual(self.calls[-1].url.host, "gateway.example")
        self.assertFalse((self.root / "output.png").exists())

    def test_needs_review_and_failed_status_never_publish_pixels(self):
        for status in ("needs_review", "failed"):
            with self.subTest(status=status), self.assertRaises(RuntimeError):
                self.invoke(lambda r: httpx.Response(200, json={"status": status, "data":[{"b64_json": base64.b64encode(self.jpeg).decode()}]}))
            self.assertFalse((self.root / "output.png").exists())

    def test_visual_inspector_can_pin_its_model_and_send_two_independent_reference_images(self):
        image_two = self.root / "second.png"
        Image.new("RGB", (45, 65), "yellow").save(image_two)
        with patch.dict(os.environ, {"IMAGE_MODEL": "unrelated-render-model"}):
            with httpx.Client(transport=httpx.MockTransport(lambda r: self.calls.append(r) or self.success(r))) as client:
                self.generate("compare", self.ref, self.root/"raw.png", self.root/"private", client=client,
                              model="GPT-Image-2.5-Flare", additional_references=(image_two,))
        data=json.loads(self.calls[0].content)
        self.assertEqual(data["model"],"GPT-Image-2.5-Flare")
        self.assertEqual([Image.open(io.BytesIO(base64.b64decode(s.split(",")[1]))).size for s in data["image"]],
                         [(20,30),(45,65)])

    def test_unknown_state_is_held_with_support_reference_even_if_pixels_arrive(self):
        def cancelled(request):
            return httpx.Response(200, headers={"X-Request-Id":"support-123"},
                                  json={"status":"cancelled","data":[{"b64_json":base64.b64encode(self.jpeg).decode()}]})
        with self.assertRaises(RuntimeError):
            self.invoke(cancelled)
        state = json.loads((self.root / "private/state.json").read_bytes())
        self.assertEqual(state["server_request_id"], "support-123")
        self.assertFalse((self.root / "output.png").exists())

    def test_terminal_released_failure_is_not_queried_again(self):
        def failure(request):
            return httpx.Response(200, json={"status":"failed", "billing_status":"released"})
        with self.assertRaises(RuntimeError):
            self.invoke(failure)
        with self.assertRaises(RuntimeError):
            self.invoke(self.success)
        self.assertEqual(len(self.calls), 1)

    def test_trace_describes_submission_recovery_and_cache_without_billing_duplicates(self):
        from pipeline import nervgate
        with patch.object(nervgate, "observation", create=True) as start, patch.object(nervgate, "annotate", create=True) as update:
            with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(202, json={"status": "processing"}))) as client:
                with self.assertRaises(RuntimeError):
                    self.generate("private prompt", self.ref, self.root / "final.png", self.root / "operations/hero",
                                  client=client, poll_limit=0)
            with httpx.Client(transport=httpx.MockTransport(self.success)) as client:
                for _ in range(2):
                    self.generate("private prompt", self.ref, self.root / "final.png", self.root / "operations/hero",
                                  client=client, poll_limit=0)
        self.assertEqual(len(start.call_args_list), 3)
        for entry in start.call_args_list:
            self.assertEqual(entry.args, ("nervgate.image",))
            self.assertEqual(entry.kwargs["model"], self.env["IMAGE_MODEL"])
            self.assertEqual(entry.kwargs["input"]["image_count"], 1)
            self.assertEqual(entry.kwargs["metadata"]["purpose"], "render")
            self.assertEqual(entry.kwargs["metadata"]["card_kind"], "hero")
        modes = [c.kwargs["metadata"]["operation_mode"] for c in update.call_args_list
                 if "operation_mode" in c.kwargs.get("metadata", {})]
        self.assertEqual(modes, ["submit", "resume", "cache"])
        trace = repr((start.call_args_list, update.call_args_list))
        for private in ("private prompt", "unit-test-secret", "gateway.example", "base64", str(self.root), "nerv-idem"):
            self.assertNotIn(private, trace)

    def test_trace_labels_review_operations_and_omits_arbitrary_model_strings(self):
        from pipeline import nervgate
        with patch.object(nervgate, "observation", create=True) as start, patch.object(nervgate, "annotate", create=True):
            with httpx.Client(transport=httpx.MockTransport(self.success)) as client:
                for folder in ("review-operations", "source-review-operations"):
                    self.generate("private instructions", self.ref, self.root / "detail-private.png",
                                  self.root / folder / "private-id", client=client, model="https://secret.example/token",
                                  additional_references=(self.ref,))
        self.assertEqual(len(start.call_args_list), 2)
        review, verify = [c.kwargs for c in start.call_args_list]
        self.assertEqual(review["metadata"]["purpose"], "final_review")
        self.assertEqual(review["metadata"]["card_kind"], "detail")
        self.assertEqual(verify["metadata"]["purpose"], "source_verification")
        self.assertNotIn("card_kind", verify["metadata"])
        self.assertEqual(verify["input"]["image_count"], 2)
        for private in ("secret.example", "private"):
            self.assertNotIn(private, repr(start.call_args_list))

    def test_trace_distinguishes_poll_http_status_and_attempts_from_cached_delivery(self):
        from pipeline import nervgate
        responses = iter([httpx.Response(202, headers={"Retry-After": "0"}, json={"status": "processing"}),
                          httpx.Response(429, json={"status": "private-response", "error": "private-message"}),
                          httpx.Response(401, json={"status": "private-response"})])
        def fields(update):
            metadata = {}
            for call in update.call_args_list:
                metadata.update(call.kwargs.get("metadata", {}))
            self.assertNotIn("private-", repr(metadata))
            return metadata
        with patch.object(nervgate, "annotate") as update:
            for code, mode, calls in [(429, "submit", 2), (401, "resume", 1)]:
                update.reset_mock()
                with self.assertRaisesRegex(RuntimeError, f"HTTP {code}"):
                    self.invoke(lambda r: next(responses), polls=1)
                metadata = fields(update)
                self.assertEqual(metadata.get("http_status"), code)
                self.assertEqual(metadata.get("operation_request_count"), calls)
                self.assertEqual(metadata["operation_mode"], mode)
            update.reset_mock()
            self.invoke(self.success)
            self.assertEqual(fields(update).get("http_status"), 200)
            self.assertEqual(fields(update).get("operation_request_count"), 1)
            update.reset_mock()
            self.invoke(self.success)
            self.assertNotIn("http_status", fields(update))
            self.assertEqual(fields(update).get("operation_request_count"), 0)
            self.assertEqual(fields(update)["operation_mode"], "cache")
        self.assertEqual(len(self.calls), 4)

    def test_timed_out_poll_counts_attempt_and_keeps_last_received_status(self):
        from pipeline import nervgate
        def processing(request):
            if request.method == "GET":
                raise httpx.ReadTimeout("private error", request=request)
            return httpx.Response(202, headers={"Retry-After": "0"}, json={"status": "processing"})
        with patch.object(nervgate, "annotate") as update, self.assertRaises(RuntimeError):
            self.invoke(processing, polls=1)
        metadata = {}
        for call in update.call_args_list:
            metadata.update(call.kwargs.get("metadata", {}))
        self.assertEqual(metadata.get("operation_request_count"), 2)
        self.assertEqual(metadata.get("http_status"), 202)

    def test_trace_normalizes_known_model_case_while_gateway_receives_configured_spelling(self):
        from pipeline import nervgate
        with patch.dict(os.environ, {"IMAGE_MODEL": "gpt-image-2.5-flare"}), patch.object(nervgate, "observation") as start:
            self.invoke(self.success)
        self.assertEqual(json.loads(self.calls[0].content)["model"], "gpt-image-2.5-flare")
        self.assertEqual(start.call_args.kwargs["model"], "GPT-Image-2.5-Flare")

    def test_trace_separates_private_file_download_status_from_operation_status(self):
        from pipeline import nervgate
        url = "https://private-file.example/image?signature=private-signature"
        for status in (403, 200):
            def deliver(request):
                if request.url.host == "gateway.example":
                    return httpx.Response(200, json={"data": [{"url": url}]})
                return httpx.Response(status, content=self.jpeg)
            with self.subTest(status=status), patch.object(nervgate, "annotate") as update:
                if status == 403:
                    with self.assertRaisesRegex(RuntimeError, "图片下载 HTTP 403"):
                        self.invoke(deliver)
                else:
                    self.assertTrue(self.invoke(deliver).is_file())
                fields = {}
                for call in update.call_args_list:
                    fields.update(call.kwargs.get("metadata", {}))
                self.assertEqual(fields["http_status"], 200)
                self.assertEqual(fields["operation_request_count"], 1)
                self.assertEqual(fields.get("download_http_status"), status)
                self.assertNotIn("private-file", repr(update.call_args_list))
                self.assertNotIn("private-signature", repr(update.call_args_list))
