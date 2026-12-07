"""Check final raster files, their planned copy and the recorded evidence."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from .caption_ocr import check_numbers
from .image_review import (ReviewUnavailable, read_card, review_card, review_endpoint,
                           review_method, review_model, review_protocol)
from .review_backend import backend
from .storage import write_json
from .tracing import timing_annotate, timing_span
from .planning import CARD_RULES, PACKAGE, _measurements, _numbers, _units, legal_asset_roles, ocr_sku_match, source_clause, source_evidence_issues


VISUAL_QUESTIONS = {
    "subject_fidelity": "逐张对照所选 SKU 原图，核对颜色、结构、件数、配件及细节。",
    "russian_copy": "逐字阅读实际画面，核对俄语拼写、语义、数字、标注和图中原有文字。",
    "visual_quality": "以列表缩略图与全尺寸检查主体占比、对比度、遮挡、裁切、场景及整套一致性。",
}


def _path(root, value):
    if not isinstance(value, str) or not value or Path(value).is_absolute():
        return None
    candidate = (root / value).resolve()
    return candidate if candidate.is_relative_to(root) and candidate.is_file() else None


def _russian(text):
    return (isinstance(text, str) and re.search(r"[а-яё]", text, re.I)
            and not re.search(r"[\u3400-\u9fff\ufffd]", text))


def _inspect_image(file, metrics, report):
    try:
        with Image.open(file) as image:
            image.verify()
        with Image.open(file) as image:
            rgba = image.convert("RGBA")  # Decode pixels; composite transparent backgrounds as displayed.
            canvas = Image.new("RGB", rgba.size, "white")
            canvas.paste(rgba, mask=rgba.getchannel("A"))
            size = canvas.size
            if all(low == high for low, high in canvas.getextrema()):
                report("blank", "Decoded image has no visible variation")
    except (OSError, SyntaxError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        report("decode", "Pillow could not decode the complete final image")
        return None
    width, height = size
    if width * 4 != height * 3:
        report("aspect_ratio", f"Expected a 3:4 image, decoded {width} × {height}")
    if not isinstance(metrics, dict):
        metrics = {}
    if size != (metrics.get("width"), metrics.get("height")):
        report("render_metrics", "Layout dimensions disagree with decoded image")
    if metrics.get("text_fits") is not True:
        report("text_overflow", "Renderer did not confirm that all planned text fits")
    return size


def _check_fact(fact, sources, assets, plan, sku, report):
    ids = fact.get("source_ids")
    if not isinstance(ids, list) or not ids or any(i not in sources for i in ids):
        report("source_reference", f"Missing source for {fact['id']}")
        return
    evidence = [sources[i] for i in ids]
    ru = fact.get("ru")
    if not _russian(ru):
        report("russian_copy", f"Invalid Russian copy for {fact['id']}")
        return
    records = fact.get("evidence", [])
    if "evidence" in fact and {e.get("source_id") for e in records} != set(ids):
        report("source_reference", f"Recorded excerpts disagree with source ids for {fact['id']}")
    excerpts = []
    for source in evidence:
        sid = source["id"]
        if source.get("asset_id") is not None and source["asset_id"] not in assets:
            report("source_reference", f"Unknown evidence image in {sid}")
        if source.get("ru") and (ru != source["ru"] or fact["kind"] != source.get("fact_kind")):
            report("source_copy", f"Claim differs from reviewed source {sid}")
        rows = [e for e in records if e.get("source_id") == sid]
        if not rows:
            if not source.get("ru"):
                report("source_reference", f"Missing exact raw evidence for {sid}")
            # Replay older plans from reviewed bilingual observations.
            rows = [{"mode":"text", "quote":source["text"], "clause":source["text"]}]
        for row in rows:
            quote = row.get("quote")
            if not isinstance(quote, str) or not quote:
                report("source_reference", f"Empty excerpt in {sid}")
                continue
            mode = row.get("mode")
            if mode in {"ocr", "visual"}:
                aid = row.get("asset_id")
                check = row.get("verification", {})
                if (source.get("kind") != "image" or source.get("asset_id") != aid
                        or aid not in assets or not row.get("region") or check.get("asset_id") != aid
                        or check.get("selected_sku") is not True or check.get("object") != "product"
                        or not (legal_asset_roles(plan, assets[aid]).intersection({"product","sku","detail","scene"})
                                or ocr_sku_match(row, check, assets, sku))
                        or (mode == "visual" and fact["kind"] not in {"detail","scene","appearance"})):
                    report("source_reference", f"Unverified visual evidence for {sid}")
                clause = quote
            else:
                clause = source_clause(source["text"], quote)
                if mode != "text" or not clause or clause != row.get("clause"):
                    report("source_reference", f"Excerpt or surrounding clause differs from {sid}")
            if fact["kind"] == "dimensions" and (source["kind"] == "packaging" or PACKAGE.search(clause or "")):
                report("packaging", f"Packaging source {sid} cannot establish product dimensions")
            excerpts.append(quote)
    if not any(not (_numbers(ru) - _numbers(text) or _measurements(ru) - _measurements(text)) for text in excerpts):
        report("source_numbers", f"Value or unit absent from sources for {fact['id']}")
    if fact["kind"] == "dimensions" and (not _units(ru) or not _numbers(ru)):
        report("dimension_value", f"Product dimensions must include a length and unit in {fact['id']}")


def card_heading(kind, lines):
    """Choose the Russian section heading for a single statement of purpose."""
    if kind == "function" and len(lines) == 1 and isinstance(lines[0], str) and lines[0].casefold().startswith("для "):
        return "Назначение"
    return CARD_RULES[kind][0]


def _check_card(card, facts, sources, assets, root, plan, report):
    kind = card["kind"]
    if kind not in CARD_RULES:
        report("card_kind", f"Unknown card type {kind}")
        return
    heading, allowed_facts, roles = CARD_RULES[kind]
    asset = assets.get(card.get("asset_id"))
    if not asset or not legal_asset_roles(plan, asset).intersection(roles):
        report("asset_role", "Missing selected reference image with the required role")
    elif _path(root, asset.get("path")) is None:
        report("asset_path", "The selected reference image is unavailable in the run directory")
    ids = card.get("fact_ids")
    if not isinstance(ids, list) or not ids or any(i not in facts for i in ids):
        report("fact_reference", "Planned card cites missing or unknown facts")
        return
    cited = [facts[i] for i in ids]
    for fact in cited:
        if fact["kind"] not in allowed_facts:
            report("fact_kind", f"Incompatible fact {fact['id']} for {kind}")
        if kind in {"scene", "detail"}:
            bindings = {sources[i].get("asset_id") for i in fact.get("source_ids", []) if i in sources}
            if bindings and None not in bindings and card.get("asset_id") not in bindings:
                report("asset_mismatch", f"Image differs from the photograph supporting {fact['id']}")
    title = card.get("title")
    lines = card.get("lines")
    if not isinstance(lines, list):
        report("russian_copy", "Card lines must be an array of Russian text")
        return
    approved = [f.get("ru") for f in cited]
    if kind == "hero" and not any(f["kind"] == "identity" and f.get("ru") == title for f in cited):
        report("copy_provenance", "Hero title must identify the verified product")
    if (title not in (heading, card_heading(kind, lines)) and title not in approved) or any(line not in approved for line in lines):
        report("copy_provenance", "A card headline or line has no matching fact")
    if not all(_russian(line) for line in [title, *lines]):
        report("russian_copy", "Planned text must contain Russian and be free of untranslated Chinese or replacement glyphs")


@timing_span("qa.check_set")
def check_set(product: dict, plan: dict, root: Path, rendered: list[dict]) -> dict:
    """Return the deterministic verdict; visual_review holds unresolved human questions."""
    root = Path(root).resolve()
    issues = []

    def issue(kind, code, message):
        issues.append({"kind": kind, "code": code, "message": message})

    def index(rows, label, key="id"):
        result = {}
        for row in rows:
            identifier = row.get(key) if isinstance(row, dict) else None
            if not isinstance(identifier, str) or not identifier:
                issue("set", label + "_id", f"Missing {label} identifier")
            elif identifier in result:
                issue(identifier, "duplicate_" + label, f"Duplicate {label} {identifier}")
            else:
                result[identifier] = row
        return result

    sources = index(product["sources"], "source")
    assets = index(product["assets"], "asset")
    facts = index(plan["facts"], "fact")
    cards = index(plan["cards"], "card", "kind")
    outputs = index(rendered, "output", "kind")
    for identifier, reason in source_evidence_issues(product, plan, root):
        issue(identifier, "source_reference", reason)
    if "hero" not in cards:
        issue("hero", "missing_card", "The plan needs a hero card for the selected product")
    for fact in facts.values():
        _check_fact(fact, sources, assets, plan, product["sku"], lambda c, m: issue(fact["id"], c, m))
    used_paths = set()
    sizes = set()
    for kind, card in cards.items():
        def report(code, message):
            issue(kind, code, message)

        _check_card(card, facts, sources, assets, root, plan, report)
        if kind not in outputs:
            report("missing_output", "Missing rendered card")
            continue
        item = outputs[kind]
        if item.get("asset_id") != card.get("asset_id"):
            report("asset_mismatch", "Rendered reference differs from planned reference")
        path = _path(root, item.get("path"))
        if path is None:
            report("output_path", "Output must be a file inside the run directory")
            continue
        if path in used_paths:
            report("duplicate_output", "Multiple cards reference the same output file")
        used_paths.add(path)
        if "sha256" in item and hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            report("output_digest", "Image bytes differ from the recorded final output")
        size = _inspect_image(path, item.get("metrics", item), report)
        if size:
            sizes.add(size)
    for kind in outputs.keys() - cards.keys():
        issue(kind, "unexpected_output", "Rendered kind was absent from plan")
    if len(sizes) > 1:
        issue("set", "inconsistent_sizes", "Rendered cards use different pixel dimensions")
    questions = [{"aspect": aspect, "question": text, "status": "pending"} for aspect, text in VISUAL_QUESTIONS.items()]
    return {"passed": not issues, "issues": issues, "visual_review": questions}


def _valid_slip(root, relative, sha256):
    path = _path(root, relative)
    if path is None or path != root / relative:
        return False
    try:
        if hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
            return False
        with Image.open(path, formats=["PNG"]) as image:
            image.verify()
    except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
        return False
    return True


def _valid_cloudflare(item, root, kind, key):
    """Repair receipts bind the repaired PNG, its JSON and the FLUX.2 identity."""
    expected = f"visual-evidence/{kind}-{key}.png"
    if (not isinstance(item, dict) or item.get("kind") != kind or item.get("model") != review_model()
            or item.get("report_file") != expected or item.get("reader") != "cloudflare"):
        return False
    path = _path(root, expected)
    if path is None or not path.is_file():
        return False
    try:
        if hashlib.sha256(path.read_bytes()).hexdigest() != item.get("report_sha256"):
            return False
        receipt = json.loads((root / "visual-evidence" / f"{kind}-{key}.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if (not isinstance(receipt, dict) or receipt.get("protocol") != review_protocol()
            or receipt.get("model") != review_model() or receipt.get("fingerprint") != key
            or receipt.get("checks") != item.get("checks")):
        return False
    checks, decision = item.get("checks"), item.get("decision")
    return (isinstance(checks, dict) and checks.keys() == {"product", "copy", "layout"}
            and all(value in ("pass", "flag", "unsure") for value in checks.values())
            and (decision == "review" or (decision == "pass" and all(value == "pass" for value in checks.values()))))


def _valid_comfyui(item, root, kind, key):
    """Repair receipts bind the ComfyUI-rendered PNG, its JSON and the local model."""
    expected = f"visual-evidence/{kind}-{key}.png"
    if (not isinstance(item, dict) or item.get("kind") != kind or item.get("model") != review_model()
            or item.get("report_file") != expected or item.get("reader") != "comfyui"):
        return False
    path = _path(root, expected)
    if path is None or not path.is_file():
        return False
    try:
        if hashlib.sha256(path.read_bytes()).hexdigest() != item.get("report_sha256"):
            return False
        receipt = json.loads((root / "visual-evidence" / f"{kind}-{key}.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if (not isinstance(receipt, dict) or receipt.get("protocol") != review_protocol()
            or receipt.get("model") != review_model() or receipt.get("fingerprint") != key
            or receipt.get("checks") != item.get("checks")):
        return False
    checks, decision = item.get("checks"), item.get("decision")
    return (isinstance(checks, dict) and checks.keys() == {"product", "copy", "layout"}
            and all(value in ("pass", "flag", "unsure") for value in checks.values())
            and (decision == "review" or (decision == "pass" and all(value == "pass" for value in checks.values()))))


def _valid_report(item, root, kind, key):
    if backend() == "cloudflare":
        return _valid_cloudflare(item, root, kind, key)
    if backend() == "comfyui":
        return _valid_comfyui(item, root, kind, key)
    if backend() == "vision":
        return _valid_verdict(item, root, kind, key)
    expected = f"visual-evidence/{kind}-{key}.png"
    if (not isinstance(item, dict) or item.get("kind") != kind or item.get("model") != review_model()
            or item.get("report_file") != expected or not _valid_slip(root, expected, item.get("report_sha256"))):
        return False
    reasons = item.get("reasons")
    if not isinstance(reasons, list) or not reasons or not all(isinstance(r, str) and r.strip() for r in reasons):
        return False
    readable, checks, decision = item.get("readable"), item.get("checks"), item.get("decision")
    if not isinstance(checks, dict):
        return False
    if readable is False:
        return decision == "review" and item.get("reader") in ("unavailable", "apple_vision", "tesseract")
    if readable is not True or item.get("reader") not in ("apple_vision", "tesseract"):
        return False
    if checks.keys() != {"product", "copy", "layout"} or any(
            value not in ("pass", "flag", "unsure") for value in checks.values()):
        return False
    return decision == "review" or (decision == "pass" and all(value == "pass" for value in checks.values()))


def _read_metadata(path):
    if path is None or not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _valid_verdict(item, root, kind, key):
    """Vision receipts are canonical JSON; the identity and consistency rules mirror the slips."""
    expected = f"visual-evidence/{kind}-{key}.json"
    if (not isinstance(item, dict) or item.get("kind") != kind or item.get("model") != review_model()
            or item.get("reader") != "vision_llm" or item.get("report_file") != expected):
        return False
    path = _path(root, expected)
    if path is None or path != root / expected or not path.is_file():
        return False
    try:
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != item.get("report_sha256"):
            return False
        receipt = json.loads(data.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if (not isinstance(receipt, dict) or receipt.get("fingerprint") != key
            or receipt.get("protocol") != review_protocol() or receipt.get("model") != review_model()
            or receipt.get("checks") != item.get("checks")):
        return False
    reasons = item.get("reasons")
    if not isinstance(reasons, list) or not reasons or not all(isinstance(r, str) and r.strip() for r in reasons):
        return False
    checks, decision = item.get("checks"), item.get("decision")
    if not isinstance(checks, dict) or checks.keys() != {"product", "copy", "layout"} or any(
            value not in ("pass", "flag", "unsure") for value in checks.values()):
        return False
    return item.get("readable") is True and (
        decision == "review" or (decision == "pass" and all(value == "pass" for value in checks.values())))


def _published_reviews(root):
    data = _read_metadata(_path(root, "visual-review.json"))
    try:
        model = review_model()
    except ValueError:
        return {}
    if (data.get("method") == review_method() and data.get("model") == model
            and data.get("protocol") == review_protocol() and isinstance(data.get("cards"), list)):
        return {r["fingerprint"]: r for r in data["cards"] if isinstance(r, dict)
                and isinstance(r.get("fingerprint"), str)}
    return {}


def review_images(product: dict, plan: dict, root: Path, rendered: list[dict], *,
                  cache_path=None, request=True, receipt_attempts: dict[str, int] | None = None) -> dict:
    """Checkpoint each successful comparison. Cache validity binds both images, SKU, plan and copy."""
    verdict = check_set(product, plan, root, rendered)
    if not verdict["passed"]:
        raise ValueError(f"Cannot review incomplete or invalid output: {verdict['issues'][0]['message']}")
    root = Path(root).resolve()
    assets = {a["id"]: a for a in product["assets"]}
    outputs = {r["kind"]: r for r in rendered}
    facts = {f["id"]: f for f in plan["facts"]}
    cache = _read_metadata(cache_path)
    # Keep archive receipts even if a PNG is temporarily missing. Published
    # decisions never become private verdicts until local OCR reads the slip.
    for key, record in _published_reviews(root).items():
        if key not in cache:
            cache[key] = {field: record.get(field) for field in ("kind", "model", "report_file", "report_sha256")}
    if cache_path is not None and cache:
        write_json(cache_path, cache)
    namespace = {"model": review_model(), "protocol": review_protocol(), "endpoint": review_endpoint()}
    receipt_attempts = receipt_attempts or {}
    tasks = []
    for card in plan["cards"]:
        kind = card["kind"]
        reference = _path(root, assets[card["asset_id"]]["path"])
        final = _path(root, outputs[kind]["path"])
        payload = {"sku": product["sku"], "card": card, "facts": [facts[i] for i in card["fact_ids"]]}
        hashes = {**namespace, "reference": hashlib.sha256(reference.read_bytes()).hexdigest(),
                  "final": hashlib.sha256(final.read_bytes()).hexdigest(), "payload": payload}
        attempt = receipt_attempts.get(kind, 0)
        if type(attempt) is not int or attempt < 0:
            raise ValueError(f"Invalid receipt attempt for {kind}")
        if attempt:
            hashes["receipt_attempt"] = attempt  # Attempt zero must retain its archived fingerprint.
        key = hashlib.sha256(json.dumps(hashes, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        tasks.append((kind, key, payload, reference, final))

    error = None
    accepted = {}
    for kind, key, payload, reference, final in tasks:
        with timing_span("quality.review_card", card_kind=kind):
            item = cache.get(key)
            if (isinstance(item, dict) and item.get("fingerprint") == key
                    and _valid_report(item, root, kind, key)):
                accepted[key] = item
                if item["readable"]:
                    continue
            relative = f"visual-evidence/{kind}-{key}.png"
            state_path = root / ".state" / "review-operations" / key / "state.json"
            from_archive = (isinstance(item, dict) and "decision" not in item
                            and item.get("model") == review_model() and item.get("kind") == kind
                            and item.get("report_file") == relative
                            and _valid_slip(root, relative, item.get("report_sha256")))
            operation = _read_metadata(state_path)
            delivered = (operation.get("model") == review_model() and operation.get("base") == namespace["endpoint"]
                         and operation.get("status") == "delivered"
                         and _valid_slip(root, relative, operation.get("output_sha256")))
            try:
                if from_archive or delivered or (key in accepted and request):
                    item = read_card(kind, root, key)
                elif not request or error:
                    continue
                elif not state_path.is_file() and ((root / relative).exists() or item):
                    raise ReviewUnavailable(f"{kind} 的原复核操作或图单摘要无法核实，请核对原图单")
                else:
                    item = review_card(kind, payload, reference, final, root=root, fingerprint=key)
                if not _valid_report(item, root, kind, key):
                    raise ValueError(f"Invalid Image 2.5 review for {kind}")
            except (ReviewUnavailable, ValueError) as exc:
                if cache_path is None:
                    raise
                error = str(exc) if isinstance(exc, ReviewUnavailable) else f"invalid image review for {kind}"
                continue
            accepted[key] = cache[key] = dict(item, fingerprint=key)
            if cache_path is not None:
                write_json(cache_path, cache)
    reviews = []
    for kind, key, payload, _, final in tasks:
        if key in accepted:
            slip = accepted[key]
            numbers = check_numbers(payload["card"], final, outputs[kind].get("metrics", {}))
            decision = "review" if numbers["status"] == "review" else slip["decision"]
            row = dict(slip, model_decision=slip["decision"], number_check=numbers, decision=decision)
            if receipt_attempts.get(kind):
                row["receipt_attempt"] = receipt_attempts[kind]
            reviews.append(row)
    pending = [kind for kind, key, *_ in tasks if key not in accepted]
    status = "pending" if pending else "review" if any(r["decision"] == "review" for r in reviews) else "pass"
    result = dict(method=review_method(), model=review_model(), protocol=review_protocol(), status=status,
                  cards=reviews, pending=pending)
    if error:
        result.update(status="unavailable", reason=error)
    return result
