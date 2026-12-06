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


class ModelScopeTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ref = self.root / "input.png"
        Image.new("RGB", (20, 30), "red").save(self.ref)
        response = io.BytesIO()
        Image.new("RGB", (48, 64), "blue").save(response, "JPEG")
        self.jpeg = response.getvalue()
        self.env = {"IMAGE_PROVIDER": "modelscope", "IMAGE_API_KEY": "unit-test-secret",
                    "IMAGE_BASE_URL": "https://api-inference.modelscope.cn/v1", "IMAGE_MODEL": "Qwen/Qwen-Image-Edit"}
        self.enterContext(patch.dict(os.environ, self.env))
        self.calls = []

    def invoke(self, handler, prompt="product on a white background", polls=4):
        from pipeline.modelscope import generate_image

        def record(request):
            self.calls.append(request)
            return handler(request)

        with httpx.Client(transport=httpx.MockTransport(record)) as client:
            target = self.root / "output.png"
            generate_image(prompt, self.ref, target, self.root / "private", client=client,
                           poll_limit=polls, poll_interval=0)
            return target

    def success(self, request):
        if request.method == "POST":
            return httpx.Response(200, json={"task_id": "task-1", "task_status": "SUCCEED"})
        if request.url.path.endswith("/tasks/task-1"):
            return httpx.Response(200, json={"task_status": "SUCCEED",
                                             "output_images": ["https://oss.example/out.png"]})
        return httpx.Response(200, content=self.jpeg, headers={"Content-Type": "image/jpeg"})

    def test_sends_reference_as_data_url_and_caches_delivered_png(self):
        target = self.invoke(self.success)
        with Image.open(target) as result:
            self.assertEqual((result.format, result.size), ("PNG", (48, 64)))
        post, poll, download = self.calls
        body = json.loads(post.content)
        self.assertEqual(body["model"], "Qwen/Qwen-Image-Edit")
        self.assertEqual(body["prompt"], "product on a white background")
        self.assertTrue(body["image_url"][0].startswith("data:image/"))
        image = Image.open(io.BytesIO(base64.b64decode(body["image_url"][0].split(",")[1])))
        self.assertEqual(image.size, (20, 30))
        self.assertEqual(post.headers["Authorization"], "Bearer unit-test-secret")
        self.assertEqual(post.headers["X-ModelScope-Async-Mode"], "true")
        self.assertEqual(poll.url.path, "/v1/tasks/task-1")
        self.assertEqual(poll.headers["X-ModelScope-Task-Type"], "image_generation")
        self.assertEqual(download.url.host, "oss.example")
        self.invoke(self.success)
        self.assertEqual(len(self.calls), 3)
        state = (self.root / "private" / "state.json").read_text()
        self.assertNotIn("unit-test-secret", state)
        self.assertNotIn("base64,", state)
        with self.assertRaisesRegex(ValueError, "输入|changed"):
            self.invoke(self.success, prompt="different")
        self.assertEqual(len(self.calls), 3)

    def test_polls_until_succeed_and_reads_images_on_submit(self):
        seen = {"polls": 0}

        def running_then_done(request):
            if request.method == "POST":
                return httpx.Response(200, json={"task_id": "task-1", "task_status": "SUCCEED"})
            if request.url.path.endswith("/tasks/task-1"):
                seen["polls"] += 1
                if seen["polls"] == 1:
                    return httpx.Response(200, json={"task_status": "RUNNING"})
                return httpx.Response(200, json={"task_status": "SUCCEED",
                                                 "output_images": ["https://oss.example/out.png"]})
            return httpx.Response(200, content=self.jpeg, headers={"Content-Type": "image/jpeg"})

        target = self.invoke(running_then_done)
        self.assertTrue(target.is_file())
        self.assertEqual(seen["polls"], 2)

    def test_failed_task_raises_and_rerun_resubmits(self):
        def failed(request):
            if request.method == "POST":
                return httpx.Response(200, json={"task_id": "task-bad"})
            return httpx.Response(200, json={"task_status": "FAILED",
                                             "errors": {"code": 0, "message": ""}})

        with self.assertRaisesRegex(RuntimeError, "出图失败"):
            self.invoke(failed)
        state = json.loads((self.root / "private" / "state.json").read_text())
        self.assertEqual(state["status"], "failed")
        posts = [c for c in self.calls if c.method == "POST"]
        self.invoke(self.success)
        self.assertEqual(len([c for c in self.calls if c.method == "POST"]), len(posts) + 1)

    def test_poll_limit_keeps_task_for_resume(self):
        def still_running(request):
            if request.method == "POST":
                return httpx.Response(200, json={"task_id": "task-1"})
            return httpx.Response(200, json={"task_status": "RUNNING"})

        with self.assertRaisesRegex(RuntimeError, "仍在生成"):
            self.invoke(still_running, polls=1)
        state = json.loads((self.root / "private" / "state.json").read_text())
        self.assertEqual(state["task_id"], "task-1")
        self.invoke(self.success)
        self.assertEqual(len([c for c in self.calls if c.method == "POST"]), 1)

    def test_missing_key_raises(self):
        with patch.dict(os.environ, {"MODELSCOPE_API_KEY": "", "IMAGE_API_KEY": ""}):
            with self.assertRaisesRegex(ValueError, "MODELSCOPE_API_KEY|IMAGE_API_KEY"):
                self.invoke(self.success)

    def test_rejects_non_https_base(self):
        with patch.dict(os.environ, {"IMAGE_BASE_URL": "http://insecure.example/v1"}):
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                self.invoke(self.success)


class DispatchTest(unittest.TestCase):
    def test_provider_and_base_url_resolution(self):
        from pipeline import imagegen

        with patch.dict(os.environ, {"IMAGE_PROVIDER": "modelscope", "IMAGE_BASE_URL": "",
                                     "MODELSCOPE_API_KEY": "ms-test"}):
            self.assertEqual(imagegen.provider(), "modelscope")
            self.assertEqual(imagegen.base_url(), "https://api-inference.modelscope.cn/v1")
            self.assertTrue(imagegen.has_key())
        with patch.dict(os.environ, {"IMAGE_PROVIDER": "", "IMAGE_BASE_URL": ""}):
            self.assertEqual(imagegen.provider(), "nervgate")
            self.assertEqual(imagegen.base_url(), "https://www.nervgate.com/v1")
        with patch.dict(os.environ, {"IMAGE_PROVIDER": "unknown"}):
            with self.assertRaisesRegex(ValueError, "IMAGE_PROVIDER"):
                imagegen.provider()

    def test_pollinations_refuses_reference_images(self):
        with patch.dict(os.environ, {"IMAGE_PROVIDER": "pollinations", "IMAGE_BASE_URL": ""}):
            from pipeline.pollinations import generate_image

            root = Path(self.enterContext(tempfile.TemporaryDirectory()))
            with self.assertRaisesRegex(ValueError, "不支持参考图"):
                generate_image("a red apple", root / "ref.png", root / "out.png", root / "state")


if __name__ == "__main__":
    unittest.main()
