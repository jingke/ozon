"""Select visual reviews: image-model audit slips, a vision LLM, or FLUX.2 repair passes."""

import os


BACKENDS = ("image", "vision", "cloudflare", "comfyui")


def backend() -> str:
    name = (os.environ.get("REVIEW_PROVIDER") or "image").strip().lower()
    if name not in BACKENDS:
        raise ValueError(f"未知复核后端 REVIEW_PROVIDER={name!r}；可用：{', '.join(BACKENDS)}")
    return name
