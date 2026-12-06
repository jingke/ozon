"""Composite the real supplier product onto a generated backdrop.

For kinds listed in IMAGE_COMPOSITE_KINDS the product pixels come from the actual
supplier photo (never re-imagined by a generative model): the backdrop is a free
text-to-image render, the product is matted by border-colour distance and pasted
with a soft shadow. Any low-confidence step falls back to the normal edit model.
"""

import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageFilter, ImageOps

from .render import HEIGHT, WIDTH
from .storage import write_bytes
from .tracing import annotate, timing_span


class CompositeUnavailable(RuntimeError):
    """The photo cannot be matted confidently; the caller should use the edit model."""


BACKDROPS = {
    "hero": ("Empty product-photography studio backdrop, seamless soft gradient wall meeting a matte floor, "
             "gentle natural side light, subtle floor reflection, completely free of objects, people, text and logos."),
    "benefit": ("Empty minimal studio backdrop with a soft colour gradient and diffused daylight, "
                "no objects, no people, no text and no logos."),
}
DEFAULT_BACKDROP = ("Empty clean studio backdrop, soft even lighting, neutral gradient, "
                    "no objects, no people, no text and no logos.")


def composite_kinds() -> set:
    raw = os.environ.get("IMAGE_COMPOSITE_KINDS", "").strip()
    return {part.strip() for part in raw.split(",") if part.strip()}


def _distance(a, b):
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


def _matte(photo: Image.Image):
    """Cut the product out by border-colour distance. Raises when the backdrop is not uniform."""
    image = ImageOps.exif_transpose(photo).convert("RGB")
    image.thumbnail((1200, 1200), Image.Resampling.LANCZOS)
    width, height = image.size
    pixels = image.load()
    border = ([pixels[x, 0] for x in range(width)] + [pixels[x, height - 1] for x in range(width)]
              + [pixels[0, y] for y in range(height)] + [pixels[width - 1, y] for y in range(height)])
    median = tuple(sorted(colour[i] for colour in border)[len(border) // 2] for i in range(3))
    uniform = sum(1 for colour in border if _distance(colour, median) < 42) / len(border)
    if uniform < 0.55:
        raise CompositeUnavailable(f"照片边缘背景不均匀（{uniform:.0%}），无法可靠抠图")
    difference = ImageChops.difference(image, Image.new("RGB", image.size, median)).convert("L")
    mask = difference.point(lambda v: 255 if v > 34 else 0)
    mask = mask.filter(ImageFilter.MedianFilter(5))
    box = mask.getbbox()
    if box is None:
        raise CompositeUnavailable("抠图结果为空")
    kept = sum(mask.histogram()[128:]) / (width * height)
    if not 0.03 <= kept <= 0.85:
        raise CompositeUnavailable(f"主体占比异常（{kept:.0%}），无法可靠抠图")
    mask = mask.filter(ImageFilter.GaussianBlur(1.6))
    return image.crop(box), mask.crop(box)


def _backdrop_prompt(kind):
    return BACKDROPS.get(kind, DEFAULT_BACKDROP)


@timing_span("composite.generate")
def generate(kind: str, reference: Path, target: Path, state_dir: Path) -> dict:
    """Write a composited PNG: generated backdrop + real product cutout + soft shadow."""
    from .imagegen import generate_image as render_image

    with Image.open(reference) as photo:
        product, mask = _matte(photo)
    with TemporaryDirectory() as tmp:
        backdrop_path = Path(tmp) / "backdrop.png"
        blank = Path(tmp) / "blank.png"
        Image.new("RGB", (1024, 1024), "white").save(blank)
        model = os.environ.get("COMPOSITE_BG_MODEL", "").strip() or None
        try:
            render_image(_backdrop_prompt(kind), blank, backdrop_path, state_dir, model=model)
        except (RuntimeError, ValueError, OSError) as exc:
            raise CompositeUnavailable(f"背景生成失败：{exc}") from None
        with Image.open(backdrop_path) as raw:
            backdrop = raw.convert("RGB")
    # The anonymous tier watermarks the lower-right corner; the caption panel covers the bottom anyway.
    backdrop = backdrop.crop((0, 0, backdrop.width, round(backdrop.height * 0.9)))
    canvas = ImageOps.fit(backdrop, (WIDTH, HEIGHT), Image.Resampling.LANCZOS)

    scale = min((WIDTH * 0.78) / product.width, (HEIGHT * 0.58) / product.height)
    size = (max(1, round(product.width * scale)), max(1, round(product.height * scale)))
    product = product.resize(size, Image.Resampling.LANCZOS)
    mask = mask.resize(size, Image.Resampling.LANCZOS)
    x = (WIDTH - size[0]) // 2
    y = round(HEIGHT * 0.60) - size[1]  # keep the lower quarter quiet for typesetting
    y = max(round(HEIGHT * 0.04), y)

    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    silhouette = Image.new("RGBA", size, (18, 22, 26, 110))
    shadow.paste(silhouette, (x + 6, y + 16), mask)
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    canvas = Image.alpha_composite(canvas.convert("RGBA"), shadow)
    canvas.paste(product, (x, y), mask)
    buffer = io.BytesIO()
    canvas.convert("RGB").save(buffer, "PNG")
    write_bytes(target, buffer.getvalue())
    annotate(output={"status": "delivered", "method": "composite", "png_bytes": buffer.tell()})
    return {"model": "composite", "status": "delivered"}
