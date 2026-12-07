"""Submit one reference-guided image task through ModelScope API-Inference.

The endpoint is an asynchronous two-step protocol with a verified quirk: the
submit response always claims ``task_status: SUCCEED`` even for tasks that later
fail, so only the polled terminal state counts. Image URLs are therefore taken
away immediately (terminal records are recycled and later re-reads can report a
false FAILED), and a submitted task must never be assumed complete.
"""

from contextlib import nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import random
import time
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageFilter, ImageStat

from .nervgate import _operation_metadata, _reference, _request, _result_png
from .storage import locked, write_bytes, write_json
from .imagegen import model_name as image_model_name
from .tracing import annotate, observation, timing_span


DEFAULT_BASE = "https://api-inference.modelscope.cn/v1"
POLL_INTERVAL = 15.0
POLL_LIMIT = 60
DEFAULT_NEGATIVE = "blank, empty, plain white image, featureless, solid colour background only, watermark"


def _positive_env(name, default):
    value = os.environ.get(name, "").strip()
    return int(value) if value.isdecimal() and int(value) > 0 else default


def _nonneg_env(name, default):
    value = os.environ.get(name, "").strip()
    return int(value) if value.isdecimal() else default


def _blank(mean, std):
    return std < 6 and (mean > 235 or mean < 16)


def _score_png(png: bytes):
    """(score, blank): sharp, contrasty images win; near-uniform frames are blank."""
    with Image.open(io.BytesIO(png)) as image:
        gray = image.convert("L").resize((96, 96), Image.Resampling.BILINEAR)
    stat = ImageStat.Stat(gray)
    mean, std = stat.mean[0], stat.stddev[0]
    edges = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0]
    return std + 2 * edges, _blank(mean, std)


def _base():
    base = (os.environ.get("IMAGE_BASE_URL") or DEFAULT_BASE).rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("IMAGE_BASE_URL 需要 HTTPS 服务地址")
    return base


def _key():
    key = os.environ.get("MODELSCOPE_API_KEY") or os.environ.get("IMAGE_API_KEY")
    if not key:
        raise ValueError("请配置 MODELSCOPE_API_KEY 或 IMAGE_API_KEY")
    return key


def _trace_model(model: str) -> str:
    """Only the configured model name is traced; arbitrary strings may carry private URLs."""
    configured = image_model_name()
    return model if model and model == configured else "custom"


def _model(requested):
    # No model name is baked into the code; IMAGE_MODEL must name a model this provider serves.
    model = requested or image_model_name()
    if not model:
        raise ValueError("请配置 IMAGE_MODEL")
    return model


def _call(client, method, url, **kwargs):
    """A transport failure leaves the task's fate unknown, so the caller must resume."""
    try:
        return _request(client, method, url, **kwargs)
    except httpx.HTTPError as exc:
        raise RuntimeError("网络结果不确定，请用相同运行目录恢复") from exc


def _failure(result):
    """Return a short server message, if the provider supplied one."""
    if not isinstance(result, dict):
        return ""
    errors = result.get("errors")
    if isinstance(errors, dict):
        message = errors.get("message")
        if isinstance(message, str) and message.strip():
            return "：" + message.strip()[:200]
        code = errors.get("code")
        if code not in (None, 0):
            return f"（code {code}）"
    message = result.get("message")
    if isinstance(message, str) and message.strip():
        return "：" + message.strip()[:200]
    return ""


