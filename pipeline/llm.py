"""推理/视觉模型客户端封装。

当前接入 Kimi（OpenAI Chat Completions 兼容），通过环境变量配置：
  REASONING_BASE_URL / REASONING_API_KEY / REASONING_MODEL

k3 系列为 reasoning-only 模型，max_tokens 需覆盖思考开销，
否则 content 可能为空（finish_reason=length）。
"""

from __future__ import annotations

import base64
import mimetypes
import os
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

DEFAULT_MAX_TOKENS = 8192


def _client() -> OpenAI:
    return OpenAI(
        base_url=os.environ["REASONING_BASE_URL"],
        api_key=os.environ["REASONING_API_KEY"],
        timeout=180.0,
        max_retries=1,
    )


def _model() -> str:
    return os.environ.get("REASONING_MODEL", "k3")


def _image_part(image: str | Path) -> dict:
    """本地路径转 base64 data URI；http(s) URL 原样传入。"""
    s = str(image)
    if s.startswith("http://") or s.startswith("https://"):
        return {"type": "image_url", "image_url": {"url": s}}
    path = Path(s)
    mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
    b64 = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}


def chat(
    prompt: str,
    *,
    images: list[str | Path] | None = None,
    system: str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float | None = None,
) -> str:
    """单轮对话；传 images 即走多模态。返回 assistant content。"""
    if images:
        content: list[dict] = [{"type": "text", "text": prompt}]
        content.extend(_image_part(img) for img in images)
        user_msg: dict = {"role": "user", "content": content}
    else:
        user_msg = {"role": "user", "content": prompt}

    messages = ([{"role": "system", "content": system}] if system else []) + [user_msg]
    kwargs: dict = {"model": _model(), "messages": messages, "max_tokens": max_tokens}
    if temperature is not None:
        kwargs["temperature"] = temperature

    resp = _client().chat.completions.create(**kwargs)
    choice = resp.choices[0]
    text = choice.message.content or ""
    if not text.strip():
        raise RuntimeError(
            f"模型返回空内容 (finish_reason={choice.finish_reason}); "
            "reasoning 模型可能耗尽了 max_tokens，请调大后重试"
        )
    return text
