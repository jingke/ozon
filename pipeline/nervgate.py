"""Submit one reference-image generation and recover it by the original operation ID."""

import base64
from contextlib import nullcontext
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import quote, urljoin, urlsplit, urlunsplit
import uuid

import httpx
from PIL import Image, ImageOps

from .storage import locked, write_bytes, write_json
from .tracing import annotate, observation, timing_annotate, timing_span


DEFAULT_BASE = "https://www.nervgate.com/v1"
DEFAULT_MODEL = "GPT-Image-2.5-Flare"
MAX_RESPONSE = 72 * 1024 * 1024


@timing_span("nervgate.reference_encode")
def _reference(path: Path) -> str:
    with Image.open(path) as original:
        photo = ImageOps.exif_transpose(original).convert("RGB")
        photo.thumbnail((1600, 1600))
        buf = io.BytesIO()
        photo.save(buf, "JPEG", quality=92)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


@timing_span("nervgate.http")
def _request(client, method, url, **kwargs):
    timing_annotate(metadata={"http_method": method})
    with client.stream(method, url, follow_redirects=False, **kwargs) as resp:
        raw = bytearray()
        for part in resp.iter_bytes():
            if len(raw) + len(part) > MAX_RESPONSE:
                raise RuntimeError("响应超过大小上限，请核对原操作")
            raw.extend(part)
        timing_annotate(metadata={"http_status": resp.status_code})
        return resp.status_code, resp.headers, bytes(raw)


def _poll_url(base, headers, body, fallback):
    proposed = headers.get("X-Nerv-Image-Poll-Url") or body.get("poll_url")
    receipt = headers.get("X-Nerv-Image-Receipt") or body.get("receipt_id")
    if not proposed and isinstance(receipt, str) and re.fullmatch(r"[\w-]+", receipt):
        proposed = base + "/images/results/" + quote(receipt, safe="")
    expected = urlsplit(base)
    if isinstance(proposed, str):
        target = urlsplit(urljoin(base + "/", proposed))
        prefix = re.escape(expected.path.rstrip("/"))
        if (target.scheme == expected.scheme and target.netloc == expected.netloc
                and re.fullmatch(prefix + r"/images/(requests|results)/[\w-]+", target.path)):
            return urlunsplit((target.scheme, target.netloc, target.path, "response_format=b64_json", ""))
    return fallback


@timing_span("nervgate.result_download_convert")
def _result_png(client, item):
    if not isinstance(item, dict):
        raise RuntimeError("领取结果格式错误")
    if item.get("b64_json"):
        try:
            data = base64.b64decode(item["b64_json"], validate=True)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("图片 Base64 解码失败") from exc
    else:
        url = item.get("url")
        if not isinstance(url, str):
            raise RuntimeError("响应缺少图片")
        p = urlsplit(url)
        host = p.hostname or ""
        if p.scheme != "https" or "." not in host or host.endswith((".localhost", ".local")) or p.username or p.password:
            raise RuntimeError("图片下载地址无效")
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            addr = None
        if addr and not addr.is_global:
            raise RuntimeError("图片下载地址无效")
        code, _, data = _request(client, "GET", url)
        annotate(metadata={"download_http_status": code})
        if code != 200:
            raise RuntimeError(f"图片下载 HTTP {code}，请恢复原操作")
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as im:
            if im.width * im.height > 32_000_000:
                raise RuntimeError("返回图片像素超限")
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "PNG")
            return buf.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise RuntimeError("返回的数据无法解码为有效图片") from exc


def _operation_metadata(state_dir: Path, target: Path) -> dict:
    folder = state_dir.parent.name
    purpose = {"operations": "render", "review-operations": "final_review",
               "source-review-operations": "source_verification"}.get(folder, "image")
    metadata = {"purpose": purpose}
    if (state_dir.name in {"hero", "detail", "benefit", "function", "dimensions", "scene"}
            or re.fullmatch(r"[a-f0-9]{64}", state_dir.name)):
        metadata["operation_key"] = f"{purpose}:{state_dir.name}"
    if purpose in {"render", "final_review"}:
        # Only fixed card labels may leave the process. Both paths can contain private identifiers.
        kind = state_dir.name if purpose == "render" else target.name.partition("-")[0]
        if kind in {"hero", "detail", "benefit", "function", "dimensions", "scene"}:
            metadata["card_kind"] = kind
    return metadata


