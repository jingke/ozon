"""Select how visual reviews are produced: image-model audit slips or a vision LLM."""

import os


BACKENDS = ("image", "vision")


def backend() -> str:
    name = (os.environ.get("REVIEW_PROVIDER") or "image").strip().lower()
    if name not in BACKENDS:
        raise ValueError(f"未知复核后端 REVIEW_PROVIDER={name!r}；可用：{', '.join(BACKENDS)}")
    return name
