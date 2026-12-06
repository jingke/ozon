"""Localise supplier artwork for the Russian listing.

Supplier photos are Chinese marketplace artwork: they carry promotional banners,
factory and company names, origin claims and price slogans. This module finds
those text regions on-device (Apple Vision OCR, no network), covers them with
plausible background, and — when a vision-capable reasoning model is available —
replaces them with Russian copy that matches the card's purpose. A cleaned
reference is also sent to the image provider so the generated photograph no
longer inherits the Chinese layout.
"""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from .render import _font, _font_path
from .storage import write_json
from .tracing import annotate, timing_span


HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
PROTOCOL = "localize-plan-v1"
MARKETPLACE = ("1688", "made in china", "中国制造", "厂家直销", "批发价", "淘宝", "阿里巴巴", "义乌")
PAD = 0.012


def enabled() -> bool:
    """Localisation is on by default for the free providers; IMAGE_LOCALIZE=0 opts out."""
    return os.environ.get("IMAGE_LOCALIZE", "1") != "0"


def translate_enabled() -> bool:
    """Russian rewrites need a live reasoning model; opt in with LOCALIZE_TRANSLATE=1."""
    return os.environ.get("LOCALIZE_TRANSLATE", "0") == "1"


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _swift():
    if platform.system() != "Darwin":
        return None
    return shutil.which("swift")


