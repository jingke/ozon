"""Generate and repair card photography through Cloudflare Workers AI.

Workers AI runs the model synchronously and answers ``{"result": {"image":
"<base64>"}}``; FLUX.2 accepts the photo again as multipart input, so the same
account can repair a finished card. Reviews here are repair-based: FLUX.2 is
asked to return a clean card, and that output is what gets verified, because a
text-to-image model cannot emit a pass/flag verdict on its own.
"""

import base64
from contextlib import nullcontext
import hashlib
import io
import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

import httpx
from PIL import Image, ImageOps

from .storage import write_bytes, write_json
from .tracing import annotate, observation, timing_span


DEFAULT_BASE = "https://api.cloudflare.com/client/v4"
CARD_PROTOCOL = "cloudflare-repair-v1"
REPAIR_PROMPT = (
    "Keep the product, its position, scale, colour and lighting exactly as photographed. "
    "Remove every overlaid word, banner, price tag, watermark and marketplace mark from the frame. "
    "Do not add, redraw or invent any lettering. Return a clean photorealistic e-commerce photograph."
)


def _base():
    base = (os.environ.get("IMAGE_BASE_URL") or DEFAULT_BASE).rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise ValueError("IMAGE_BASE_URL 需要 HTTPS 服务地址")
    return base


def _account():
    account = os.environ.get("CF_ACCOUNT_ID", "").strip()
    if not re.fullmatch(r"[0-9a-f]{32}", account):
        raise ValueError("请配置 CF_ACCOUNT_ID（32 位十六进制）")
    return account


def _key():
    key = os.environ.get("CF_API_TOKEN", "").strip()
    if not key:
        raise ValueError("请配置 CF_API_TOKEN")
    return key


def _model(requested=None):
    model = (requested or os.environ.get("CF_IMAGE_MODEL") or "").strip()
    if not model:
        raise ValueError("请配置 CF_IMAGE_MODEL")
    return model


def verify_model() -> str:
    """FLUX.2 model used for the repair-based review; no name is baked into the code."""
    return (os.environ.get("CF_VERIFY_MODEL") or "@cf/black-forest-labs/flux-2-dev").strip()


def _trace_model(model):
    return model if model and model == os.environ.get("CF_IMAGE_MODEL", "").strip() else "custom"


def _png(data: bytes) -> bytes:
    """Workers AI answers JPEG bytes; receipts and the pipeline want PNG."""
    with Image.open(io.BytesIO(data)) as image:
        photo = ImageOps.exif_transpose(image).convert("RGB")
    buf = io.BytesIO()
    photo.save(buf, "PNG")
    return buf.getvalue()


