"""Local web viewer for the image pipeline.

The server is deliberately dependency-free: the standard library serves a
single-page UI and a JSON API over the same run directories the CLI writes.
Every run it starts also writes ``.state/events.jsonl``, so the page can show
real, per-card timings without changing the archive format.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import secrets
import shutil
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import imagegen, llm, run
from .planning import CARD_RULES
from .storage import write_json


ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).with_name("web_static")
DEFAULT_RUNS = ROOT / "outputs" / "web"
MAX_BODY = 16 * 1024 * 1024
RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
SAMPLE_RUNS = {
    "sample-wpt-red": ("wpt-red", "run"),
    "sample-board-house": ("board-house", "run"),
}
CARD_KINDS = tuple(CARD_RULES)
CARD_LABELS = {
    "hero": "首图",
    "detail": "细节",
    "benefit": "卖点",
    "function": "功能",
    "dimensions": "尺寸",
    "scene": "场景",
}
STEP_DEFS = (
    ("load_product", "载入商品", "解析 1688 数据、选择 SKU，并把图片落到 materials/。"),
    ("plan_cards", "规划卡片", "提取事实、选择证据，并生成六张卡的俄语文案。"),
    ("select_photos", "锁定素材", "把每张卡绑定到可核实的素材，生成 effective-plan 与 copy。"),
    ("render_card", "生成成图", "逐张生成/合成原图，再由 Pillow 排版为 900×1200。"),
    ("quality_check", "质量校验", "确定性检查尺寸、文字、事实与卡片完整性。"),
    ("visual_review", "视觉复核", "按需调用视觉模型逐卡复核，并保存回执。"),
    ("retry_review", "修正重试", "复核不通过的卡片按修正计划重做。"),
    ("finish", "归档完成", "写入 manifest 并结束。"),
)
STEP_ORDER = {name: index for index, (name, _, _) in enumerate(STEP_DEFS)}
NODE_STEPS = {name for name, _, _ in STEP_DEFS}
TIMELINE_NAMES = NODE_STEPS | {"ozon.run"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _mtime(path: Path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _iso_mtime(path: Path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
    except OSError:
        return None


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _rel(root: Path, path):
    if not path:
        return None
    try:
        return Path(path).resolve().relative_to(root.resolve()).as_posix()
    except (OSError, ValueError):
        return None


def _sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _card_kind(name):
    stem = Path(str(name)).stem
    for kind in CARD_KINDS:
        if stem == kind or stem.startswith(kind + "-"):
            return kind
    return None


def _input_summary(collector):
    rows = collector if isinstance(collector, list) else [collector]
    offers = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        skus = []
        for item in row.get("skuList") or []:
            if not isinstance(item, dict):
                continue
            sku = (item.get("_skuId") or item.get("skuId") or item.get("id")
                   or item.get("specId") or item.get("name"))
            name = item.get("name") or item.get("specName") or item.get("skuName") or ""
            if sku:
                skus.append({"id": str(sku), "name": str(name)})
        offers.append({
            "offer_id": str(row.get("offerId") or ""),
            "title": str(row.get("productName") or row.get("title") or ""),
            "source_url": row.get("sourceUrl"),
            "price_min": row.get("priceMinCny"),
            "price_max": row.get("priceMaxCny"),
            "images": len(row.get("images") or []),
            "detail_images": len(row.get("detailImages") or []),
            "skus": skus,
        })
    return offers


def _evidence_summary(evidence):
    if not isinstance(evidence, dict):
        return None
    assets = []
    for item in evidence.get("assets") or []:
        if not isinstance(item, dict):
            continue
        assets.append({
            "id": item.get("id"),
            "role": item.get("role"),
            "file": item.get("file"),
            "caption": item.get("caption"),
            "provenance_note": item.get("provenance_note"),
        })
    return {
        "offer_id": evidence.get("offer_id"),
        "sku": evidence.get("sku"),
        "selection_reason": evidence.get("selection_reason"),
        "assets": assets,
        "observations": len(evidence.get("observations") or []),
    }


def _load_events(root: Path):
    """Read live events, falling back to the older timing JSONL format."""
    for name in ("events.jsonl", "timing.jsonl"):
        path = root / ".state" / name
        if not path.is_file():
            continue
        records = []
        try:
            for line in path.read_text().splitlines():
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict):
                    records.append(item)
        except OSError:
            continue
        if records:
            return records, name
    return [], None


def _span_end_ms(start, end, duration):
    if start is None or end is None:
        return None
    base = start.timestamp() * 1000
    return max(0.0, end.timestamp() * 1000 - base)


def _spans(records, now):
    starts, ends = {}, {}
    for item in records:
        kind = item.get("event")
        span_id = item.get("span_id")
        if kind == "span.start" and span_id:
            starts[span_id] = item
        elif kind == "span.end" and span_id:
            ends[span_id] = item
        elif "duration_ms" in item and item.get("name") and span_id:
            ends[span_id] = dict(item, event="span.end")
        elif item.get("name") and span_id and kind not in ("span.start", "span.end"):
            # A compact node event emitted by future instrumenters.
            ends.setdefault(span_id, dict(item, event="span.end"))
    spans = []
    for span_id, end in ends.items():
        start = starts.get(span_id, {})
        start_at = _parse_time(start.get("start_utc") or end.get("start_utc"))
        duration = end.get("duration_ms")
        status = end.get("status") or "ok"
        if start_at is None and duration is not None:
            end_at = _parse_time(end.get("at"))
            if end_at is not None:
                start_at = end_at.timestamp() - float(duration) / 1000
                start_at = datetime.fromtimestamp(start_at, timezone.utc)
        if start_at is None:
            continue
        if duration is None:
            duration = max(0.0, (now - start_at).total_seconds() * 1000)
            status = "running"
        attrs = dict(start.get("attributes") or {})
        attrs.update(end.get("attributes") or {})
        spans.append({
            "span_id": span_id,
            "parent_span_id": end.get("parent_span_id") or start.get("parent_span_id"),
            "name": end.get("name") or start.get("name") or "",
            "start": start_at,
            "duration_ms": round(float(duration), 1),
            "status": status,
            "error_type": end.get("error_type") or start.get("error_type"),
            "attributes": attrs,
        })
    for span_id, start in starts.items():
        if span_id in ends:
            continue
        start_at = _parse_time(start.get("start_utc"))
        if start_at is None:
            continue
        spans.append({
            "span_id": span_id,
            "parent_span_id": start.get("parent_span_id"),
            "name": start.get("name") or "",
            "start": start_at,
            "duration_ms": round(max(0.0, (now - start_at).total_seconds() * 1000), 1),
            "status": "running",
            "error_type": None,
            "attributes": dict(start.get("attributes") or {}),
        })
    spans.sort(key=lambda item: (item["start"], item["duration_ms"]))
    return spans


def _step_for_span(name):
    if name in NODE_STEPS:
        return name
    if name == "ozon.run":
        return None
    if name.startswith("card."):
        return "render_card"
    if name.startswith("quality.") or name.startswith("review."):
        return "quality_check"
    return None


def _phase_for_span(name):
    if name in ("card.reference", "card.generate", "card.composite"):
        return name.split(".", 1)[1]
    if name in ("card.typeset", "render.typeset"):
        return "typeset"
    if name == "quality.review_card":
        return "review"
    if name == "review.card":
        return "visual"
    return None


def _step_statuses(root, manifest, spans, cards):
    rendered = manifest.get("rendered") or []
    total = len(cards)
    manifest_status = manifest.get("status") or "unknown"
    by_step = {}
    for span in spans:
        step = _step_for_span(span["name"])
        if step:
            by_step.setdefault(step, []).append(span)
    result = {}
    for step in STEP_ORDER:
        events = by_step.get(step, [])
        if any(item["status"] == "error" for item in events):
            result[step] = "failed"
        elif any(item["status"] == "running" for item in events):
            result[step] = "running"
        elif events:
            result[step] = "done"
        else:
            result[step] = None
    # Artifact fallbacks make old archives and interrupted runs legible.
    if result["load_product"] is None and (root / "product.json").is_file():
        result["load_product"] = "done"
    if result["plan_cards"] is None and (root / "plan.json").is_file():
        result["plan_cards"] = "done"
    if result["select_photos"] is None and (root / "effective-plan.json").is_file():
        result["select_photos"] = "done"
    if result["render_card"] is None:
        if total and len(rendered) >= total:
            result["render_card"] = "done"
        elif rendered:
            result["render_card"] = "running" if manifest_status == "running" else "failed"
    if result["quality_check"] is None and (root / "qa.json").is_file():
        qa = _read_json(root / "qa.json", {})
        result["quality_check"] = "done" if qa.get("passed") else "failed"
    if result["visual_review"] is None and (root / "visual-review.json").is_file():
        result["visual_review"] = "done"
    if result["finish"] is None and manifest_status == "complete":
        result["finish"] = "done"
    if manifest_status == "failed":
        for step, status in list(result.items()):
            if status == "running":
                result[step] = "failed"
        for step in ("visual_review", "retry_review", "finish"):
            if result[step] is None:
                result[step] = "failed" if step == "finish" else "skipped"
    if manifest_status == "complete":
        for step in ("visual_review", "retry_review"):
            if result[step] is None:
                result[step] = "skipped"
        if result["finish"] is None:
            result["finish"] = "done"
    if manifest_status == "running":
        active = [step for step, status in result.items() if status == "running"]
        if not active and len(rendered) < total:
            result["render_card"] = "running"
        if not active and len(rendered) >= total and (root / "qa.json").is_file():
            result["quality_check"] = "running"
    for step in result:
        if result[step] is None:
            result[step] = "pending"
    return result


def _artifact_step(rel: str):
    if rel in ("collector.json", "evidence.json", "product.json") or rel.startswith("materials/"):
        return "load_product"
    if rel in ("plan.json", "facts.json"):
        return "plan_cards"
    if rel in ("copy.json", "effective-plan.json"):
        return "select_photos"
    if rel.startswith("images/"):
        return "render_card"
    if rel.startswith("originals/"):
        return "render_card"
    if rel == "qa.json":
        return "quality_check"
    if rel in ("visual-review.json", "review-retries.json") or rel.startswith(("visual-evidence/", "source-visual-evidence/", "review-history/")):
        return "visual_review"
    if rel == "manifest.json":
        return "finish"
    return "overview"


def _artifact_kind(rel: str):
    suffix = Path(rel).suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
        return "image"
    if suffix == ".json":
        return "json"
    if suffix in (".txt", ".log", ".md", ".csv"):
        return "text"
    return "file"


def _scan_artifacts(root: Path, run_id: str):
    files = []
    if not root.is_dir():
        return files
    for path in sorted(root.iterdir(), key=lambda item: item.name):
        if path.name.startswith(".") or path.name in ("input", "output", "outputs") or path.is_symlink():
            continue
        if path.is_file():
            candidates = [path]
        elif path.is_dir():
            candidates = [item for item in path.rglob("*") if item.is_file() and not item.is_symlink()]
        else:
            continue
        for item in candidates[:500]:
            try:
                rel = item.relative_to(root).as_posix()
                size = item.stat().st_size
            except (OSError, ValueError):
                continue
            files.append({
                "path": rel,
                "name": item.name,
                "kind": _artifact_kind(rel),
                "step": _artifact_step(rel),
                "card_kind": _card_kind(rel),
                "size": size,
                "url": f"/api/runs/{run_id}/file?path=" + quote(rel, safe=""),
            })
    files.sort(key=lambda item: (STEP_ORDER.get(item["step"], 99), item["path"]))
    return files


def _load_manifest(root: Path):
    return _read_json(root / "manifest.json", {}) or {}


def _step_metrics(root, manifest, step, cards):
    product = _read_json(root / "product.json", {}) or {}
    plan = _read_json(root / "effective-plan.json", {}) or _read_json(root / "plan.json", {}) or {}
    qa = _read_json(root / "qa.json", {}) or {}
    review = _read_json(root / "visual-review.json", {}) or {}
    rendered = manifest.get("rendered") or []
    if step == "load_product":
        return {"title": product.get("title"), "sku": product.get("sku"),
                "assets": len(product.get("assets") or []), "sources": len(product.get("sources") or [])}
    if step == "plan_cards":
        return {"facts": len(plan.get("facts") or []), "cards": len(plan.get("cards") or []),
                "analysis": manifest.get("analysis")}
    if step == "select_photos":
        return {"photo_for": manifest.get("photo_for") or [],
                "overrides": len(plan.get("cards") or [])}
    if step == "render_card":
        return {"rendered": len(rendered), "total": len(cards)}
    if step == "quality_check":
        return {"passed": qa.get("passed"), "issues": len(qa.get("issues") or [])}
    if step == "visual_review":
        return {"status": review.get("status"), "model": review.get("model"),
                "cards": len(review.get("cards") or []), "pending": len(review.get("pending") or [])}
    if step == "retry_review":
        attempts = _read_json(root / "review-retries.json", {}) or {}
        return {"attempts": len(attempts) if isinstance(attempts, dict) else 0}
    if step == "finish":
        return {"status": manifest.get("status"), "cards": len(rendered)}
    return {}


def _card_phases(spans, origin=None):
    phases = []
    total = [item for item in spans if item["name"] == "card.total"]
    if not total:
        return [], 0, []
    total_span = total[0]
    card_start = origin or total_span["start"]
    seen = set()
    for item in spans:
        phase = _phase_for_span(item["name"])
        if not phase:
            continue
        # card.typeset is the finer-grained of the two nested render spans.
        if phase == "typeset" and "typeset" in seen and item["name"] == "render.typeset":
            continue
        if phase in seen:
            continue
        seen.add(phase)
        phases.append({
            "key": phase,
            "duration_ms": item["duration_ms"],
            "offset_ms": round(max(0.0, (item["start"] - card_start).total_seconds() * 1000), 1),
            "status": item["status"],
        })
    return phases, round(total_span["duration_ms"], 1), [
        {"name": item["name"], "duration_ms": item["duration_ms"], "status": item["status"]}
        for item in spans if item["name"] != "card.total"
    ]


def _build_cards(root, manifest, plan, spans, artifacts, origin=None):
    specs = plan.get("cards") or []
    rendered = {item.get("kind"): item for item in (manifest.get("rendered") or [])}
    if not specs:
        specs = [{"kind": item.get("kind"), "title": CARD_LABELS.get(item.get("kind"), item.get("kind")),
                  "lines": []} for item in (manifest.get("rendered") or [])]
    qa = _read_json(root / "qa.json", {}) or {}
    review = _read_json(root / "visual-review.json", {}) or {}
    reviews = {item.get("kind"): item for item in (review.get("cards") or [])}
    retries = _read_json(root / "review-retries.json", {}) or {}
    attempts = retries.get("attempts", retries) if isinstance(retries, dict) else {}
    now = datetime.now(timezone.utc)
    manifest_status = manifest.get("status") or "unknown"
    cards = []
    for index, spec in enumerate(specs):
        kind = spec.get("kind")
        if not kind:
            continue
        result = rendered.get(kind, {})
        card_spans = [item for item in spans
                      if item.get("attributes", {}).get("card_kind") == kind
                      or (item["name"].startswith("card.") and item["name"].endswith("." + str(kind)))]
        phases, duration, children = _card_phases(card_spans, origin)
        image = result.get("path")
        reference = result.get("reference")
        original = result.get("original")
        review_row = reviews.get(kind) or {}
        issues = [item for item in (qa.get("issues") or [])
                  if item.get("kind") == kind or item.get("card_kind") == kind]
        if result:
            status = "done"
        elif manifest_status == "running" and index == len(rendered):
            status = "running"
        elif manifest_status == "failed" and index >= len(rendered):
            status = "failed"
        else:
            status = "pending"
        if not duration:
            span = next((item for item in spans if item["name"] == "render_card"
                         and item.get("attributes", {}).get("kind") == kind), None)
            duration = span["duration_ms"] if span else None
        cards.append({
            "kind": kind,
            "label": CARD_LABELS.get(kind, kind),
            "title": spec.get("title") or CARD_LABELS.get(kind, kind),
            "lines": spec.get("lines") or [],
            "fact_ids": spec.get("fact_ids") or [],
            "asset_id": spec.get("asset_id"),
            "status": status,
            "duration_ms": duration,
            "phases": phases,
            "phase_children": children,
            "attempts": attempts.get(kind, 0) if isinstance(attempts, dict) else 0,
            "review": review_row or None,
            "qa_issues": issues,
            "image": image,
            "image_url": None,
            "reference": reference,
            "original": original,
            "files": [item for item in artifacts if item.get("card_kind") == kind],
        })
    return cards


def _timeline(spans, t0):
    items = []
    for span in spans:
        if span["name"] not in TIMELINE_NAMES and _phase_for_span(span["name"]) is None:
            continue
        if _phase_for_span(span["name"]) is not None and span["name"] == "render.typeset":
            pass
        items.append({
            "name": span["name"],
            "lane": _step_for_span(span["name"]) or "overview",
            "status": span["status"],
            "start_ms": round(max(0.0, (span["start"] - t0).total_seconds() * 1000), 1),
            "duration_ms": span["duration_ms"],
            "card_kind": span["attributes"].get("card_kind") or span["attributes"].get("kind"),
        })
    return items


def build_view(root: Path, run_id: str, *, read_only=False):
    manifest = _load_manifest(root)
    now = datetime.now(timezone.utc)
    records, source = _load_events(root)
    spans = _spans(records, now)
    t0 = min((item["start"] for item in spans), default=None)
    artifacts = _scan_artifacts(root, run_id)
    plan = _read_json(root / "effective-plan.json", {}) or _read_json(root / "plan.json", {}) or {}
    cards = _build_cards(root, manifest, plan, spans, artifacts, origin=t0)
    statuses = _step_statuses(root, manifest, spans, cards)
    if manifest.get("status") == "complete":
        # Optional work such as a composite backdrop may fail without failing the run.
        statuses = {key: "done" if value == "failed" else value for key, value in statuses.items()}
    product = _read_json(root / "product.json", {}) or {}
    qa = _read_json(root / "qa.json", {}) or {}
    review = _read_json(root / "visual-review.json", {}) or {}
    meta = _read_json(root / "run.json", {}) or {}
    config = dict(meta.get("config") or {})
    config.setdefault("analysis", manifest.get("analysis"))
    config.setdefault("renderer", manifest.get("renderer"))
    config.setdefault("photo_for", manifest.get("photo_for") or [])
    config.setdefault("visual_review", bool(manifest.get("visual_review")))
    config.setdefault("review_retries", manifest.get("review_retries"))
    if not config.get("model"):
        config["model"] = manifest.get("reasoning_model") or None
    if not config.get("sku") and isinstance(product.get("sku"), dict):
        config["sku"] = product["sku"].get("id")
    if not config.get("offer"):
        config["offer"] = product.get("offer_id")
    steps = []
    for index, (step, label, description) in enumerate(STEP_DEFS):
        events = [item for item in spans if _step_for_span(item["name"]) == step]
        duration = sum(item["duration_ms"] for item in events if item["name"] == step) or None
        if step == "render_card":
            duration = sum(item["duration_ms"] for item in spans if item["name"] == "card.total") or None
        step_files = [item for item in artifacts if item["step"] == step]
        steps.append({
            "id": step,
            "index": index,
            "label": label,
            "description": description,
            "status": statuses[step],
            "duration_ms": duration,
            "span_count": len(events),
            "cache_status": next((item["attributes"].get("cache_status") for item in events
                                  if item["attributes"].get("cache_status")), None),
            "metrics": _step_metrics(root, manifest, step, cards),
            "files": step_files,
        })
    warnings = []
    if not records:
        warnings.append("该归档没有本地计时事件，无法显示真实耗时；状态与产物仍可查看。")
    if manifest.get("status") == "running":
        warnings.append("流水线正在运行，页面会自动刷新。")
    if manifest.get("status") == "failed" or meta.get("status") == "failed":
        warnings.append("流水线执行失败：" + str(meta.get("error") or manifest.get("error") or "未知错误"))
    if read_only:
        warnings.append("示例归档是只读快照，不能作为新任务的输出目录。")
    if review.get("status") in ("pending", "unavailable"):
        warnings.append("视觉复核状态：" + str(review.get("status")))
    if manifest.get("analysis") == "model" and not (os.environ.get("REASONING_MODEL") or config.get("model")):
        warnings.append("model 分析模式需要配置 REASONING_MODEL，或在启动任务时选择模型。")
    if manifest.get("renderer") == "nervgate" and not (os.environ.get("IMAGE_MODEL") or config.get("image_model")):
        warnings.append("云端渲染需要配置 IMAGE_MODEL，或在启动任务时填写生图模型。")
    timeline = _timeline(spans, t0) if t0 else []
    for card in cards:
        if card["image"]:
            card["image_url"] = f"/api/runs/{run_id}/file?path=" + quote(card["image"], safe="")
    duration = sum(item["duration_ms"] for item in spans if item["name"] == "ozon.run")
    if not duration and spans:
        duration = max((item["start"].timestamp() + item["duration_ms"] / 1000 for item in spans), default=0)
        duration = max(0.0, (duration - t0.timestamp()) * 1000) if duration else None
    return {
        "run_id": run_id,
        "read_only": read_only,
        "status": manifest.get("status") or meta.get("status") or ("complete" if manifest.get("finished_at") else "unknown"),
        "created_at": _iso_mtime(root / "manifest.json") or meta.get("created_at"),
        "updated_at": _now(),
        "duration_ms": round(duration, 1) if duration else None,
        "events_available": bool(records),
        "events_source": source,
        "config": config,
        "input": {
            "title": product.get("title") or (config.get("title") or ""),
            "offer": product.get("offer_id"),
            "sku": product.get("sku"),
            "summary": _input_summary(_read_json(root / "collector.json", []))[:3],
            "evidence": _evidence_summary(_read_json(root / "evidence.json")),
        },
        "steps": steps,
        "cards": cards,
        "timeline": timeline,
        "files": artifacts,
        "qa": {"passed": qa.get("passed"), "issues": qa.get("issues") or []},
        "review": {"status": review.get("status"), "model": review.get("model"),
                   "pending": review.get("pending") or [], "cards": review.get("cards") or []},
        "warnings": warnings,
        "manifest": {
            "status": manifest.get("status"),
            "analysis": manifest.get("analysis"),
            "renderer": manifest.get("renderer"),
            "photo_for": manifest.get("photo_for") or [],
            "visual_review": bool(manifest.get("visual_review")),
            "review_retries": manifest.get("review_retries"),
            "started_at": manifest.get("started_at"),
            "finished_at": manifest.get("finished_at"),
            "error": manifest.get("error"),
        },
        "version": "|".join(str(item) for item in (
            _mtime(root / "manifest.json"), _mtime(root / ".state" / "events.jsonl"),
            _mtime(root / ".state" / "timing.jsonl"), _mtime(root / "run.json"),
        )),
    }


def _run_root(runs_dir: Path, run_id: str):
    if not RUN_ID.match(run_id or ""):
        raise ValueError("Invalid run id")
    if run_id in SAMPLE_RUNS:
        sample, sub = SAMPLE_RUNS[run_id]
        root = ROOT / "samples" / sample / sub
        if not (root / "manifest.json").is_file():
            raise FileNotFoundError(run_id)
        return root, True
    root = runs_dir / run_id
    if not root.is_dir():
        raise FileNotFoundError(run_id)
    return root, False


def _samples():
    result = []
    base = ROOT / "samples"
    if not base.is_dir():
        return result
    for path in sorted(base.iterdir()):
        if not path.is_dir() or not (path / "run" / "manifest.json").is_file():
            continue
        run_id = "sample-" + path.name
        if run_id not in SAMPLE_RUNS:
            continue
        manifest = _load_manifest(path / "run")
        input_dir = path / "input"
        collector = next((item for item in sorted(input_dir.glob("*.json")) if item.name != "evidence.json"), None) if input_dir.is_dir() else None
        result.append({
            "run_id": run_id,
            "name": path.name,
            "title": _read_json(path / "run" / "product.json", {}).get("title") or path.name,
            "cards": len(manifest.get("rendered") or []),
            "status": manifest.get("status") or "unknown",
            "updated_at": _iso_mtime(path / "run" / "manifest.json"),
            "read_only": True,
            "input_available": collector is not None,
            "evidence_available": (input_dir / "evidence.json").is_file(),
        })
    return result


def _model_catalog():
    base = os.environ.get("REASONING_BASE_URL", "")
    host = urlsplit(base).hostname or ""
    configured = os.environ.get("REASONING_MODEL", "").strip()
    suggestions = []
    if "moonshot" in host or "kimi" in host:
        suggestions = [("kimi-k2.5", "Kimi K2.5（Moonshot）"), ("kimi-k2-thinking", "Kimi K2 Thinking")]
    elif "astra" in host:
        suggestions = [("astra-3", "Astra 3")]
    elif "nervgate" in host:
        suggestions = [("k3.1-pro", "k3.1-pro（NervGate 示例）"), ("gpt-5.2", "GPT-5.2（NervGate）")]
    models = [{"id": item, "label": label, "source": "suggested"} for item, label in suggestions]
    if configured and all(item["id"] != configured for item in models):
        models.insert(0, {"id": configured, "label": f"{configured}（环境默认）", "source": "env"})
    image_models = []
    for item in (os.environ.get("IMAGE_MODEL", "").strip(), os.environ.get("COMFYUI_MODEL", "").strip()):
        if item and item not in image_models:
            image_models.append(item)
    return {
        "models": models,
        "configured_model": configured or None,
        "provider_host": host or None,
        "image_models": image_models,
        "image_model": imagegen.model_name() or None,
        "image_provider": imagegen.provider(),
        "image_ready": imagegen.has_key(),
        "reasoning_ready": bool(os.environ.get("REASONING_BASE_URL") and os.environ.get("REASONING_API_KEY")),
        "runs_dir": str(DEFAULT_RUNS),
        "samples": _samples(),
    }


def inspect_payload(collector, evidence=None):
    if not isinstance(collector, (dict, list)):
        raise ValueError("collector 必须是一个 JSON 对象或数组")
    if isinstance(collector, list) and not collector:
        raise ValueError("collector 数组不能为空")
    offers = _input_summary(collector)
    if not offers:
        raise ValueError("collector 中没有可用的 offer")
    if not offers[0]["skus"]:
        raise ValueError("collector 中没有可用的 SKU（skuList）")
    if evidence is not None and not isinstance(evidence, dict):
        raise ValueError("evidence 必须是一个 JSON 对象")
    return {
        "offers": offers,
        "evidence": _evidence_summary(evidence),
        "collector_sha256": _sha(json.dumps(collector, ensure_ascii=False, sort_keys=True).encode()),
    }


class RunStore:
    def __init__(self, runs_dir: Path, *, executor=None, open_browser=False):
        self.runs_dir = Path(runs_dir).resolve()
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self._records = {}
        self._lock = threading.Lock()
        self._executor = executor

    # ---- creation -----------------------------------------------------
    def create(self, body):
        if not isinstance(body, dict):
            raise ValueError("请求体必须是 JSON 对象")
        collector = body.get("collector")
        evidence = body.get("evidence")
        if collector is None:
            raise ValueError("缺少 collector JSON")
        if evidence == {}:
            evidence = None
        summary = inspect_payload(collector, evidence)
        offers = summary["offers"]
        offer_id = str(body.get("offer") or offers[0]["offer_id"]).strip()
        selected = next((item for item in offers if str(item["offer_id"]) == offer_id), None)
        if selected is None:
            raise ValueError(f"collector 中找不到 offer {offer_id}")
        sku = str(body.get("sku") or (selected["skus"][0]["id"] if selected["skus"] else "")).strip()
        if not sku:
            raise ValueError("缺少 SKU")
        if selected["skus"] and sku not in {item["id"] for item in selected["skus"]}:
            raise ValueError(f"offer {offer_id} 中没有 SKU {sku}")
        analysis = str(body.get("analysis") or "model")
        if analysis not in ("evidence", "model"):
            raise ValueError("analysis 只能是 evidence 或 model")
        renderer = str(body.get("renderer") or "nervgate")
        if renderer not in ("local", "nervgate"):
            raise ValueError("renderer 只能是 local 或 nervgate")
        photo_for = body.get("photo_for") or []
        if not isinstance(photo_for, list):
            raise ValueError("photo_for 必须是数组")
        photo_for = [str(item) for item in photo_for if str(item) in CARD_KINDS]
        visual_review = bool(body.get("visual_review"))
        try:
            retries = int(body.get("review_retries", 3))
        except (TypeError, ValueError):
            raise ValueError("review_retries 必须是整数") from None
        retries = max(0, min(10, retries))
        model = str(body.get("model") or "").strip() or None
        image_model = str(body.get("image_model") or "").strip() or None
        image_provider = str(body.get("image_provider") or "").strip().lower() or None
        if image_provider and image_provider not in imagegen.PROVIDERS:
            raise ValueError(f"未知生图提供方 {image_provider}")
        if analysis == "model" and not (model or os.environ.get("REASONING_MODEL")):
            raise ValueError("model 分析模式必须选择 LLM 模型，或配置 REASONING_MODEL")
        if renderer == "nervgate" and not (image_model or os.environ.get("IMAGE_MODEL")):
            raise ValueError("云端渲染必须填写生图模型，或配置 IMAGE_MODEL")

        run_id = f"{_stamp()}-{secrets.token_hex(2)}"
        root = self.runs_dir / run_id
        input_dir = root / "input"
        input_dir.mkdir(parents=True)
        collector_bytes = json.dumps(collector, ensure_ascii=False, indent=2).encode()
        evidence_bytes = json.dumps(evidence, ensure_ascii=False, indent=2).encode() if evidence is not None else None
        (input_dir / "collector.json").write_bytes(collector_bytes)
        if evidence_bytes is not None:
            (input_dir / "evidence.json").write_bytes(evidence_bytes)
        args = self._args(
            root, input_dir / "collector.json", input_dir / "evidence.json" if evidence_bytes else None,
            offer_id, sku, analysis, renderer, photo_for, visual_review, retries,
        )
        try:
            run._inputs(args, collector_bytes, evidence_bytes)
        except ValueError as exc:
            shutil.rmtree(root, ignore_errors=True)
            if evidence_bytes is not None and str(exc).startswith("Missing or out-of-root file"):
                raise ValueError(
                    "evidence.json 引用的本地素材缺失。网页上传目前只接收 JSON；"
                    "证据模式请使用内置 WPT 示例，或把素材放到服务端可读的目录后再运行。"
                ) from exc
            raise
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
        config = {
            "model": model,
            "image_model": image_model,
            "image_provider": image_provider,
            "analysis": analysis,
            "renderer": renderer,
            "photo_for": photo_for,
            "visual_review": visual_review,
            "review_retries": retries,
            "offer": offer_id,
            "sku": sku,
            "title": selected.get("title"),
            "source": "upload",
        }
        return self._start(run_id, root, args, config)

    def create_sample(self, run_id):
        if run_id not in SAMPLE_RUNS:
            raise FileNotFoundError(run_id)
        sample, _ = SAMPLE_RUNS[run_id]
        sample_dir = ROOT / "samples" / sample
        input_dir = sample_dir / "input"
        collector = next((item for item in sorted(input_dir.glob("*.json")) if item.name != "evidence.json"), None) if input_dir.is_dir() else None
        evidence = input_dir / "evidence.json"
        if collector is None:
            raise FileNotFoundError("sample input")
        if not evidence.is_file():
            raise ValueError("该示例没有 evidence.json，无法离线运行；请先上传 collector 并配置模型。")
        new_id = f"{_stamp()}-{secrets.token_hex(2)}"
        root = self.runs_dir / new_id
        root.mkdir(parents=True)
        args = self._args(root, collector.resolve(), evidence.resolve(), None, None,
                          "evidence", "local", [], False, 0)
        collector_bytes = collector.read_bytes()
        evidence_bytes = evidence.read_bytes()
        parsed = json.loads(collector_bytes)
        rows = parsed if isinstance(parsed, list) else [parsed]
        offer_id = str((rows[0] or {}).get("offerId") or "") or None
        skus = (rows[0] or {}).get("skuList") or []
        sku = None
        for item in skus:
            if isinstance(item, dict):
                sku = str(item.get("_skuId") or item.get("skuId") or item.get("id") or item.get("name") or "") or None
                if sku:
                    break
        args.offer = offer_id
        args.sku = sku
        try:
            run._inputs(args, collector_bytes, evidence_bytes)
        except ValueError as exc:
            shutil.rmtree(root, ignore_errors=True)
            if evidence_bytes is not None and str(exc).startswith("Missing or out-of-root file"):
                raise ValueError(
                    "evidence.json 引用的本地素材缺失。网页上传目前只接收 JSON；"
                    "证据模式请使用内置 WPT 示例，或把素材放到服务端可读的目录后再运行。"
                ) from exc
            raise
        except Exception:
            shutil.rmtree(root, ignore_errors=True)
            raise
        config = {
            "model": None, "image_model": None, "image_provider": None,
            "analysis": "evidence", "renderer": "local", "photo_for": [],
            "visual_review": False, "review_retries": 0,
            "offer": offer_id, "sku": sku, "title": _read_json(sample_dir / "run" / "product.json", {}).get("title"),
            "source": "sample", "sample": sample,
        }
        return self._start(new_id, root, args, config)

    def _args(self, root, input_path, evidence_path, offer, sku, analysis, renderer, photo_for,
              visual_review, retries):
        return argparse.Namespace(
            command="run", input=Path(input_path), evidence=Path(evidence_path) if evidence_path else None,
            offer=offer, url=None, sku=sku, out=root,
            analysis=analysis, renderer=renderer, photo_for=photo_for,
            visual_review=visual_review, review_retries=retries,
            timing=root / ".state" / "timing.jsonl",
            timing_metadata=root / ".state" / "timing-metadata.json",
            progress=root / ".state" / "events.jsonl",
            allow_input=True,
        )

    def _start(self, run_id, root, args, config):
        meta = {
            "run_id": run_id,
            "created_at": _now(),
            "status": "running",
            "config": config,
            "pid": os.getpid(),
        }
        write_json(root / "run.json", meta)
        meta_path = root / ".state" / "timing-metadata.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(meta_path, {"offer": config.get("offer"), "sku": config.get("sku"),
                               "title": config.get("title"), "source": config.get("source")})
        with self._lock:
            self._records[run_id] = {"meta": meta, "root": root, "args": args}
        thread = threading.Thread(target=self._thread, args=(run_id, root, args, config), daemon=True)
        thread.start()
        return _view_from_root(root, run_id)

    def _thread(self, run_id, root, args, config):
        started = time.time()
        status, error = "complete", None
        try:
            if self._executor is not None:
                manifest = self._executor(args, root)
            else:
                with llm.model_override(config.get("model")), imagegen.overrides(
                        provider=config.get("image_provider"), model=config.get("image_model")):
                    manifest = run.execute(args)
            status = (manifest or {}).get("status") or "complete"
            if status == "failed":
                error = (manifest or {}).get("error")
        except Exception as exc:  # noqa: BLE001 - surfaced to the UI
            status, error = "failed", f"{type(exc).__name__}: {exc}"
            traceback.print_exc()
        finally:
            meta = dict(self._records.get(run_id, {}).get("meta") or {})
            meta.update({"status": status, "error": error, "finished_at": _now(),
                         "duration_ms": round((time.time() - started) * 1000, 1)})
            try:
                write_json(root / "run.json", meta)
            except OSError:
                pass
            with self._lock:
                if run_id in self._records:
                    self._records[run_id]["meta"] = meta

    # ---- reads --------------------------------------------------------
    def config(self):
        return _model_catalog()

    def list(self):
        rows = {item["run_id"]: item for item in _samples()}
        if self.runs_dir.is_dir():
            for path in sorted(self.runs_dir.iterdir(), key=lambda item: item.name, reverse=True):
                if not path.is_dir() or path.is_symlink() or not RUN_ID.match(path.name):
                    continue
                manifest = _load_manifest(path)
                meta = _read_json(path / "run.json", {}) or {}
                if not manifest and not meta:
                    continue
                rows[path.name] = {
                    "run_id": path.name,
                    "name": path.name,
                    "title": (_read_json(path / "product.json", {}) or {}).get("title") or "",
                    "cards": len(manifest.get("rendered") or []),
                    "status": meta.get("status") or manifest.get("status") or "unknown",
                    "updated_at": meta.get("created_at") or _iso_mtime(path / "manifest.json"),
                    "read_only": False,
                    "input_available": True,
                    "evidence_available": (path / "input" / "evidence.json").is_file(),
                }
        return sorted(rows.values(), key=lambda item: item.get("updated_at") or "", reverse=True)

    def view(self, run_id):
        root, read_only = _run_root(self.runs_dir, run_id)
        return _view_from_root(root, run_id), root, read_only

    def file_path(self, run_id, rel):
        root, _ = _run_root(self.runs_dir, run_id)
        rel = unquote(str(rel or "")).replace("\\", "/")
        if not rel or rel.startswith("/") or ".." in Path(rel).parts:
            raise ValueError("Invalid file path")
        path = (root / rel).resolve()
        root = root.resolve()
        if path != root and root not in path.parents:
            raise ValueError("Invalid file path")
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError(rel)
        return path


def _view_from_root(root, run_id):
    return build_view(root, run_id)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, store: RunStore):
        self.store = store
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        # Browsers routinely abandon image requests while navigating; those are
        # not application errors and would otherwise flood the server log.
        error = sys.exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    server_version = "OzonPipeline/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[web] " + (fmt % args) + "\n")

    def _json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _text(self, status, text, content_type="text/plain; charset=utf-8"):
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, message):
        self._json(status, {"error": str(message)})

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ValueError("请求体过大（上限 16 MB）")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode())
        except (UnicodeDecodeError, ValueError):
            raise ValueError("请求体不是合法 JSON") from None

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlsplit(self.path)
        parts = [unquote(item) for item in parsed.path.split("/") if item]
        try:
            if not parts:
                return self._static("index.html")
            if parts[0] == "static":
                return self._static("/".join(parts[1:]))
            if parts[0] == "favicon.ico":
                self.send_response(204)
                self.end_headers()
                return
            if parts[0] != "api":
                return self._static("index.html")
            if parts[1:] == ["config"]:
                return self._json(200, self.server.store.config())
            if parts[1:] == ["runs"]:
                return self._json(200, {"runs": self.server.store.list()})
            if parts[1:] == ["samples"]:
                return self._json(200, {"samples": _samples()})
            if len(parts) >= 3 and parts[1] == "runs":
                run_id = parts[2]
                if len(parts) == 3:
                    view, _, _ = self.server.store.view(run_id)
                    return self._json(200, view)
                if len(parts) == 4 and parts[3] == "file":
                    rel = (parse_qs(parsed.query).get("path") or [""])[0]
                    path = self.server.store.file_path(run_id, rel)
                    return self._send_file(path)
                if len(parts) == 4 and parts[3] == "events":
                    view, root, _ = self.server.store.view(run_id)
                    records, _ = _load_events(root)
                    return self._json(200, {"events": records})
            return self._error(404, "Not found")
        except FileNotFoundError:
            return self._error(404, "Not found")
        except (ValueError, PermissionError) as exc:
            return self._error(400, exc)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._error(500, f"{type(exc).__name__}: {exc}")

    def do_POST(self):  # noqa: N802
        parsed = urlsplit(self.path)
        parts = [unquote(item) for item in parsed.path.split("/") if item]
        try:
            if parts == ["api", "inspect"]:
                body = self._body()
                return self._json(200, inspect_payload(body.get("collector"), body.get("evidence")))
            if parts == ["api", "runs"]:
                body = self._body()
                view = self.server.store.create(body)
                return self._json(201, view)
            if len(parts) == 4 and parts[:2] == ["api", "samples"] and parts[3] == "run":
                self._body()
                view = self.server.store.create_sample(parts[2])
                return self._json(201, view)
            return self._error(404, "Not found")
        except FileNotFoundError:
            return self._error(404, "Not found")
        except (ValueError, PermissionError) as exc:
            return self._error(400, exc)
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self._error(500, f"{type(exc).__name__}: {exc}")

    def _static(self, name):
        name = unquote(name).lstrip("/")
        if not name or name.endswith("/"):
            name += "index.html"
        if ".." in Path(name).parts or name.startswith("."):
            return self._error(404, "Not found")
        path = (STATIC / name).resolve()
        if STATIC.resolve() not in path.parents and path != STATIC.resolve():
            return self._error(404, "Not found")
        if not path.is_file():
            return self._error(404, "Not found")
        body = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache" if path.suffix == ".html" else "max-age=60")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path):
        body = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True



def serve(host="127.0.0.1", port=8765, runs=None, open_browser=True):
    runs_dir = Path(runs).expanduser().resolve() if runs else DEFAULT_RUNS
    store = RunStore(runs_dir)
    try:
        httpd = Server((host, int(port)), store)
    except OSError as exc:
        raise OSError(f"无法监听 {host}:{port}（{exc}）。换一个 --port 再试。") from exc
    actual = httpd.server_address[1]
    display_host = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    url = f"http://{display_host}:{actual}/"
    print(f"Ozon pipeline viewer: {url}")
    print(f"Archive directory:   {runs_dir}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("Warning: the server has no authentication; only use it on a trusted network.", file=sys.stderr)
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        httpd.server_close()
