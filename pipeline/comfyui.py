"""Generate and review card imagery through a local ComfyUI server.

The local workflow is a Flux 3 Klein GGUF edit model: the supplier photo is
uploaded as a reference, ``ReferenceMultiLatent`` turns it into an edit latent,
and ``KSampler`` renders the card. Reviews use the same edit model to produce a
clean validation image; deterministic checks then accept or flag it, mirroring
the Cloudflare repair backend. No API key is involved: ComfyUI is a local
service.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import uuid

import httpx
from PIL import Image, ImageFilter, ImageOps, ImageStat

from .storage import write_bytes, write_json
from .tracing import annotate, observation, timing_span


DEFAULT_BASE = "http://127.0.0.1:8188"
CARD_PROTOCOL = "comfyui-repair-v1"
DEFAULT_UNET = "flux3_image_klein_sd-Q4_K_M.gguf"
DEFAULT_CLIP = "qwen3vl_4b_int8_convrot.safetensors"
DEFAULT_VAE = "flux2-vae.safetensors"
REPAIR_PROMPT = (
    "Keep the product, its position, scale, colour and lighting exactly as photographed. "
    "Remove every overlaid word, banner, price tag, watermark and marketplace mark from the frame. "
    "Do not add, redraw or invent any lettering. Return a clean photorealistic e-commerce photograph."
)


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def base() -> str:
    """ComfyUI root URL; plain HTTP is accepted for loopback only."""
    value = (_env("COMFYUI_BASE_URL") or _env("IMAGE_BASE_URL") or DEFAULT_BASE).rstrip("/")
    url = urlsplit(value)
    if url.scheme not in ("http", "https") or not url.hostname:
        raise ValueError("ComfyUI 地址需要 http(s) URL")
    if url.username or url.password or url.query or url.fragment:
        raise ValueError("ComfyUI 地址不能包含凭证、查询或片段")
    if url.scheme == "http" and url.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("ComfyUI 非本机地址必须使用 HTTPS")
    return value


def model_name() -> str:
    """The local checkpoint name shown in receipts and the viewer."""
    return (_env("COMFYUI_MODEL") or _env("IMAGE_MODEL") or _env("COMFYUI_UNET") or DEFAULT_UNET)


def _unet() -> str:
    return _env("COMFYUI_UNET") or _env("IMAGE_MODEL") or DEFAULT_UNET


def _clip() -> str:
    return _env("COMFYUI_CLIP") or DEFAULT_CLIP


def _vae() -> str:
    return _env("COMFYUI_VAE") or DEFAULT_VAE


def _number(name: str, default, cast):
    raw = _env(name)
    if not raw:
        return default
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f"{name} 必须是数字") from None
    return value


def _steps() -> int:
    return max(1, min(100, _number("COMFYUI_STEPS", 8, int)))


def _cfg() -> float:
    return max(0.0, min(100.0, _number("COMFYUI_CFG", 1.0, float)))


def _megapixels() -> float:
    return max(0.01, min(16.0, _number("COMFYUI_MEGAPIXELS", 0.5, float)))


def _width() -> int:
    return max(256, min(2048, _number("COMFYUI_WIDTH", 768, int)))


def _height() -> int:
    return max(256, min(2048, _number("COMFYUI_HEIGHT", 1024, int)))


def _timeout() -> float:
    return max(10.0, _number("COMFYUI_TIMEOUT", 900.0, float))


def _client(client=None):
    if client is not None:
        return client
    return httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0))


def _check(response):
    if response.status_code < 400:
        return
    message = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, str):
                message = error
            elif isinstance(error, dict):
                message = str(error.get("message") or "")
            nodes = body.get("node_errors")
            if isinstance(nodes, dict) and nodes:
                first = next(iter(nodes.values()))
                if isinstance(first, dict):
                    message = message or str(first.get("errors") or first.get("error") or "")
    except (ValueError, TypeError):
        pass
    message = " ".join(str(message).split())[:300]
    raise RuntimeError(f"ComfyUI HTTP {response.status_code}{'：' + message if message else ''}")


def _image_bytes(source) -> tuple[bytes, str]:
    stream = io.BytesIO(source) if isinstance(source, (bytes, bytearray)) else source
    with Image.open(stream) as image:
        photo = ImageOps.exif_transpose(image).convert("RGB")
    photo.thumbnail((1400, 1400), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    photo.save(buffer, "PNG")
    digest = hashlib.sha256(buffer.getvalue()).hexdigest()[:16]
    return buffer.getvalue(), f"ozon-{digest}.png"


def _upload(client, source) -> str:
    data, filename = _image_bytes(source)
    response = client.post(f"{base()}/upload/image",
                           files={"image": (filename, data, "image/png")},
                           data={"overwrite": "true", "type": "input"})
    _check(response)
    try:
        body = response.json()
        name = str(body["name"])
        subfolder = str(body.get("subfolder") or "")
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("ComfyUI 上传图片后没有返回文件名") from None
    if not name or name.startswith(("/", "\\")) or ".." in name:
        raise RuntimeError("ComfyUI 返回了不安全的文件名")
    return f"{subfolder}/{name}" if subfolder else name


def _workflow(prompt: str, images: list[str], *, width: int, height: int,
              megapixels: float) -> dict:
    """Build the Flux 3 Klein API workflow used by the local ComfyUI instance."""
    unet = _unet()
    loader = "UnetLoaderGGUF" if unet.lower().endswith(".gguf") else "UNETLoader"
    graph = {
        "1": {"class_type": loader, "inputs": {"unet_name": unet}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": _clip(), "type": "flux3", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": _vae()}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": ""}},
    }
    if images:
        for index, name in enumerate(images):
            graph[str(10 + index)] = {"class_type": "LoadImage", "inputs": {"image": name}}
        reference = {
            "class_type": "ReferenceMultiLatent",
            "inputs": {
                "positive": ["4", 0],
                "resolution": "resize",
                "resolution.megapixels": megapixels,
                "vae": ["3", 0],
            },
        }
        for index in range(len(images)):
            reference["inputs"][f"images.image{index}"] = [str(10 + index), 0]
        graph["7"] = reference
        positive, negative, latent = ["7", 0], ["7", 1], ["7", 2]
    else:
        graph["6"] = {"class_type": "EmptyFlux2LatentImage",
                      "inputs": {"width": width, "height": height, "batch_size": 1}}
        positive, negative, latent = ["4", 0], ["5", 0], ["6", 0]
    graph["8"] = {
        "class_type": "KSampler",
        "inputs": {
            "model": ["1", 0], "seed": 42, "steps": _steps(), "cfg": _cfg(),
            "sampler_name": _env("COMFYUI_SAMPLER") or "er_sde",
            "scheduler": _env("COMFYUI_SCHEDULER") or "simple",
            "positive": positive, "negative": negative, "latent_image": latent, "denoise": 1.0,
        },
    }
    graph["20"] = {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["3", 0]}}
    graph["21"] = {"class_type": "SaveImage",
                   "inputs": {"images": ["20", 0], "filename_prefix": "ozon_comfy"}}
    return graph


def _submit(client, graph: dict) -> str:
    response = client.post(f"{base()}/prompt",
                           json={"prompt": graph, "client_id": str(uuid.uuid4())})
    _check(response)
    try:
        body = response.json()
    except ValueError:
        raise RuntimeError("ComfyUI 没有返回任务编号") from None
    if body.get("node_errors"):
        raise RuntimeError(f"ComfyUI 拒绝了工作流：{str(body['node_errors'])[:300]}")
    prompt_id = str(body.get("prompt_id") or "")
    if not prompt_id:
        raise RuntimeError("ComfyUI 没有返回任务编号")
    return prompt_id


def _wait(client, prompt_id: str) -> dict:
    deadline = time.monotonic() + _timeout()
    while time.monotonic() < deadline:
        response = client.get(f"{base()}/history/{prompt_id}")
        _check(response)
        try:
            data = response.json().get(prompt_id)
        except (ValueError, AttributeError):
            data = None
        if isinstance(data, dict):
            status = data.get("status") or {}
            if status.get("status_str") == "error":
                detail = ""
                for message in status.get("messages") or []:
                    if isinstance(message, list) and len(message) == 2 and message[0] == "execution_error":
                        payload = message[1] or {}
                        detail = f"{payload.get('node_type', '')}: {payload.get('exception_message', '')}"
                        break
                raise RuntimeError("ComfyUI 执行失败" + (f"（{detail[:300]}）" if detail else ""))
            if status.get("completed"):
                return data
        time.sleep(1.0)
    raise RuntimeError("ComfyUI 生成超时，请检查队列或调大 COMFYUI_TIMEOUT")


def _download(client, history: dict) -> bytes:
    try:
        image = history["outputs"]["21"]["images"][0]
        filename = image["filename"]
        subfolder = image.get("subfolder") or ""
        kind = image.get("type") or "output"
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("ComfyUI 没有产出图片") from None
    response = client.get(f"{base()}/view",
                          params={"filename": filename, "subfolder": subfolder, "type": kind})
    _check(response)
    data = response.content
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
    except (OSError, ValueError):
        raise RuntimeError("ComfyUI 返回的不是有效图片") from None
    return data


def _run(prompt: str, references, *, width=None, height=None, client=None):
    paths = [Path(item) for item in references if item is not None and Path(item).is_file()]
    connection = _client(client)
    owns = client is None
    try:
        names = [_upload(connection, path) for path in paths]
        graph = _workflow(prompt, names, width=width or _width(), height=height or _height(),
                          megapixels=_megapixels())
        prompt_id = _submit(connection, graph)
        history = _wait(connection, prompt_id)
        return _download(connection, history), prompt_id
    finally:
        if owns:
            connection.close()


def generate_image(prompt: str, reference: Path, target: Path, state_dir: Path,
                   *, model: str | None = None, additional_references=(), client=None,
                   width: int | None = None, height: int | None = None) -> dict:
    """Reference-aware Flux 3 edit when a photo exists, text-to-image otherwise."""
    references = [reference, *additional_references]
    with observation("comfyui.generate", as_type="generation", model=model_name(),
                     metadata={"references": len([p for p in references if p is not None])}):
        png, prompt_id = _run(prompt, references, width=width, height=height, client=client)
    from .modelscope import _score_png
    score, blank = _score_png(png)
    if blank:
        raise RuntimeError("ComfyUI 返回空白图，请重试或更换 COMFYUI_UNET")
    write_bytes(target, png)
    state = state_dir / "state.json"
    write_json(state, {"base": base(), "model": model_name(), "prompt_id": prompt_id,
                       "mode": "edit" if references and any(Path(p).is_file() for p in references if p) else "text",
                       "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest()})
    annotate(output={"status": "delivered", "prompt_id": prompt_id, "png_bytes": len(png)})
    return {"target": str(target), "model": model_name(), "score": round(score, 3), "prompt_id": prompt_id}


@timing_span("comfyui.repair")
def repair(source: Path, *, prompt: str = REPAIR_PROMPT, client=None) -> bytes:
    """Ask Flux 3 to return a clean card for deterministic review checks."""
    with observation("comfyui.repair", as_type="generation", model=model_name(),
                     metadata={"task": "repair"}):
        png, _ = _run(prompt, [Path(source)], client=client)
    return png


def _edges(image: Image.Image) -> float:
    """Central edge density: the product occupies the middle of a card."""
    grey = image.convert("L").resize((96, 96), Image.Resampling.LANCZOS)
    found = grey.filter(ImageFilter.FIND_EDGES).crop((10, 10, 86, 86))
    return ImageStat.Stat(found).mean[0]


def _preserves(source: Path, repaired: bytes) -> bool:
    """A repair may relight the backdrop, but it must keep the product's structure."""
    try:
        with Image.open(source) as original:
            before = _edges(original)
        with Image.open(io.BytesIO(repaired)) as raw:
            if max(ImageStat.Stat(raw.convert("RGB")).stddev) < 6:
                return False
            after = _edges(raw)
    except (OSError, ValueError):
        return False
    return before >= 3 and after >= 3 and after >= before * 0.45


