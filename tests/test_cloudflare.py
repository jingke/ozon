import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from PIL import Image


ACCOUNT = "48d3d28a3d690ae06a7bca946e562eb4"


class CloudflareGenerateTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ref = self.root / "input.png"
        Image.new("RGB", (20, 30), "red").save(self.ref)
        self.env = {"CF_ACCOUNT_ID": ACCOUNT, "CF_API_TOKEN": "unit-test-secret",
                    "CF_IMAGE_MODEL": "@cf/black-forest-labs/flux-1-schnell"}
        self.enterContext(patch.dict(os.environ, self.env))
        self.calls = []
        buffer = io.BytesIO()
        Image.new("RGB", (64, 64), "orange").save(buffer, "JPEG")
        self.jpeg = buffer.getvalue()

    def invoke(self, handler):
        from pipeline.cloudflare import generate_image

        def record(request):
            self.calls.append(request)
            return handler(request)

        with httpx.Client(transport=httpx.MockTransport(record)) as client:
            target = self.root / "out.png"
            generate_image("a photo", self.ref, target, self.root / "state", client=client)
            return target

    def test_posts_prompt_and_writes_png(self):
        with patch.dict(os.environ, {"CF_EDIT_GENERATE": "0"}):
            target = self.invoke(lambda request: httpx.Response(
                200, json={"result": {"image": base64.b64encode(self.jpeg).decode()}}))
        self.assertEqual(self.calls[0].url.path,
                         f"/client/v4/accounts/{ACCOUNT}/ai/run/@cf/black-forest-labs/flux-1-schnell")
        self.assertEqual(json.loads(self.calls[0].content), {"prompt": "a photo"})
        self.assertEqual(self.calls[0].headers["Authorization"], "Bearer unit-test-secret")
        with Image.open(target) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (64, 64))

    def test_edit_generation_sends_the_reference_to_flux_two(self):
        target = self.invoke(lambda request: httpx.Response(
            200, json={"result": {"image": base64.b64encode(self.jpeg).decode()}}))
        self.assertEqual(self.calls[0].url.path,
                         f"/client/v4/accounts/{ACCOUNT}/ai/run/@cf/black-forest-labs/flux-2-dev")
        self.assertIn(b'name="image"', self.calls[0].content)
        with Image.open(target) as image:
            self.assertEqual(image.format, "PNG")

    def test_blank_frame_fails_loudly(self):
        white = io.BytesIO()
        Image.new("RGB", (64, 64), "white").save(white, "JPEG")
        with patch.dict(os.environ, {"CF_EDIT_GENERATE": "0"}):
            with self.assertRaisesRegex(RuntimeError, "空白图"):
                self.invoke(lambda request: httpx.Response(
                    200, json={"result": {"image": base64.b64encode(white.getvalue()).decode()}}))

    def test_provider_error_does_not_echo_the_body(self):
        with self.assertRaises(RuntimeError) as caught:
            self.invoke(lambda request: httpx.Response(
                401, content=json.dumps({"errors": [{"message": "Unauthorized"}]}).encode()))
        self.assertIn("HTTP 401", str(caught.exception))
        self.assertNotIn("unit-test-secret", str(caught.exception))


def _textured(size=(80, 100), seed=1):
    """A photo-like gradient so the repair guard sees structure, not a flat swatch."""
    image = Image.new("RGB", size)
    pixels = image.load()
    for y in range(size[1]):
        for x in range(size[0]):
            pixels[x, y] = ((x * 3 + seed * 17) % 256, (y * 5 + seed * 29) % 256, ((x + y) * 2) % 256)
    return image


class CloudflareRepairTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.photo = self.root / "card.png"
        _textured().save(self.photo)
        self.env = {"CF_ACCOUNT_ID": ACCOUNT, "CF_API_TOKEN": "unit-test-secret",
                    "CF_IMAGE_MODEL": "@cf/black-forest-labs/flux-1-schnell",
                    "CF_VERIFY_MODEL": "@cf/black-forest-labs/flux-2-dev"}
        self.enterContext(patch.dict(os.environ, self.env))
        buffer = io.BytesIO()
        _textured(seed=1).save(buffer, "JPEG", quality=95)
        self.jpeg = buffer.getvalue()

    def test_sends_multipart_image_and_prompt_to_flux_two(self):
        from pipeline.cloudflare import repair

        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"result": {"image": base64.b64encode(self.jpeg).decode()}})

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            png = repair(self.photo, client=client)
        self.assertEqual(calls[0].url.path,
                         f"/client/v4/accounts/{ACCOUNT}/ai/run/@cf/black-forest-labs/flux-2-dev")
        body = calls[0].content
        self.assertIn(b'name="prompt"', body)
        self.assertIn(b'name="image"', body)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")

    def test_repair_generated_caches_by_photo_digest(self):
        from pipeline.cloudflare import repair_generated

        calls = []

        def handler(request):
            calls.append(request)
            return httpx.Response(200, json={"result": {"image": base64.b64encode(self.jpeg).decode()}})

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            first = repair_generated(self.photo, root=self.root, kind="hero", client=client)
            second = repair_generated(self.photo, root=self.root, kind="hero", client=client)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)


class CloudflareReviewTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.final = self.root / "images" / "hero.png"
        self.final.parent.mkdir()
        _textured(seed=7).save(self.final)
        self.env = {"CF_ACCOUNT_ID": ACCOUNT, "CF_API_TOKEN": "unit-test-secret",
                    "CF_VERIFY_MODEL": "@cf/black-forest-labs/flux-2-dev",
                    "REVIEW_PROVIDER": "cloudflare"}
        self.enterContext(patch.dict(os.environ, self.env))
        buffer = io.BytesIO()
        _textured(seed=7).save(buffer, "JPEG")
        self.jpeg = buffer.getvalue()
        self.fingerprint = "a" * 64

    def call(self, boxes):
        from pipeline.image_review import review_card

        with patch("pipeline.localize.read_boxes", side_effect=boxes), \
                patch("pipeline.cloudflare.repair",
                      return_value=_jpeg_to_png(self.jpeg)):
            return review_card("hero", {"card": {"title": "Заголовок", "lines": []}},
                               self.final, self.final, root=self.root, fingerprint=self.fingerprint)

    def test_pass_when_repaired_card_is_clean(self):
        result = self.call(lambda path: [])
        self.assertEqual(result["decision"], "pass")
        self.assertEqual(result["reader"], "cloudflare")
        receipt = json.loads((self.root / "visual-evidence" / f"hero-{self.fingerprint}.json").read_text())
        self.assertEqual(receipt["protocol"], "cloudflare-repair-v1")

    def test_chinese_left_in_the_repair_is_flagged(self):
        result = self.call(lambda path: [{"box": [0.1, 0.1, 0.2, 0.1], "text": "外贸报价"}])
        self.assertEqual(result["checks"]["copy"], "flag")
        self.assertEqual(result["decision"], "review")


def _jpeg_to_png(data):
    with Image.open(io.BytesIO(data)) as image:
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
    return buffer.getvalue()


if __name__ == "__main__":
    unittest.main()
