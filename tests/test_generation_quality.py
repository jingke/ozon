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


def png_bytes(colour, size=(48, 64)):
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, "PNG")
    return buffer.getvalue()


def checker_bytes(size=(48, 64)):
    image = Image.new("RGB", size, "black")
    pixels = image.load()
    for y in range(size[1]):
        for x in range(size[0]):
            pixels[x, y] = (255, 255, 255) if (x // 4 + y // 4) % 2 else (0, 0, 0)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


class ModelScopeGenerationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "IMAGE_PROVIDER": "modelscope", "MODELSCOPE_API_KEY": "unit-test-secret",
            "IMAGE_BASE_URL": "https://api-inference.modelscope.cn/v1",
            "IMAGE_MODEL": "test-edit-model", "IMAGE_CANDIDATES": "1", "IMAGE_BLANK_RETRIES": "2",
            "IMAGE_NEGATIVE_PROMPT": "blank, empty"},
            clear=False))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ref = self.root / "input.png"
        Image.new("RGB", (20, 30), "red").save(self.ref)
        self.posts = []

    def invoke(self, frames):
        """frames: list of image bytes returned for each submitted task, in order."""
        from pipeline.modelscope import generate_image
        counter = {"task": 0}
        frames = list(frames)

        def handler(request):
            if request.method == "POST":
                self.posts.append(json.loads(request.content))
                counter["task"] += 1
                return httpx.Response(200, json={"task_id": f"task-{counter['task']}"})
            if "/tasks/" in request.url.path:
                task = request.url.path.rsplit("/", 1)[-1]
                return httpx.Response(200, json={"task_status": "SUCCEED",
                                                 "output_images": [f"https://oss.example/{task}.png"]})
            index = int(request.url.path.rsplit("/", 1)[-1].split("-")[-1].split(".")[0]) - 1
            return httpx.Response(200, content=frames[index], headers={"Content-Type": "image/png"})

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            target = self.root / "output.png"
            generate_image("a red cup", self.ref, target, self.root / "state", client=client,
                           poll_limit=0, poll_interval=0)
        return target

    def test_blank_frame_is_resubmitted_with_a_fresh_seed(self):
        target = self.invoke([png_bytes("white"), png_bytes((0, 0, 200))])
        self.assertEqual(len(self.posts), 2)
        self.assertNotEqual(self.posts[0]["seed"], self.posts[1]["seed"])
        self.assertEqual(self.posts[0]["negative_prompt"], "blank, empty")
        with Image.open(target) as image:
            self.assertEqual(image.convert("RGB").getpixel((10, 10)), (0, 0, 200))

    def test_persistent_blank_frames_raise_a_clear_actionable_error(self):
        from pipeline.modelscope import generate_image
        counter = {"task": 0}

        def handler(request):
            if request.method == "POST":
                counter["task"] += 1
                return httpx.Response(200, json={"task_id": f"task-{counter['task']}"})
            if "/tasks/" in request.url.path:
                return httpx.Response(200, json={"task_status": "SUCCEED",
                                                 "output_images": ["https://oss.example/white.png"]})
            return httpx.Response(200, content=png_bytes("white"))

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            with self.assertRaisesRegex(RuntimeError, "空图"):
                generate_image("a red cup", self.ref, self.root / "output.png", self.root / "state",
                               client=client, poll_limit=0, poll_interval=0)
        self.assertEqual(counter["task"], 3)  # first submission plus two blank retries

    def test_two_candidates_pick_the_sharper_frame(self):
        with patch.dict(os.environ, {"IMAGE_CANDIDATES": "2"}):
            target = self.invoke([png_bytes((200, 205, 210)), checker_bytes()])
        self.assertEqual(len(self.posts), 2)
        with Image.open(target) as image:
            # The checkerboard wins over the near-uniform candidate.
            self.assertEqual(image.convert("RGB").getpixel((4, 0)), (255, 255, 255))

    def test_cache_hit_returns_without_new_submissions(self):
        target = self.invoke([png_bytes((0, 0, 200))])
        state = json.loads((self.root / "state" / "state.json").read_text())
        self.assertEqual(state["status"], "delivered")
        self.assertEqual(state["candidates"][0]["sha256"], __import__("hashlib").sha256(
            Path(target).read_bytes()).hexdigest())
        self.assertEqual(len([p for p in self.posts]), 1)


class CompositeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "COMPOSITE_BG_MODEL": "test-bg-model"}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def photo(self, colour_a="white", size=(400, 300), product=(200, 150)):
        image = Image.new("RGB", size, colour_a)
        left = (size[0] - product[0]) // 2
        top = (size[1] - product[1]) // 2
        from PIL import ImageDraw
        ImageDraw.Draw(image).rectangle((left, top, left + product[0] - 1, top + product[1] - 1),
                                        fill=(200, 30, 40))
        path = self.root / "photo.png"
        image.save(path)
        return path

    def backdrop(self, *_args, **_kwargs):
        path = Path(_args[2])
        Image.new("RGB", (512, 512), (235, 235, 232)).save(path)

    def test_real_product_pixels_are_pasted_onto_a_generated_backdrop(self):
        from pipeline.composite import generate
        reference = self.photo()
        target = self.root / "original.png"
        with patch("pipeline.imagegen.generate_image", side_effect=self.backdrop):
            state = generate("hero", reference, target, self.root / "state")
        self.assertEqual(state["model"], "composite")
        with Image.open(target) as image:
            self.assertEqual(image.size, (900, 1200))
            reds = [(x, y) for x in range(0, 900, 20) for y in range(0, 700, 20)
                    if image.convert("RGB").getpixel((x, y))[0] > 150
                    and image.convert("RGB").getpixel((x, y))[1] < 90]
            self.assertTrue(reds, "the real product must be visible in the composite")

    def test_busy_border_raises_composite_unavailable(self):
        from pipeline.composite import CompositeUnavailable, generate
        reference = self.root / "busy.png"
        image = Image.new("RGB", (300, 200))
        pixels = image.load()
        for y in range(200):
            for x in range(300):
                pixels[x, y] = ((x * 7) % 256, (y * 11) % 256, ((x + y) * 5) % 256)
        image.save(reference)
        with self.assertRaises(CompositeUnavailable):
            generate("hero", reference, self.root / "original.png", self.root / "state")

    def test_missing_image_provider_model_is_a_clear_composite_failure(self):
        from pipeline.composite import CompositeUnavailable, generate
        with patch.dict(os.environ, {"IMAGE_MODEL": "", "IMAGE_API_KEY": "unit-test-secret"}):
            with self.assertRaisesRegex(CompositeUnavailable, "背景生成失败"):
                generate("hero", self.photo(), self.root / "original.png", self.root / "state")


if __name__ == "__main__":
    unittest.main()
