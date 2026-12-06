"""Check printed numeric claims independently of the image model's review slip."""

import re
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from .planning import NUMBER, SPEC_UNITS
from .render import _card_measurement
from .report_ocr import BlankReviewSlip, read_report
from .tracing import annotate, timing_span


_SIGNED_NUMBER = rf"[+−-]?{NUMBER.pattern}"
# A hyphen following whitespace and attached to a digit can be its unary sign.
_RANGE_SEPARATOR = r"(?:\s*[–—]\s*|-\s*|\s+-\s+)"
_NUMERIC_CLAIM = re.compile(rf"({_SIGNED_NUMBER})(?:{_RANGE_SEPARATOR}({_SIGNED_NUMBER}))?")


def _numeric_claims(text):
    """Preserve digit order, multiplication signs and units attached to each number."""
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"\d", lambda m: str(unicodedata.decimal(m[0])), text)
    # Russian and Latin glyphs can be mixed by OCR in a single unit.
    text = re.sub(r"(?<![a-zа-я])[мm]{2}(?![a-zа-я])", "мм", text)
    text = re.sub(r"(?<![a-zа-я])[сc][мm](?![a-zа-я])", "см", text)
    result = []
    for match in _NUMERIC_CLAIM.finditer(text):
        value = "–".join(endpoint for endpoint in match.groups() if endpoint)
        value = value.replace(",", ".").replace("−", "-")
        tail = text[match.end():].lstrip()
        if re.match(r"[xх×]\s*\d", tail):
            value += "×"
        else:
            for unit, pattern in SPEC_UNITS.items():
                if re.match(pattern, tail, re.I):
                    value += " " + unit
                    break
        result.append(value)
    return result


def _inside(box, size):
    return (isinstance(box, (list, tuple)) and len(box) == 4 and all(type(n) is int for n in box)
            and 0 <= box[0] < box[2] <= size[0] and 0 <= box[1] < box[3] <= size[1])


def _regions(card, metrics, size):
    runs = metrics.get("text_runs")
    boxes = [r.get("box") if isinstance(r, dict) else None for r in runs] if isinstance(runs, list) else []
    if not boxes or not all(_inside(box, size) for box in boxes):
        raise ValueError("缺少可定位的文案区域")
    left, top = min(b[0] for b in boxes), min(b[1] for b in boxes)
    right, bottom = max(b[2] for b in boxes), max(b[3] for b in boxes)
    # Include whitespace around letters for OCR. Keep the scale labels separate.
    box = (max(0, left-12), max(0, top-12), min(size[0], right+12), min(size[1], bottom+12))
    yield "caption", " ".join([card["title"], *card["lines"]]), box

    schematic = metrics.get("schematic")
    if schematic:
        outline = schematic.get("outline_box") if isinstance(schematic, dict) else None
        measurement = _card_measurement(card["lines"])
        if not _inside(outline, size) or not measurement:
            raise ValueError("无法定位尺寸线或核对其预期数值")
        x0, y0, x1, y1 = outline
        short, long, unit, _ = measurement
        yield "width_label", f"{short} {unit}", (max(0, x0-42), y1+21, min(size[0], x1+42), size[1])
        yield "height_label", f"{long} {unit}", (x1+21, y0, size[0], y1)


@timing_span("ocr.numbers")
def check_numbers(card, final, metrics):
    """Read the actual final pixels. The planned copy supplies only the comparison target."""
    annotate(metadata={"kind": card.get("kind"), "card_kind": card.get("kind")})
    report = {"method": "final_pixels_ocr", "status": "not_applicable", "regions": []}
    if not any(NUMBER.search(line) for line in [card["title"], *card["lines"]]):
        return report
    report["status"] = "review"
    try:
        with Image.open(final) as image, TemporaryDirectory() as directory:
            for name, expected, box in _regions(card, metrics or {}, image.size):
                if not _inside(box, image.size):
                    raise ValueError("成图中的数字超出可读取区域")
                crop = image.crop(box).convert("RGB")
                enlarged = crop.resize((crop.width*2, crop.height*2), Image.Resampling.LANCZOS)
                path = Path(directory) / "region.png"
                enlarged.save(path)
                entry = dict(region=name, box=list(box), expected=_numeric_claims(expected),
                             reader="unavailable", observed=[], match=False)
                report["regions"].append(entry)
                try:
                    reader, lines = read_report(path, languages=("ru", "en"))
                except BlankReviewSlip:
                    report.update(issue="unreadable_numbers", reason="本地 OCR 在该区域未识别到可读文字。")
                    return report
                except OSError:
                    report.update(issue="ocr_unavailable", reason="本地 OCR 不可用，请核对俄语和英语语言包。")
                    return report
                entry.update(reader=reader, observed=lines, match=entry["expected"] == _numeric_claims(" ".join(lines)))
    except ValueError as exc:
        report["reason"] = str(exc)
    except OSError:
        report["reason"] = "本地 OCR 未能读出成图数字，请核对该区域及俄语、英语语言包。"
    else:
        if all(r["match"] for r in report["regions"]):
            report["status"] = "pass"
    return report