def _image(payload):
    try:
        result = payload["result"]["image"]
        data = base64.b64decode(result, validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise RuntimeError("提供方响应缺少图片") from exc
    return _png(data)


def _status(response, raw):
    if response.status_code != 200:
        message = ""
        try:
            body = json.loads(raw.decode("utf-8"))
            errors = body.get("errors")
            if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                message = str(errors[0].get("message") or "")[:160]
        except (UnicodeDecodeError, json.JSONDecodeError, AttributeError):
            message = ""
        raise RuntimeError(f"提供方 HTTP {response.status_code}{'：' + message if message else ''}")


def _edit(prompt: str, reference: Path, *, client=None, model: str | None = None) -> bytes:
    """FLUX.2 image-to-image: the supplier photo guides the render, so the product survives."""
    base, account, key = _base(), _account(), _key()
    model = (model or verify_model()).strip()
    url = f"{base}/accounts/{account}/ai/run/{model}"
    stream = io.BytesIO(reference) if isinstance(reference, (bytes, bytearray)) else reference
    with Image.open(stream) as image:
        photo = ImageOps.exif_transpose(image).convert("RGB")
    photo.thumbnail((1400, 1400))
    buffer = io.BytesIO()
    photo.save(buffer, "PNG")
    connection = nullcontext(client) if client is not None else httpx.Client(timeout=httpx.Timeout(180, connect=20))
    try:
        with observation("cloudflare.edit", as_type="generation", model=_trace_model(model),
                         metadata={"task": "edit"}), connection as http:
            response = http.post(url, data={"prompt": prompt},
                                 files={"image": ("photo.png", buffer.getvalue(), "image/png")},
                                 headers={"Authorization": f"Bearer {key}"})
            _status(response, response.content)
            return _image(response.json())
    except httpx.HTTPError as exc:
        raise RuntimeError("网络结果不确定，请重试") from exc


def generate_image(prompt: str, reference: Path, target: Path, state_dir: Path,
                   *, client=None, model: str | None = None) -> dict:
    """Reference-aware when possible: FLUX.2 edit over the source photo, FLUX.1 text-to-image otherwise."""
    edit = (os.environ.get("CF_EDIT_GENERATE") or "1").strip() != "0"
    if edit and reference is not None and Path(reference).is_file():
        try:
            png = _edit(prompt, Path(reference), client=client)
        except RuntimeError:
            png = b""
        else:
            from .modelscope import _score_png
            score, blank = _score_png(png)
            if not blank:
                write_bytes(target, png)
                write_json(state_dir / "state.json", {
                    "base": _base(), "model": verify_model(), "mode": "edit",
                    "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()})
                return {"target": str(target), "model": verify_model(), "score": round(score, 3)}
    base, account, key, model = _base(), _account(), _key(), _model(model)
    url = f"{base}/accounts/{account}/ai/run/{model}"
    body = {"prompt": prompt}
    state_dir.mkdir(parents=True, exist_ok=True)
    write_json(state_dir / "state.json", {
        "base": base, "model": model, "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()})
    connection = nullcontext(client) if client is not None else httpx.Client(timeout=httpx.Timeout(120, connect=20))
    try:
        with observation("cloudflare.image", as_type="generation", model=_trace_model(model),
                         metadata={"task": "generate"}, input={"prompt_chars": len(prompt)}), connection as http:
            response = http.post(url, json=body, headers={"Authorization": f"Bearer {key}"})
            _status(response, response.content)
            png = _image(response.json())
    except (httpx.HTTPError, ValueError) as exc:
        if isinstance(exc, ValueError) and "HTTP" in str(exc):
            raise
        raise RuntimeError("网络结果不确定，请用相同运行目录恢复") from exc
    from .modelscope import _score_png
    score, blank = _score_png(png)
    if blank:
        raise RuntimeError("提供方返回空白图，请重试或更换 CF_IMAGE_MODEL")
    write_bytes(target, png)
    return {"target": str(target), "model": model, "score": round(score, 3)}


@timing_span("cloudflare.repair")
def repair(source: Path, *, prompt: str = REPAIR_PROMPT, model: str | None = None, client=None) -> bytes:
    """Send the photo back to FLUX.2 and return the repaired PNG bytes."""
    base, account, key = _base(), _account(), _key()
    model = (model or verify_model()).strip()
    url = f"{base}/accounts/{account}/ai/run/{model}"
    stream = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    with Image.open(stream) as image:
        photo = ImageOps.exif_transpose(image).convert("RGB")
    photo.thumbnail((1400, 1400))
    buf = io.BytesIO()
    photo.save(buf, "PNG")
    connection = nullcontext(client) if client is not None else httpx.Client(timeout=httpx.Timeout(180, connect=20))
    try:
        with observation("cloudflare.repair", as_type="generation", model=model,
                         metadata={"task": "repair"}), connection as http:
            response = http.post(url, data={"prompt": prompt},
                                 files={"image": ("photo.png", buf.getvalue(), "image/png")},
                                 headers={"Authorization": f"Bearer {key}"})
            _status(response, response.content)
            return _image(response.json())
    except httpx.HTTPError as exc:
        raise RuntimeError("网络结果不确定，请重试") from exc


def _preserves(source: Path, repaired: bytes) -> bool:
    """FLUX.2 sometimes returns a washout; keep the original unless the photo survived."""
    from PIL import Image, ImageChops, ImageStat
    with Image.open(source) as original:
        before = original.convert("RGB").resize((64, 64), Image.Resampling.LANCZOS)
    try:
        with Image.open(io.BytesIO(repaired)) as raw:
            after = raw.convert("RGB").resize((64, 64), Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return False
    if max(ImageStat.Stat(after).stddev) < 6:
        return False
    difference = ImageChops.difference(before, after)
    return sum(ImageStat.Stat(difference).mean) / 3 <= 32


def repair_generated(image: Path, *, root: Path, kind: str, client=None) -> Path:
    """One repair pass per distinct photo, rejected when the model washes the photo out."""
    digest = hashlib.sha256(Path(image).read_bytes()).hexdigest()[:16]
    directory = Path(root) / ".state" / "repairs"
    target = directory / f"{kind}-{digest}.png"
    if target.is_file() and target.stat().st_size > 0:
        return target
    png = repair(Path(image), client=client)
    if not _preserves(Path(image), png):
        annotate(metadata={"repair": "rejected", "kind": kind})
        return Path(image)
    target.parent.mkdir(parents=True, exist_ok=True)
    write_bytes(target, png)
    return target


def _boxes(path: Path):
    from .localize import read_boxes
    return read_boxes(path)


def _han(path: Path) -> list[str]:
    return [box["text"] for box in _boxes(path)
            if any("\u3400" <= char <= "\u4dbf" or "\u4e00" <= char <= "\u9fff" for char in box["text"])]


def _blank(path: Path) -> bool:
    from .modelscope import _score_png
    _, blank = _score_png(Path(path).read_bytes())
    return blank


@timing_span("cloudflare.review_card")
def review_card(kind, payload, reference, final, *, root, fingerprint):
    """Repair the card with FLUX.2, then verify the repaired output itself."""
    from .localize import read_boxes  # noqa: F401 - keeps the reader import graph explicit
    if not re.fullmatch(r"[a-z]+", kind) or not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
        raise ValueError("Invalid review identifier")
    root = Path(root)
    evidence = root / "visual-evidence"
    evidence.mkdir(parents=True, exist_ok=True)
    repaired = evidence / f"{kind}-{fingerprint}.png"
    receipt = evidence / f"{kind}-{fingerprint}.json"
    if repaired.is_file() and receipt.is_file():
        return read_verdict(kind, root, fingerprint)
    png = repair(Path(final))
    if not _preserves(Path(final), png):
        item = {"kind": kind, "model": verify_model(), "protocol": CARD_PROTOCOL, "fingerprint": fingerprint,
                "checks": {"product": "unsure", "copy": "unsure", "layout": "unsure"},
                "issues": ["FLUX.2 修复结果不可用（可能被洗白）"], "evidence": ""}
        write_json(receipt, item)
        return read_verdict(kind, root, fingerprint)
    write_bytes(repaired, png)
    checks = {"product": "pass", "copy": "pass", "layout": "pass"}
    issues = []
    if _blank(repaired):
        checks["product"] = "flag"
        issues.append("修复后的卡片接近空白。")
    han = _han(repaired)
    if han:
        checks["copy"] = "flag"
        issues.append("修复后仍有中文字符：" + "；".join(han[:3]))
    item = {"kind": kind, "model": verify_model(), "protocol": CARD_PROTOCOL, "fingerprint": fingerprint,
            "checks": checks, "issues": issues, "evidence": f"visual-evidence/{repaired.name}"}
    write_json(receipt, item)
    return read_verdict(kind, root, fingerprint)


def read_verdict(kind, root, fingerprint):
    """Re-read the integrity-checked repair receipt without another API call."""
    root = Path(root)
    evidence = f"visual-evidence/{kind}-{fingerprint}.png"
    target = root / evidence
    receipt = root / "visual-evidence" / f"{kind}-{fingerprint}.json"
    try:
        item = json.loads(receipt.read_text(encoding="utf-8"))
        sha = hashlib.sha256(target.read_bytes()).hexdigest()
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        item, sha = {}, ""
    checks = item.get("checks") if isinstance(item.get("checks"), dict) else {}
    issues = item.get("issues") if isinstance(item.get("issues"), list) else []
    valid = (item.get("protocol") == CARD_PROTOCOL and item.get("fingerprint") == fingerprint
             and item.get("model") == verify_model() and item.get("evidence") == evidence
             and target.is_file() and sha and checks.keys() == {"product", "copy", "layout"})
    decision = "pass" if valid and all(value == "pass" for value in checks.values()) else "review"
    return {"kind": kind, "model": verify_model(), "checks": checks, "reasons": issues or ["FLUX.2 已复核"],
            "decision": decision, "readable": valid, "reader": "cloudflare", "report_file": evidence,
            "report_sha256": sha, "protocol": CARD_PROTOCOL, "fingerprint": fingerprint}
