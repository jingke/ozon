"""Generate one image through Pollinations' free anonymous text-to-image tier.

The anonymous tier only renders from a prompt: reference images are rejected
with HTTP 403, so this provider cannot back up the pipeline's reference-guided
edits and refuses them explicitly rather than silently dropping the reference.
"""

from contextlib import nullcontext
import hashlib
import os
from pathlib import Path
from urllib.parse import quote

import httpx

from .nervgate import _result_png
from .imagegen import model_name as image_model_name
from .storage import write_bytes


DEFAULT_BASE = "https://image.pollinations.ai"


def generate_image(prompt: str, reference: Path | None, target: Path, state_dir: Path,
                   *, client=None, model: str | None = None,
                   width: int = 1024, height: int = 1024) -> dict:
    """Write a PNG from a prompt. Reference-guided generation is unavailable."""
    if reference is not None:
        raise ValueError("Pollinations 免费档不支持参考图生成；图生图请设置 IMAGE_PROVIDER=modelscope")
    base = (os.environ.get("IMAGE_BASE_URL") or DEFAULT_BASE).rstrip("/")
    if not base.startswith("https://"):
        raise ValueError("IMAGE_BASE_URL 需要 HTTPS 服务地址")
    chosen = model or image_model_name()
    if not chosen:
        raise ValueError("请配置 IMAGE_MODEL")
    url = (f"{base}/prompt/{quote(prompt, safe='')}"
           f"?model={quote(chosen, safe='')}&width={width}&height={height}&nologo=true")
    connection = nullcontext(client) if client is not None else httpx.Client(timeout=httpx.Timeout(120, connect=20))
    with connection as http:
        png = _result_png(http, {"url": url})
        write_bytes(target, png)
    return {"provider": "pollinations", "model": chosen, "status": "delivered",
            "output_sha256": hashlib.sha256(png).hexdigest()}
