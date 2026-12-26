"""Reasoning and multimodal extraction through a streaming provider API.

Two wire protocols are supported: the Responses API (default, used by NervGate
and Astra) and OpenAI-compatible Chat Completions (selected automatically for
Kimi/Moonshot addresses or explicitly through REASONING_API).
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import mimetypes
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from dotenv import load_dotenv
from openai import APIConnectionError, APIStatusError, OpenAI

from .tracing import annotate, observation, timing_span


DEFAULT_MAX_TOKENS = 8192
CHAT_HOSTS = ("kimi.com", "moonshot.cn", "moonshot.ai")
_MODEL = ContextVar("ozon_reasoning_model", default=None)


@contextmanager
def model_override(model):
    """Pin the reasoning model for one run without mutating process env."""
    token = _MODEL.set(str(model).strip() if model else None)
    try:
        yield
    finally:
        _MODEL.reset(token)


def _default_max_tokens() -> int:
    """Thinking models spend output budget on reasoning, so allow an env override."""
    configured = os.environ.get("REASONING_MAX_TOKENS", "").strip()
    if configured.isdecimal() and int(configured) > 0:
        return int(configured)
    return DEFAULT_MAX_TOKENS


def model_name() -> str:
    """The configured reasoning model; code holds no model names of its own."""
    model = _MODEL.get() or os.environ.get("REASONING_MODEL", "").strip()
    if not model:
        raise ValueError("请配置 REASONING_MODEL")
    return model


def _address():
    base = os.environ.get("REASONING_BASE_URL", "").strip().rstrip("/")
    url = urlsplit(base)
    if (url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None
            or url.query or url.fragment or "\\" in base or any(c.isspace() for c in base)):
        raise ValueError("REASONING_BASE_URL 需要填写不含凭据、查询参数或片段的 HTTPS 地址")
    return base, url.hostname.lower().rstrip(".")


def _protocol(host: str) -> str:
    configured = os.environ.get("REASONING_API", "").strip().lower()
    if configured:
        if configured not in ("responses", "chat"):
            raise ValueError("REASONING_API 需要设为 responses 或 chat")
        return configured
    # Kimi and Moonshot only expose Chat Completions, not the Responses API.
    if any(host == d or host.endswith("." + d) for d in CHAT_HOSTS):
        return "chat"
    return "responses"


def _client() -> OpenAI:
    load_dotenv()
    base, _ = _address()
    model = model_name()
    key = os.environ.get("REASONING_API_KEY", "").strip()
    if not key:
        raise ValueError(f"请配置拥有 {model} 权限的 REASONING_API_KEY")
    return OpenAI(base_url=base, api_key=key, timeout=180.0, max_retries=1)


@timing_span("astra.prepare_image")
def _image_part(image: str | Path, protocol: str) -> dict:
    url = str(image)
    if not url.startswith(("https://", "http://")):
        path = Path(image)
        mime = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        url = f"data:{mime};base64,{encoded}"
    if protocol == "chat":
        return {"type": "image_url", "image_url": {"url": url}}
    return {"type": "input_image", "image_url": url, "detail": "auto"}


def _request_for(protocol, prompt, images, system, model, max_tokens, temperature):
    effort = os.environ.get("REASONING_EFFORT", "").strip().lower()
    if protocol == "chat":
        content = [{"type": "text", "text": prompt}]
        content.extend(_image_part(image, protocol) for image in images or ())
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})
        request = {"model": model, "stream": True, "max_tokens": max_tokens, "messages": messages,
                   "stream_options": {"include_usage": True}}
        if effort:
            request["reasoning_effort"] = effort
        if temperature is not None:
            request["temperature"] = temperature
        return request
    content = [{"type": "input_text", "text": prompt}]
    content.extend(_image_part(image, protocol) for image in images or ())
    request = {"model": model, "stream": True, "store": False, "max_output_tokens": max_tokens,
               "input": [{"role": "user", "content": content}]}
    if system:
        request["instructions"] = system
    if temperature is not None:
        request["temperature"] = temperature
    return request


def chat(
    prompt: str,
    *,
    images: list[str | Path] | None = None,
    system: str | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    call_kind: str = "chat",
    instruction_template: str = "",
) -> str:
    """Return only the final assistant text of a completed provider response."""
    load_dotenv()
    protocol = _protocol(_address()[1])
    model = model_name()
    max_tokens = max_tokens if max_tokens is not None else _default_max_tokens()
    request = _request_for(protocol, prompt, images, system, model, max_tokens, temperature)
    template = (system or "") + "\0" + instruction_template
    metadata = {"call_kind": call_kind if call_kind in ("extract", "text_audit") else "chat",
                "template_sha256": hashlib.sha256(template.encode("utf-8", errors="surrogatepass")).hexdigest()}
    size_key = "max_tokens" if protocol == "chat" else "max_output_tokens"
    parameters = {size_key: max_tokens} if isinstance(max_tokens, (int, float)) else {}
    if isinstance(temperature, (int, float)):
        parameters["temperature"] = temperature
    name = "chat.completions" if protocol == "chat" else "astra.responses"
    with observation(name, as_type="generation", model=model, metadata=metadata,
                     model_parameters=parameters, input={"image_count": len(images or ())}):
        return _stream(request, protocol, model)


def _stream(request, protocol, model):
    attempts = 1 + _nonneg_env("REASONING_RETRIES", 2)
    for attempt in range(attempts):
        try:
            with _client() as client:
                if protocol == "chat":
                    return _stream_chat(client, request, model)
                return _stream_responses(client, request, model)
        except APIStatusError as exc:
            if exc.status_code == 429 and attempt + 1 < attempts and _transient_limit(exc):
                wait = _retry_after(exc)
                annotate(metadata={"http_status": 429, "retry_after": wait, "attempt": attempt + 1})
                time.sleep(wait)
                continue
            annotate(metadata={"http_status": exc.status_code})
            detail = "（额度用尽）" if exc.status_code == 429 and not _transient_limit(exc) else ""
            raise RuntimeError(f"{model} 请求失败，HTTP {exc.status_code}{detail}") from None
        except (APIConnectionError, httpx.TransportError):
            if attempt + 1 < attempts:
                time.sleep(2 ** attempt)
                continue
            raise RuntimeError(f"{model} 推理服务连接中断") from None
    raise RuntimeError(f"{model} 请求失败，HTTP 429（额度用尽）")


def _nonneg_env(name, default):
    value = os.environ.get(name, "").strip()
    return int(value) if value.isdecimal() else default


def _retry_after(exc) -> float:
    try:
        value = exc.response.headers.get("retry-after", "")
        return max(1.0, min(float(value), 60.0))
    except (TypeError, ValueError, AttributeError):
        return 5.0


def _transient_limit(exc) -> bool:
    """A quota message means waiting inside this run will not help; a plain rate limit will."""
    try:
        body = exc.response.text
    except Exception:
        body = ""
    lowered = body.casefold()
    return not any(word in lowered for word in ("quota", "usage limit"))


def _stream_responses(client, request, model):
    with client.responses.create(**request) as stream:
        for event in stream:
            if event.type in {"response.completed", "response.incomplete", "response.failed"}:
                usage = getattr(event.response, "usage", None)
                counts = {}
                for field in ("input", "output"):
                    count = getattr(usage, field + "_tokens", None)
                    if type(count) is int and count >= 0:
                        counts[field] = count
                if counts:
                    annotate(usage_details=counts)
            if event.type == "response.completed":
                result = event.response
                if result.model != model:
                    raise RuntimeError(f"请求的推理模型为 {model}，响应标记的型号不同")
                if result.status != "completed" or not result.output_text.strip():
                    raise RuntimeError(f"{model} 没有返回完整的答复文本")
                annotate(output={"text_length": len(result.output_text)})
                return result.output_text
            if event.type == "response.incomplete":
                details = event.response.incomplete_details
                raise RuntimeError(f"{model} 答复不完整 ({details.reason if details else 'incomplete'})")
            if event.type in ("response.failed", "error"):
                raise RuntimeError(f"{model} 推理失败 ({event.type})")
    raise RuntimeError(f"{model} 响应流在交付完整答复前结束")


def _stream_chat(client, request, model):
    parts = []
    finish = None
    usage = None
    with client.chat.completions.create(**request) as stream:
        for chunk in stream:
            if getattr(chunk, "model", None) and chunk.model != model:
                raise RuntimeError(f"请求的推理模型为 {model}，响应标记的型号不同")
            if chunk.usage is not None:
                usage = chunk.usage
            for choice in chunk.choices or ():
                finish = choice.finish_reason or finish
                delta = getattr(choice.delta, "content", None) if choice.delta else None
                if delta:
                    parts.append(delta)
    if usage is not None:
        counts = {}
        for field, source in (("input", "prompt_tokens"), ("output", "completion_tokens")):
            count = getattr(usage, source, None)
            if type(count) is int and count >= 0:
                counts[field] = count
        if counts:
            annotate(usage_details=counts)
    if finish == "length":
        raise RuntimeError(f"{model} 答复不完整 (max_tokens)")
    result = "".join(parts).strip()
    if not result:
        raise RuntimeError(f"{model} 没有返回完整的答复文本")
    annotate(output={"text_length": len(result)})
    return result
