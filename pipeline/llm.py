"""Astra reasoning and multimodal extraction through the streaming Responses API."""

from __future__ import annotations

import base64
import mimetypes
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, OpenAI

MODEL = "gpt-6.2-astra"
DEFAULT_MAX_TOKENS = 8192


def _client() -> OpenAI:
    load_dotenv()
    configured = os.environ.get("REASONING_MODEL", "").strip()
    if configured and configured != MODEL:
        raise ValueError(f"REASONING_MODEL 需要设为 {MODEL}")
    base = os.environ.get("REASONING_BASE_URL", "").strip().rstrip("/")
    url = urlsplit(base)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or "\\" in base or any(c.isspace() for c in base)):
        raise ValueError("REASONING_BASE_URL 需要填写不含凭据、查询参数或片段的 HTTPS 地址")
    host = url.hostname.lower().rstrip(".")
    if any(host == d or host.endswith("." + d) for d in ("kimi.com", "moonshot.cn", "moonshot.ai")):
        raise ValueError(f"请将 REASONING_BASE_URL 更新为提供 {MODEL} 的 Responses API 地址")
    key = os.environ.get("REASONING_API_KEY", "").strip()
    if not key:
        raise ValueError(f"请配置拥有 {MODEL} 权限的 REASONING_API_KEY")
    return OpenAI(base_url=base, api_key=key, timeout=180.0, max_retries=1)


def _image_part(image: str | Path) -> dict:
    url = str(image)
    if not url.startswith(("https://", "http://")):
        path = Path(image)
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        url = f"data:{mime};base64,{encoded}"
    return {"type": "input_image", "image_url": url, "detail": "auto"}


def chat(
    prompt: str,
    *,
    images: list[str | Path] | None = None,
    system: str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    temperature: float | None = None,
) -> str:
    """Return only the final assistant text of a completed Astra response."""
    content = [{"type": "input_text", "text": prompt}]
    content.extend(_image_part(image) for image in images or ())
    request = {"model": MODEL, "stream": True, "store": False, "max_output_tokens": max_tokens,
               "input": [{"role": "user", "content": content}]}
    if system:
        request["instructions"] = system
    if temperature is not None:
        request["temperature"] = temperature

    try:
        with _client() as client, client.responses.create(**request) as stream:
            for event in stream:
                if event.type == "response.completed":
                    result = event.response
                    if result.model != MODEL:
                        raise RuntimeError(f"请求的推理模型为 {MODEL}，响应标记的型号不同")
                    if result.status != "completed" or not result.output_text.strip():
                        raise RuntimeError(f"{MODEL} 没有返回完整的答复文本")
                    return result.output_text
                if event.type == "response.incomplete":
                    details = event.response.incomplete_details
                    raise RuntimeError(f"{MODEL} 答复不完整 ({details.reason if details else 'incomplete'})")
                if event.type in ("response.failed", "error"):
                    raise RuntimeError(f"{MODEL} 推理失败 ({event.type})")
    except APIStatusError as exc:
        raise RuntimeError(f"{MODEL} 请求失败，HTTP {exc.status_code}") from None
    except (APIConnectionError, httpx.TransportError):
        raise RuntimeError(f"{MODEL} 推理服务连接中断") from None
    raise RuntimeError(f"{MODEL} 响应流在交付完整答复前结束")