def generate_image(prompt: str, reference: Path, target: Path, state_dir: Path,
                   *, client=None, poll_limit: int = 8, model: str | None = None,
                   additional_references=()) -> dict:
    """Writes a verified PNG. Reusing a state directory can only recover its original task."""
    base = (os.environ.get("IMAGE_BASE_URL") or DEFAULT_BASE).rstrip("/")
    model = model or os.environ.get("IMAGE_MODEL") or DEFAULT_MODEL
    key = os.environ.get("IMAGE_API_KEY")
    if not key:
        raise ValueError("请配置 IMAGE_API_KEY")
    if urlsplit(base).scheme != "https" or not urlsplit(base).hostname or urlsplit(base).username or urlsplit(base).password:
        raise ValueError("IMAGE_BASE_URL 需要 HTTPS 服务地址")
    body = {"model": model, "prompt": prompt, "n": 1, "image_size": "1K",
            "aspect_ratio": "1:1", "response_format": "b64_json",
            "image": [_reference(p) for p in (reference, *additional_references)]}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    state_file = state_dir / "state.json"
    headers = {"Authorization": f"Bearer {key}"}
    connection = nullcontext(client) if client is not None else httpx.Client(timeout=httpx.Timeout(600, connect=20))
    trace_model = DEFAULT_MODEL if model.casefold() == DEFAULT_MODEL.casefold() else "custom"
    with observation("nervgate.image", as_type="generation", model=trace_model,
                     metadata=_operation_metadata(state_dir, target), input={"image_count": len(body["image"])},
                     model_parameters={"image_size": body["image_size"], "aspect_ratio": body["aspect_ratio"], "n": 1}), \
            locked(state_dir / "operation.lock"), connection as http:
        if state_file.exists():
            state = json.loads(state_file.read_text(encoding="utf-8"))
            if state["input_sha256"] != digest or state["base"] != base:
                raise ValueError("原任务的输入已变更，请选择新的运行目录")
            cached = state.get("output_sha256")
            if cached and target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == cached:
                annotate(metadata={"operation_mode": "cache", "operation_request_count": 0}, output={"status": "delivered"})
                return state
            if state.get("status") == "failed" and state.get("billing_status") == "released":
                annotate(metadata={"operation_mode": "cache", "operation_request_count": 0}, output={"status": "failed"})
                raise RuntimeError("原任务已失败且预占已释放，已结束查询")
            method = "GET"
        else:
            operation = "image-" + str(uuid.uuid4())
            recovery = hashlib.sha256(operation.encode()).hexdigest()
            state = {"operation": operation, "base": base, "model": model, "input_sha256": digest,
                     "poll_url": f"{base}/images/requests/nerv-idem-{recovery}?response_format=b64_json"}
            write_json(state_file, state)
            method = "POST"
        annotate(metadata={"operation_mode": "submit" if method == "POST" else "resume"})
        for attempt in range(poll_limit + 1):
            # Count attempts to submit or query the operation, including a transport timeout.
            annotate(metadata={"operation_request_count": attempt + 1})
            try:
                if method == "POST":
                    code, response_headers, raw = _request(http, "POST", base + "/images/generations",
                        headers={**headers, "Idempotency-Key": state["operation"]}, json=body)
                else:
                    code, response_headers, raw = _request(http, "GET", state["poll_url"], headers=headers)
                annotate(metadata={"http_status": code})
                try:
                    result = json.loads(raw)
                except (ValueError, UnicodeError):
                    result = {}
                if not isinstance(result, dict):
                    result = {}
                state["poll_url"] = _poll_url(base, response_headers, result, state["poll_url"])
                state["http_status"] = code
                status = str(result.get("status", ""))
                state["status"] = status or str(code)
                if response_headers.get("X-Request-Id"):
                    state["server_request_id"] = response_headers["X-Request-Id"][:256]
                if result.get("billing_status"):
                    state["billing_status"] = str(result["billing_status"])[:64]
                write_json(state_file, state)
                if code >= 400 or status in {"failed", "needs_review"} or result.get("needs_review") or result.get("error"):
                    raise RuntimeError(f"NervGate HTTP {code}（{status or '未交付'}），已保留原操作")
                if code == 202 or status == "processing":
                    if attempt >= poll_limit:
                        raise RuntimeError("图片仍在生成，请用相同运行目录恢复")
                    retry = response_headers.get("Retry-After") or "10"
                    if retry.isdecimal() and int(retry) > 60:
                        raise RuntimeError(f"图片仍在生成，请在 {retry} 秒后恢复原操作")
                    delay = int(retry) if retry.isdecimal() else 10
                    with timing_span("nervgate.poll_wait", retry_after=delay):
                        time.sleep(delay)
                    method = "GET"
                    continue
                items = result.get("data")
                if status not in ("", "success", "succeeded", "completed"):
                    raise RuntimeError(f"NervGate 返回未知状态 {status!r}，请核对原操作")
                if code != 200 or not isinstance(items, list) or not items:
                    raise RuntimeError(f"NervGate HTTP {code}，未收到可领取的图片")
                png = _result_png(http, items[0])
                write_bytes(target, png)
                state.update(output_sha256=hashlib.sha256(png).hexdigest(), status="delivered")
                write_json(state_file, state)
                annotate(output={"status": "delivered", "png_bytes": len(png)})
                return state
            except httpx.HTTPError as exc:
                raise RuntimeError("网络结果不确定，请用相同运行目录查询原操作") from exc