@timing_span("localize.ocr_boxes")
def read_boxes(path: Path) -> list[dict]:
    """Return visible text observations with top-left normalised boxes."""
    swift = _swift()
    if not swift:
        return []
    script = Path(__file__).resolve().with_name("read_boxes.swift")
    try:
        output = subprocess.run(
            [swift, str(script), str(path)], check=True, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8", timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    boxes = []
    for line in output.splitlines():
        parts = line.split("\t", 4)
        if len(parts) != 5 or not parts[4].strip():
            continue
        try:
            box = [float(value) for value in parts[:4]]
        except ValueError:
            continue
        boxes.append({"text": parts[4].strip(), "box": box})
    return boxes


def is_chinese(text: str) -> bool:
    return bool(HAN.search(text))


def _target_text(text: str) -> bool:
    lowered = text.casefold()
    return is_chinese(text) or any(mark in lowered for mark in MARKETPLACE)


def _region_boxes(boxes: list[dict]) -> list[dict]:
    return [{"box": [round(v, 5) for v in item["box"]], "zh": item["text"], "action": "remove"}
            for item in boxes if _target_text(item["text"])]


def _clamped(box, width, height):
    x, y, w, h = box
    pad_x, pad_y = w * PAD, h * PAD
    x0 = max(0, int((x - pad_x) * width))
    y0 = max(0, int((y - pad_y) * height))
    x1 = min(width, int((x + w + pad_x) * width) + 1)
    y1 = min(height, int((y + h + pad_y) * height) + 1)
    return x0, y0, max(x0 + 1, x1), max(y0 + 1, y1)


def _median(values):
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _border_fill(image: Image.Image, rect) -> tuple[int, int, int]:
    """Median colour of a one-pixel ring just outside the covered rectangle."""
    x0, y0, x1, y1 = rect
    width, height = image.size
    samples = []
    step = max(1, (x1 - x0) // 32)
    for x in range(max(0, x0 - 2), min(width, x1 + 2), step):
        for y in (max(0, y0 - 2), min(height - 1, y1 + 1)):
            samples.append(image.getpixel((x, y)))
    for y in range(max(0, y0 - 2), min(height, y1 + 2), step):
        for x in (max(0, x0 - 2), min(width - 1, x1 + 1)):
            samples.append(image.getpixel((x, y)))
    if not samples:
        return (235, 235, 235)
    return (_median([sample[0] for sample in samples]),
            _median([sample[1] for sample in samples]),
            _median([sample[2] for sample in samples]))


def _group(regions: list[dict]) -> list[list[float]]:
    """Merge text boxes that sit on the same banner line so no glyph overhang survives."""
    boxes = sorted(([float(v) for v in region["box"]] for region in regions), key=lambda b: (b[1], b[0]))
    merged: list[list[float]] = []
    for x, y, w, h in boxes:
        for group in merged:
            gx, gy, gw, gh = group
            overlap_y = not (y + h < gy - 0.02 or gy + gh < y - 0.02)
            near_x = not (x > gx + gw + 0.08 or gx > x + w + 0.08)
            if overlap_y and near_x:
                nx0, ny0 = min(gx, x), min(gy, y)
                nx1, ny1 = max(gx + gw, x + w), max(gy + gh, y + h)
                if (nx1 - nx0) * (ny1 - ny0) <= 0.3:
                    group[:] = [nx0, ny0, nx1 - nx0, ny1 - ny0]
                    break
        else:
            merged.append([x, y, w, h])
    return merged


def _inside(box, rect) -> bool:
    """rect is a normalised (x, y, width, height) group box."""
    x, y, w, h = (float(value) for value in box)
    gx, gy, gw, gh = rect
    return x >= gx - 0.005 and y >= gy - 0.005 and x + w <= gx + gw + 0.005 and y + h <= gy + gh + 0.005


def _ink(fill) -> tuple[int, int, int]:
    """Black or white ink depending on the panel colour."""
    return (255, 255, 255) if sum(fill) / 3 < 140 else (23, 23, 23)


def _panel(image: Image.Image, rect, texts: list[str]) -> None:
    """A structured cluster (spec table, badge wall) becomes one clean caption panel."""
    x0, y0, x1, y1 = rect
    fill = _border_fill(image, (x0, y0, x1, y1))
    ink = _ink(fill)
    lines: list[tuple] = []
    for text in texts:
        font, rows = _fit(" ".join(text.split()), (x0, y0, x1, y1), ink)
        lines.extend((font, row) for row in rows)
    total = sum(round(font.size * 1.3) for font, _ in lines)
    if not lines or total > (y1 - y0) * 0.8:
        return
    y = y0 + ((y1 - y0) - total) // 2
    brush = ImageDraw.Draw(image)
    for font, row in lines:
        x = x0 + (x1 - x0 - font.getlength(row)) / 2
        brush.text((x, y), row, font=font, fill=ink)
        y += round(font.size * 1.3)


def _cover(image: Image.Image, rect) -> None:
    """In-place opaque fill, expanded enough to swallow glyph overhang."""
    x0, y0, x1, y1 = rect
    width, height = x1 - x0, y1 - y0
    pad = min(24, max(8, int(min(width, height) * 0.35)))
    box = (max(0, x0 - pad), max(0, y0 - pad), min(image.width, x1 + pad), min(image.height, y1 + pad))
    fill = _border_fill(image, box)
    ImageDraw.Draw(image).rectangle(box, fill=fill)


def _contrast(fill) -> tuple[int, int, int]:
    luminance = 0.2126 * fill[0] + 0.7152 * fill[1] + 0.0722 * fill[2]
    return (40, 44, 52) if luminance > 140 else (238, 240, 244)


def _fit(text: str, rect, ink):
    x0, y0, x1, y1 = rect
    width, height = x1 - x0, y1 - y0
    path = _font_path("bold")
    for size in range(max(12, min(72, height * 3 // 4)), 11, -2):
        font = _font(path, size)
        words, lines, line = text.split(), [], ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if font.getlength(candidate) <= width - 8:
                line = candidate
            else:
                if line:
                    lines.append(line)
                line = word
        if line:
            lines.append(line)
        if len(lines) * round(size * 1.25) <= height - 4 and all(font.getlength(row) <= width - 8 for row in lines):
            return font, lines
    font = _font(path, 11)
    row = text if font.getlength(text) <= width - 8 else text[:1]
    return font, [row]


@timing_span("localize.apply_plan")
def apply_plan(reference: Path, plan: dict, target: Path) -> dict:
    """Render covered/translated regions onto a copy of the reference image."""
    image = Image.open(reference).convert("RGB")
    brush = ImageDraw.Draw(image)
    width, height = image.size
    counts = {"covered": 0, "translated": 0}
    translated = [region for region in plan.get("regions", [])
                  if region.get("action") == "translate" and str(region.get("ru") or "").strip()]
    regions = plan.get("regions", [])
    drawn: set[int] = set()
    for rect in _group(regions):
        rx, ry, rw, rh = _clamped(rect, width, height)
        members = [index for index, region in enumerate(regions)
                   if _inside(region["box"], rect)]
        _cover(image, [rx, ry, rw, rh])
        counts["covered"] += 1
        texts = [(index, regions[index]["ru"]) for index in members
                 if regions[index].get("action") == "translate"
                 and str(regions[index].get("ru") or "").strip()]
        if len(members) >= 3 and texts:
            _panel(image, (rx, ry, rw, rh), [text for _, text in texts])
            drawn.update(index for index, _ in texts)
            counts["translated"] += len(texts)
    for index, region in enumerate(plan.get("regions", [])):
        if index in drawn or region not in translated:
            continue
        box = region.get("box")
        if not (isinstance(box, list) and len(box) == 4):
            continue
        rect = _clamped([float(value) for value in box], width, height)
        text = " ".join(str(region.get("ru") or "").split())
        fill = _border_fill(image, rect)
        font, lines = _fit(text, rect, _contrast(fill))
        ink = _contrast(fill)
        line_height = round(font.size * 1.25)
        y = rect[1] + (rect[3] - rect[1] - len(lines) * line_height) // 2
        for row in lines:
            x = rect[0] + (rect[2] - rect[0] - font.getlength(row)) / 2
            brush.text((x, y), row, font=font, fill=ink)
            y += line_height
        counts["translated"] += 1
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, format="PNG")
    return counts


def plan_localization(reference: Path, *, kind: str) -> dict | None:
    """Ask the reasoning model for Russian replacements; None when unavailable."""
    from .llm import chat
    from .vision_review import _json_object
    try:
        observation = read_boxes(reference)
    except OSError:
        return None
    chinese = [{"box": [round(value, 5) for value in item["box"]], "zh": item["text"]}
               for item in observation if _target_text(item["text"])]
    if not chinese:
        return {"regions": []}
    prompt = (
        "You localise Chinese marketplace artwork for an Ozon listing. The image likely carries Chinese "
        "promotional banners, factory or company names and origin claims. For every detectable Chinese text "
        "region below, decide: 'translate' (promotional claim that matters for the card) with a short Russian "
        "replacement suitable for a card of kind '" + kind + "', or 'remove' (company name, factory name, "
        "origin, '1688', price or contact details). Answer with one JSON object only: "
        '{"regions": [{"box": [x, y, w, h], "action": "translate|remove", "ru": "<Russian text>"}]} '
        "using normalised boxes with a top-left origin. Chinese text regions found on the reference: "
        + json.dumps(chinese, ensure_ascii=False)
    )
    try:
        answer = chat(prompt, images=[reference], call_kind="localization", instruction_template=prompt)
        plan = _json_object(answer)
    except (ValueError, RuntimeError, OSError):
        return None
    regions = plan.get("regions")
    if not isinstance(regions, list):
        return None
    clean = []
    for region in regions:
        if not isinstance(region, dict):
            continue
        box = region.get("box")
        if not (isinstance(box, list) and len(box) == 4 and all(isinstance(v, (int, float)) for v in box)):
            continue
        action = "translate" if region.get("action") == "translate" else "remove"
        ru = " ".join(str(region.get("ru") or "").split()) if action == "translate" else ""
        if action == "translate" and not ru:
            action = "remove"
        clean.append({"box": [round(float(v), 5) for v in box], "action": action, "ru": ru})
    return {"regions": clean}


def _cover_residual(path: Path, limit: int = 40) -> int:
    """Cover Chinese text the plan missed; returns how many regions were covered."""
    boxes = _region_boxes(read_boxes(path))
    if not boxes:
        return 0
    image = Image.open(path).convert("RGB")
    brush = ImageDraw.Draw(image)
    width, height = image.size
    for region in boxes[:limit]:
        _cover(image, _clamped(region["box"], width, height))
    image.save(path, format="PNG")
    return min(len(boxes), limit)


def _labelled(regions: list[dict], labels: list[str] | None) -> list[dict]:
    """Put the Russian card copy into the covered regions, largest region first."""
    texts = [" ".join(label.split()) for label in (labels or []) if str(label).strip()]
    if not texts or not regions:
        return regions
    order = sorted(range(len(regions)),
                   key=lambda index: regions[index]["box"][2] * regions[index]["box"][3], reverse=True)
    named = [dict(region) for region in regions]
    for slot, index in enumerate(order[:len(texts)]):
        named[index].update(action="translate", ru=texts[slot])
    return named


@timing_span("localize.image")
def localize_image(source: Path, *, root: Path, kind: str, stage: str = "reference",
                   labels: list[str] | None = None) -> Path:
    """Return a localised copy of the photo, or the original when nothing applies."""
    source = Path(source)
    root = Path(root)
    if not enabled():
        return source
    fingerprint = _sha(source)
    cached = root / ".state" / "ocr" / f"{fingerprint}.json"
    if cached.is_file():
        observation = json.loads(cached.read_text(encoding="utf-8"))
    else:
        observation = read_boxes(source)
        write_json(cached, observation)
    target = root / ".state" / "localized" / f"{stage}-{kind}-{fingerprint[:16]}.png"
    if target.is_file():
        return target
    regions = _region_boxes(observation)
    if not regions:
        annotate(metadata={"localized_regions": 0, "localized_stage": stage})
        return source
    plan = None
    if stage == "reference" and translate_enabled():
        plan = plan_localization(source, kind=kind)
    if plan is None or not plan.get("regions"):
        plan = {"regions": _labelled(regions, labels if stage == "rendered" else None)}
        method = "ocr_remove"
    else:
        method = "vision_plan"
    counts = apply_plan(source, plan, target)
    residual = _cover_residual(target)
    annotate(metadata={"localized_regions": counts["covered"], "localized_translated": counts["translated"],
                       "localized_residual": residual, "localized_method": method, "localized_stage": stage})
    return target