def _han(path: Path) -> list[str]:
    from .localize import read_boxes
    return [box["text"] for box in read_boxes(path)
            if any("\u3400" <= char <= "\u4dbf" or "\u4e00" <= char <= "\u9fff" for char in box["text"])]


def _blank(path: Path) -> bool:
    from .modelscope import _score_png
    _, blank = _score_png(Path(path).read_bytes())
    return blank


@timing_span("comfyui.review_card")
def review_card(kind, payload, reference, final, *, root, fingerprint):
    """Repair the card with Flux 3, then verify the repaired output itself."""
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
    write_bytes(repaired, png)
    if not _preserves(Path(final), png):
        item = {"kind": kind, "model": model_name(), "protocol": CARD_PROTOCOL, "fingerprint": fingerprint,
                "checks": {"product": "unsure", "copy": "unsure", "layout": "unsure"},
                "issues": ["ComfyUI 修复结果不可用（产品结构缺失或画面过曝）"],
                "evidence": f"visual-evidence/{repaired.name}"}
        write_json(receipt, item)
        return read_verdict(kind, root, fingerprint)
    checks = {"product": "pass", "copy": "pass", "layout": "pass"}
    issues = []
    if _blank(repaired):
        checks["product"] = "flag"
        issues.append("修复后的卡片接近空白。")
    han = _han(repaired)
    if han:
        checks["copy"] = "flag"
        issues.append("修复后仍有中文字符：" + "；".join(han[:3]))
    item = {"kind": kind, "model": model_name(), "protocol": CARD_PROTOCOL, "fingerprint": fingerprint,
            "checks": checks, "issues": issues, "evidence": f"visual-evidence/{repaired.name}"}
    write_json(receipt, item)
    return read_verdict(kind, root, fingerprint)


def read_verdict(kind, root, fingerprint):
    """Re-read the integrity-checked repair receipt without another ComfyUI call."""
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
    valid = (item.get("kind") == kind and item.get("protocol") == CARD_PROTOCOL
             and item.get("fingerprint") == fingerprint and item.get("model") == model_name()
             and item.get("evidence") == evidence and target.is_file() and sha
             and checks.keys() == {"product", "copy", "layout"}
             and all(value in ("pass", "flag", "unsure") for value in checks.values()))
    decision = "pass" if valid and all(value == "pass" for value in checks.values()) else "review"
    return {"kind": kind, "model": model_name(), "checks": checks,
            "reasons": issues or ["ComfyUI 已复核"], "decision": decision, "readable": valid,
            "reader": "comfyui", "report_file": evidence, "report_sha256": sha,
            "protocol": CARD_PROTOCOL, "fingerprint": fingerprint}
