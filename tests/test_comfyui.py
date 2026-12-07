import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image


def _textured(size=(128, 160), seed=1):
    image = Image.new("RGB", size)
    pixels = image.load()
    for y in range(size[1]):
        for x in range(size[0]):
            pixels[x, y] = ((x * 3 + seed * 17) % 256,
                            (y * 5 + seed * 29) % 256,
                            ((x + y) * 2) % 256)
    return image


def _png(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "COMFYUI_UNET": "flux3_image_klein_sd-Q4_K_M.gguf",
            "COMFYUI_CLIP": "qwen3vl_4b_int8_convrot.safetensors",
            "COMFYUI_VAE": "flux2-vae.safetensors",
        }))

    def test_edit_workflow_uses_the_local_flux3_gguf_and_reference_latent(self):
        from pipeline.comfyui import _workflow

        graph = _workflow("keep the card", ["ozon-ref.png"], width=768, height=1024, megapixels=0.5)
        self.assertEqual(graph["1"]["class_type"], "UnetLoaderGGUF")
        self.assertEqual(graph["1"]["inputs"]["unet_name"], "flux3_image_klein_sd-Q4_K_M.gguf")
        self.assertEqual(graph["2"]["inputs"]["type"], "flux3")
        self.assertEqual(graph["7"]["class_type"], "ReferenceMultiLatent")
        self.assertEqual(graph["7"]["inputs"]["images.image0"], ["10", 0])
        self.assertEqual(graph["7"]["inputs"]["resolution"], "resize")
        self.assertEqual(graph["8"]["inputs"]["negative"], ["7", 1])
        self.assertEqual(graph["21"]["class_type"], "SaveImage")

    def test_text_workflow_uses_an_empty_flux2_latent(self):
        from pipeline.comfyui import _workflow

        graph = _workflow("a red fox", [], width=512, height=512, megapixels=0.5)
        self.assertEqual(graph["6"]["class_type"], "EmptyFlux2LatentImage")
        self.assertEqual(graph["8"]["inputs"]["latent_image"], ["6", 0])


class ProviderTest(unittest.TestCase):
    def test_comfyui_is_registered_and_does_not_require_an_api_key(self):
        from pipeline import imagegen

        with patch.dict(os.environ, {
            "IMAGE_PROVIDER": "comfyui",
            "IMAGE_BASE_URL": "http://127.0.0.1:8188",
            "IMAGE_MODEL": "flux3_image_klein_sd-Q4_K_M.gguf",
        }, clear=False):
            self.assertEqual(imagegen.provider(), "comfyui")
            self.assertEqual(imagegen.base_url(), "http://127.0.0.1:8188")
            self.assertTrue(imagegen.has_key())
            self.assertEqual(imagegen.model_name(), "flux3_image_klein_sd-Q4_K_M.gguf")

    def test_review_backend_uses_comfyui(self):
        from pipeline import image_review

        with patch.dict(os.environ, {
            "REVIEW_PROVIDER": "comfyui",
            "COMFYUI_BASE_URL": "http://127.0.0.1:8188",
            "COMFYUI_MODEL": "flux3_image_klein_sd-Q4_K_M.gguf",
            "IMAGE_MODEL": "flux3_image_klein_sd-Q4_K_M.gguf",
        }, clear=False):
            self.assertEqual(image_review.review_model(), "flux3_image_klein_sd-Q4_K_M.gguf")
            self.assertEqual(image_review.review_protocol(), "comfyui-repair-v1")
            self.assertEqual(image_review.review_method(), "comfyui_repair")
            self.assertEqual(image_review.review_endpoint(), "http://127.0.0.1:8188")

    def test_non_loopback_http_is_rejected(self):
        from pipeline.comfyui import base

        with patch.dict(os.environ, {"COMFYUI_BASE_URL": "http://example.com:8188"}, clear=False):
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                base()


class ReviewTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.final = self.root / "images" / "hero.png"
        self.final.parent.mkdir()
        self.photo = _textured(seed=7)
        self.photo.save(self.final)
        self.fingerprint = "a" * 64
        self.enterContext(patch.dict(os.environ, {
            "REVIEW_PROVIDER": "comfyui",
            "COMFYUI_MODEL": "flux3_image_klein_sd-Q4_K_M.gguf",
        }, clear=False))

    def call(self, boxes, repaired=None):
        from pipeline.comfyui import review_card

        with patch("pipeline.localize.read_boxes", side_effect=boxes), \
                patch("pipeline.comfyui.repair", return_value=repaired or _png(self.photo)):
            return review_card("hero", {"card": {"title": "Заголовок", "lines": []}},
                               self.final, self.final, root=self.root, fingerprint=self.fingerprint)

    def test_clean_repair_passes_and_writes_a_receipt(self):
        result = self.call(lambda path: [])
        self.assertEqual(result["decision"], "pass")
        self.assertEqual(result["reader"], "comfyui")
        receipt = json.loads((self.root / "visual-evidence" / f"hero-{self.fingerprint}.json").read_text())
        self.assertEqual(receipt["protocol"], "comfyui-repair-v1")
        self.assertEqual(receipt["checks"], {"product": "pass", "copy": "pass", "layout": "pass"})

    def test_chinese_left_in_the_repair_is_flagged(self):
        result = self.call(lambda path: [{"box": [0.1, 0.1, 0.2, 0.1], "text": "外贸报价"}])
        self.assertEqual(result["checks"]["copy"], "flag")
        self.assertEqual(result["decision"], "review")

    def test_washout_is_reported_as_unsure(self):
        white = Image.new("RGB", (128, 160), "white")
        result = self.call(lambda path: [], _png(white))
        self.assertEqual(result["checks"]["product"], "unsure")
        self.assertEqual(result["decision"], "review")


if __name__ == "__main__":
    unittest.main()
