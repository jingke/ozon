"""Route image generation to the provider selected by IMAGE_PROVIDER."""

from contextlib import contextmanager
from contextvars import ContextVar
import os


PROVIDERS = ("nervgate", "modelscope", "pollinations", "cloudflare", "comfyui")
_OVERRIDES = ContextVar("ozon_image_overrides", default=None)


@contextmanager
def overrides(*, provider=None, model=None):
    """Pin provider/model for one run without mutating the process environment."""
    previous = _OVERRIDES.get()
    values = dict(previous or {})
    if provider:
        values["provider"] = str(provider).strip().lower()
    if model:
        values["model"] = str(model).strip()
    token = _OVERRIDES.set(values)
    try:
        yield
    finally:
        _OVERRIDES.reset(token)


def _override(name):
    return (_OVERRIDES.get() or {}).get(name)


def provider() -> str:
    name = (_override("provider") or os.environ.get("IMAGE_PROVIDER") or "nervgate").strip().lower()
    if name not in PROVIDERS:
        raise ValueError(f"未知生图提供方 IMAGE_PROVIDER={name!r}；可用：{', '.join(PROVIDERS)}")
    return name


def model_name() -> str:
    """Configured image model, with an optional per-run override."""
    value = (_override("model") or os.environ.get("IMAGE_MODEL") or "").strip()
    if value:
        return value
    if provider() == "comfyui":
        from .comfyui import model_name as comfy_model
        return comfy_model()
    return ""


def base_url() -> str:
    """Effective provider base URL, so receipts bind to the endpoint actually used."""
    if provider() == "modelscope":
        from .modelscope import DEFAULT_BASE
    elif provider() == "pollinations":
        from .pollinations import DEFAULT_BASE
    elif provider() == "cloudflare":
        from .cloudflare import DEFAULT_BASE
    elif provider() == "comfyui":
        from .comfyui import base as comfy_base
        return comfy_base()
    else:
        from .nervgate import DEFAULT_BASE
    return (os.environ.get("IMAGE_BASE_URL") or DEFAULT_BASE).rstrip("/")


def has_key() -> bool:
    """Whether the configured provider has credentials, so callers can name the missing one."""
    if provider() == "modelscope":
        return bool(os.environ.get("MODELSCOPE_API_KEY") or os.environ.get("IMAGE_API_KEY"))
    if provider() == "pollinations":
        return True
    if provider() == "cloudflare":
        return bool(os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN"))
    if provider() == "comfyui":
        return True
    return bool(os.environ.get("IMAGE_API_KEY"))


def generate_image(prompt, reference, target, state_dir, **kwargs):
    """Dispatch to the configured provider without importing the others."""
    name = provider()
    if name == "cloudflare":
        from .cloudflare import generate_image as impl
        return impl(prompt, reference, target, state_dir, **kwargs)
    if name == "comfyui":
        from .comfyui import generate_image as impl
        return impl(prompt, reference, target, state_dir, **kwargs)
    if name == "modelscope":
        from .modelscope import generate_image as impl
    elif name == "pollinations":
        from .pollinations import generate_image as impl
    else:
        from .nervgate import generate_image as impl
    return impl(prompt, reference, target, state_dir, **kwargs)
