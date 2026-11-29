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