def generate_image(prompt: str, reference: Path, target: Path, state_dir: Path,
                   *, client=None, poll_limit: int = POLL_LIMIT, poll_interval: float = POLL_INTERVAL,
                   model: str | None = None, additional_references=()) -> dict:
    """Write a verified PNG. Reusing a state directory resumes its saved tasks.

    IMAGE_CANDIDATES generations are compared and the sharpest non-blank one wins;
    a blank frame is resubmitted with a fresh seed up to IMAGE_BLANK_RETRIES times.
    """
    base = _base()
    model = _model(model)
    key = _key()
    candidates_wanted = _positive_env("IMAGE_CANDIDATES", 1)
    blank_retries = _nonneg_env("IMAGE_BLANK_RETRIES", 2)
    headers = {"Authorization": f"Bearer {key}", "X-ModelScope-Async-Mode": "true"}
    # The seed varies per submission, so the canonical identity excludes it.
    body = {"model": model, "prompt": prompt, "size": os.environ.get("IMAGE_SIZE") or "1024x1024",
            "negative_prompt": os.environ.get("IMAGE_NEGATIVE_PROMPT") or DEFAULT_NEGATIVE,
            "image_url": [_reference(p) for p in (reference, *additional_references)]}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    state_file = state_dir / "state.json"
    connection = nullcontext(client) if client is not None else httpx.Client(timeout=httpx.Timeout(600, connect=20))
    trace_model = _trace_model(model)
    with observation("modelscope.image", as_type="generation", model=trace_model,
                     metadata=_operation_metadata(state_dir, target), input={"image_count": len(body["image_url"])},
                     model_parameters={"image_size": body["size"], "n": candidates_wanted}), \
            locked(state_dir / "operation.lock"), connection as http:
        state = {"base": base, "model": model, "input_sha256": digest, "candidates": []}
        if state_file.exists():
            saved = json.loads(state_file.read_text(encoding="utf-8"))
            if saved.get("input_sha256") != digest or saved.get("base") != base:
                raise ValueError("原任务的输入已变更，请选择新的运行目录")
            cached = saved.get("output_sha256")
            if cached and target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == cached:
                annotate(metadata={"operation_mode": "cache", "operation_request_count": 0},
                         output={"status": "delivered"})
                return saved
            state = saved
            state.setdefault("candidates", [])

        def persist():
            write_json(state_file, {"provider": "modelscope", **state})

        def submit(seed):
            payload = dict(body, seed=seed)
            code, _, raw = _call(http, "POST", base + "/images/generations", headers=headers, json=payload)
            annotate(metadata={"http_status": code})
            try:
                result = json.loads(raw)
            except (ValueError, UnicodeError):
                result = {}
            if code != 200 or not isinstance(result, dict) or not result.get("task_id"):
                raise RuntimeError(f"ModelScope 提交失败 HTTP {code}{_failure(result)}")
            state["task_id"] = str(result["task_id"])
            state["status"] = "submitted"
            persist()

        def poll():
            task_id = state["task_id"]
            for attempt in range(poll_limit + 1):
                annotate(metadata={"operation_request_count": attempt + 1})
                code, _, raw = _call(http, "GET", f"{base}/tasks/{task_id}",
                                     headers={**headers, "X-ModelScope-Task-Type": "image_generation"})
                annotate(metadata={"http_status": code})
                try:
                    result = json.loads(raw)
                except (ValueError, UnicodeError):
                    result = {}
                if not isinstance(result, dict):
                    result = {}
                status = str(result.get("task_status") or "")
                state["status"] = status or str(code)
                persist()
                if code >= 400 or status == "FAILED":
                    state["status"] = "failed"
                    persist()
                    raise RuntimeError(f"ModelScope 出图失败（{status or f'HTTP {code}'}）{_failure(result)}")
                if status == "SUCCEED":
                    images = result.get("output_images")
                    if code != 200 or not isinstance(images, list) or not images or not isinstance(images[0], str):
                        raise RuntimeError(f"ModelScope HTTP {code}，未收到可领取的图片")
                    try:
                        return _result_png(http, {"url": images[0]})
                    except httpx.HTTPError as exc:
                        raise RuntimeError("网络结果不确定，请用相同运行目录恢复") from exc
                if attempt >= poll_limit:
                    raise RuntimeError("图片仍在生成，请用相同运行目录恢复")
                with timing_span("modelscope.poll_wait", retry_after=poll_interval):
                    time.sleep(poll_interval)
            raise RuntimeError("图片仍在生成，请用相同运行目录恢复")

        rng = random.SystemRandom()
        resumed = bool(state.get("task_id")) and state.get("status") not in ("failed", "delivered")
        if resumed:
            annotate(metadata={"operation_mode": "resume"})
        done = {entry["slot"] for entry in state["candidates"]}
        for slot in range(candidates_wanted):
            if slot in done:
                continue
            if not (resumed and state.get("task_id")):
                submit(rng.randrange(2 ** 31))
            else:
                resumed = False  # the saved in-flight task fills this slot first
            for blank_attempt in range(blank_retries + 1):
                png = poll()
                score, blank = _score_png(png)
                if not blank:
                    break
                annotate(metadata={"blank_frame": True, "blank_attempt": blank_attempt + 1})
                state["task_id"] = None
                if blank_attempt < blank_retries:
                    submit(rng.randrange(2 ** 31))
            state.pop("task_id", None)
            entry = {"slot": slot, "sha256": hashlib.sha256(png).hexdigest(),
                     "score": round(score, 3), "blank": blank}
            write_bytes(state_dir / f"candidate-{slot}.png", png)
            state["candidates"] = [e for e in state["candidates"] if e["slot"] != slot] + [entry]
            persist()
        usable = [e for e in state["candidates"] if not e["blank"]]
        if not usable:
            state["status"] = "failed"
            persist()
            raise RuntimeError("生成结果为空图，已重试仍未得到可用画面；可用 --photo-for 改用原始素材")
        best = max(usable, key=lambda e: e["score"])
        png = (state_dir / f"candidate-{best['slot']}.png").read_bytes()
        if hashlib.sha256(png).hexdigest() != best["sha256"]:
            raise ValueError("候选图与记录摘要不一致，请检查运行目录")
        write_bytes(target, png)
        state.update(output_sha256=best["sha256"], status="delivered")
        persist()
        annotate(output={"status": "delivered", "png_bytes": len(png), "candidates": len(state["candidates"]),
                         "chosen_slot": best["slot"]})
        return state
