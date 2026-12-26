"""Run one collector export through evidence-based planning, rendering and review."""
from __future__ import annotations

import os
import argparse
import contextlib
import hashlib
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict
from urllib.parse import urlsplit

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from . import tracing
from .langfuse_startup import startup_tracing
from .imagegen import generate_image, provider as image_provider
from .planning import CARD_RULES, legal_asset_roles, make_plan, source_evidence_issues
from .product import prepare_product
from .quality import card_heading, check_set, review_images
from .render import render_card
from .review_retry import (
    DEFAULT_RETRIES, load_attempts, prepare_attempt, record_outcomes, restore_attempts, retry_plan, save_attempts,
)
from .storage import locked, write_bytes, write_json


def parser():
    command = argparse.ArgumentParser(prog="python -m pipeline")
    commands = command.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="Review the final images in a completed output directory")
    review.add_argument("--out", type=Path, required=True)
    run = commands.add_parser("run", help="Generate an Ozon image set")
    run.add_argument("--input", type=Path, required=True, help="Collector export JSON")
    run.add_argument("--sku", required=True)
    selection = run.add_mutually_exclusive_group()
    selection.add_argument("--offer", help="1688 offer ID")
    selection.add_argument("--url", help="1688 offer URL corresponding to the collector export")
    run.add_argument("--evidence", type=Path)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--analysis", choices=("evidence", "model"), default="model")
    run.add_argument("--renderer", choices=("local", "nervgate"), default="nervgate")
    run.add_argument("--photo-for", action="append", default=[], metavar="KIND[=ASSET_ID]",
                     help="Typeset the planned supplier photo or a verified alternate for this card (repeatable)")
    run.add_argument("--visual-review", action="store_true")
    serve = commands.add_parser("serve", help="Open the local pipeline viewer")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--runs", type=Path, help="Directory for web-created runs (default: outputs/web)")
    serve.add_argument("--no-open", action="store_true", help="Do not open a browser tab")
    for route in (run, review):
        route.add_argument("--review-retries", type=int, default=DEFAULT_RETRIES, metavar="N",
                           help="Maximum cumulative corrections per card (default 3, 0 for audit only)")
    for route in (command, run, review):
        route.add_argument("--trace", action=argparse.BooleanOptionalAction, default=argparse.SUPPRESS,
                           help="Enable or disable Langfuse tracing for this command")
        route.add_argument("--timing", type=Path, default=argparse.SUPPRESS,
                           help="Write local timing JSONL to this path (independent of Langfuse)")
        route.add_argument("--timing-metadata", type=Path, default=argparse.SUPPRESS,
                           help="JSON object containing non-sensitive experiment metadata")
    return command


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _local(root, relative):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise ValueError(f"Expected a relative file path: {relative!r}")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Missing or out-of-root file: {relative}")
    return path


def _offer(url):
    parts = urlsplit(url)
    match = re.fullmatch(r"/offer/(\d+)\.html", parts.path)
    if (parts.scheme not in ("http", "https") or parts.hostname != "detail.1688.com" or
            parts.username is not None or parts.password is not None or parts.port is not None or not match):
        raise ValueError("Expected a detail.1688.com/offer/<id>.html product URL")
    return match[1]


def _inputs(args, input_bytes, evidence_bytes):
    raw = json.loads(input_bytes.decode("utf-8-sig"))
    offer = _offer(args.url) if args.url else args.offer
    rows = raw if isinstance(raw, list) else [raw]
    selected = [r for r in rows if isinstance(r, dict) and (offer is None or str(r.get("offerId")) == offer)]
    if len(selected) != 1:
        raise ValueError("Select one unique 1688 offer from the collector export")
    row = selected[0]
    if _offer(row.get("sourceUrl", "")) != str(row.get("offerId")):
        raise ValueError("Collector offer ID and source URL disagree")
    evidence = json.loads(evidence_bytes.decode("utf-8-sig")) if evidence_bytes is not None else None
    base = (args.evidence or args.input).resolve().parent
    local_hashes = {}
    if evidence is not None:
        if not isinstance(evidence, dict):
            raise ValueError("Evidence must be a JSON object")
        for asset in evidence.get("assets", []):
            file = asset["file"]
            local_hashes[file] = _sha(_local(base, file).read_bytes())
    fingerprint = {"collector_sha256": _sha(input_bytes), "sku": args.sku, "offer": str(row["offerId"]),
                   "analysis": args.analysis, "renderer": args.renderer, "local_assets_sha256": local_hashes,
                   "evidence_sha256": _sha(evidence_bytes) if evidence_bytes is not None else None}
    return base, fingerprint


ROLE_PROMPTS = {
    "hero": "Show the entire selected product in a quiet studio, filling most of the frame with a clear silhouette and soft even light.",
    "detail": "Use the close-up and crop shown in the reference; fill the frame with that exact visible surface or detail so its texture is unmistakable.",
    "benefit": "Stage one concrete product photograph that makes the stated benefit directly visible (for example the texture, the contents or the size in a hand), never an abstract or empty backdrop.",
    "function": "Present the supported use exactly as pictured, with the product in the position and action shown; do not invent a mechanism, performance effect or extra hands.",
    "dimensions": "Show the measured object straight on and filling the frame, without perspective exaggeration, arrows, rulers or scales.",
    "scene": "Retain the authentic use environment, scale, objects and action visible in the source photo, with the product clearly recognisable in place.",
}


def _prompt(product, card):
    localization = ""
    if image_provider() != "nervgate":
        localization = (
            " Any lettering visible in the finished photograph must be Russian Cyrillic. Absolutely no Chinese "
            "characters (Han script) anywhere in the image. Erase every Chinese promotional banner, price tag, "
            "contact detail and marketplace mark from the reference instead of reproducing it; never invent Chinese "
            "lettering. Remove Chinese company names, factory names and production place names, and never include "
            "references such as '1688', 'Made in China', 'Tmall' or 'Taobao'. Do not translate Chinese wording into "
            "Chinese-style banners: background areas that held such text become plain neutral surface. "
        )
    return (
        "Create a realistic editorial e-commerce photograph from the single attached selected-SKU reference. "
        + ROLE_PROMPTS[card["kind"]] +
        " The frame must clearly contain the product itself; never return an empty scene, a plain backdrop or a "
        "background-only image. Preserve the exact colour, silhouette, material appearance, structure, quantity, "
        "orientation, existing print, symbols, lettering, patterns, logos and numbers exactly as photographed. "
        "Do not add accessories, pieces or printed matter. Keep the subject comfortably inside the frame, centred "
        "in the upper half with space around it, on a simple neutral background consistent with the reference. "
        "Leave the lower quarter quiet for later typesetting. No overlaid text, graphic labels, watermarks, banners "
        "or Chinese marketplace artwork. Product markings on the actual object must remain. The staging should make "
        "the verified points below visually evident without writing them; selected SKU and verified copy describe "
        "the subject, do not draw this copy: " + localization +
        json.dumps({"sku": product["sku"], "title": card["title"], "facts": card["lines"]}, ensure_ascii=False)
    )


def _verified(root, relative, expected_hash):
    path = _local(root, relative)
    if _sha(path.read_bytes()) != expected_hash:
        raise ValueError(f"Cached artifact changed: {relative}. Use a new output directory")
    return path


def _check_cached_model(root, model):
    cache_file = root / ".state" / "cache.json"
    cache = _read(cache_file) if cache_file.is_file() else {}
    if "plan" in cache:
        plan = _read(_verified(root, "plan.json", cache["plan"]))
        if plan.get("reasoning_model") == model:
            return
    elif not (root / "plan.json").is_file():
        return
    # Reject before replacing any published metadata so the historical review route remains available.
    state = root / ".state"
    paid_operations = any(state.glob("*operations/*/state.json"))
    saved_reports = any(root.glob("*visual-evidence/*.png"))
    if cache.get("cloud_originals") or paid_operations or saved_reports:
        raise ValueError(f"Existing image operations belong to a plan with different or unknown reasoning-model "
                         f"provenance. Use a new output directory for {model}, or review this archive.")
    if "plan" in cache:
        del cache["plan"]
        write_json(cache_file, cache)


@dataclass(frozen=True)
class RunContext:
    root: Path
    request_review: bool
    supplier_dir: Path | None = None
    reasoning_model: str | None = None
    review_retries: int = DEFAULT_RETRIES

    def __post_init__(self):
        if self.review_retries < 0:
            raise ValueError("--review-retries must be nonnegative")

    @property
    def cache_file(self):
        return self.root / ".state" / "cache.json"


class AgentState(TypedDict, total=False):
    command: Literal["run", "review"]
    cache: dict
    manifest: dict
    product: dict
    original_plan: dict
    effective_plan: dict
    photo_for: dict
    review: dict


def _load_product(state: AgentState, runtime: Runtime[RunContext]):
    ctx = runtime.context
    root = ctx.root
    cache = _read(ctx.cache_file) if ctx.cache_file.is_file() else {}
    tracing.annotate(metadata={"cache_status": "hit" if "product" in cache else "miss"})
    if "product" in cache:
        product = _read(_verified(root, "product.json", cache["product"]))
        for asset in product["assets"]:
            _verified(root, asset["path"], cache["materials"][asset["id"]])
    else:
        print("Preparing selected SKU and source images…", flush=True)
        signature = state["manifest"]["input"]
        raw = _read(root / "collector.json")
        evidence = _read(root / "evidence.json") if signature["evidence_sha256"] is not None else None
        product = prepare_product(raw, signature["sku"], ctx.supplier_dir, root / "materials",
                                  offer=signature["offer"], evidence=evidence)
        materials = {a["id"]: _sha(_local(root, a["path"]).read_bytes()) for a in product["assets"]}
        write_json(root / "product.json", product)
        cache.update(product=_sha((root / "product.json").read_bytes()), materials=materials)
        write_json(ctx.cache_file, cache)
    manifest = dict(state["manifest"], offer_id=product["offer_id"], source_url=product["source_url"],
                    sku=product["sku"], selection_reason=product["selection_reason"])
    write_json(root / "manifest.json", manifest)
    return {"product": product, "cache": cache, "manifest": manifest}


def _plan_cards(state: AgentState, runtime: Runtime[RunContext]):
    ctx = runtime.context
    root, cache, product = ctx.root, dict(state["cache"]), state["product"]
    mode = state["manifest"]["analysis"]
    tracing.annotate(metadata={"cache_status": "hit" if "plan" in cache else "miss"})
    plan = None
    if "plan" in cache:
        plan = _read(_verified(root, "plan.json", cache["plan"]))
        issues = source_evidence_issues(product, plan, root)
        if issues:
            tracing.timing_annotate(metadata={"cache_status": "miss"})
            operations = root / ".state" / "operations"
            if cache.get("cloud_originals") or any(operations.glob("*/state.json")):
                raise ValueError(f"Cached plan has unverified Image 2.5 source evidence and existing cloud "
                                 f"operations; use a new output directory. {issues[0][1]}")
            # Mark the old plan stale before replacement so an interrupted write retries planning.
            del cache["plan"]
            write_json(ctx.cache_file, cache)
            plan = None
    if plan is None:
        print(f"Planning Russian cards ({mode})…", flush=True)
        plan = make_plan(product, root, mode=mode)
        issues = source_evidence_issues(product, plan, root)
        if issues:
            raise ValueError(f"Plan failed Image 2.5 source verification: {issues[0][1]}")
        if ctx.reasoning_model is not None:
            plan = dict(plan, reasoning_model=ctx.reasoning_model)
        write_json(root / "plan.json", plan)
        cache["plan"] = _sha((root / "plan.json").read_bytes())
        write_json(ctx.cache_file, cache)
    write_json(root / "facts.json", plan["facts"])
    return {"original_plan": plan, "cache": cache}


def _effective_plan(plan, product, specifications):
    overrides = {}
    by_kind = {c["kind"]: c for c in plan["cards"]}
    assets = {a["id"]: a for a in product["assets"]}
    sources = {s["id"]: s for s in product["sources"]}
    facts = {f["id"]: f for f in plan["facts"]}
    for spec in specifications:
        kind, separator, selected = spec.partition("=")
        if kind not in by_kind or (separator and not selected):
            raise ValueError(f"Invalid source photo override: {spec}")
        card = by_kind[kind]
        asset_id = selected if separator else card["asset_id"]
        if kind in overrides and overrides[kind] != asset_id:
            raise ValueError(f"Conflicting source photo overrides for {kind}")
        asset = assets.get(asset_id)
        if not asset or not legal_asset_roles(plan, asset).intersection(CARD_RULES[kind][2]):
            raise ValueError(f"Photo {asset_id} is not verified for {kind}")
        if asset_id != card["asset_id"]:
            for fact_id in card["fact_ids"]:
                bindings = {sources[i].get("asset_id") for i in facts[fact_id]["source_ids"]}
                if bindings and None not in bindings and asset_id not in bindings:
                    raise ValueError(f"Photo {asset_id} is not the evidence for {kind} fact {fact_id}")
        overrides[kind] = asset_id
    cards = [dict(c, asset_id=overrides.get(c["kind"], c["asset_id"])) for c in plan["cards"]]
    for card in cards:
        if card["kind"] == "function" and card["title"] == CARD_RULES["function"][0]:
            card["title"] = card_heading("function", card["lines"])
    return dict(plan, cards=cards), overrides


def _timing_span(name, **fields):
    """Timing spans are optional; tests replace tracing with a minimal fake."""
    factory = getattr(tracing, "timing_span", None)
    if factory is None:
        return contextlib.nullcontext()
    return factory(name, **fields)


def _render(renderer, root, product, card, asset, planned_asset, photo_for, cache, cache_file):
    kind = card["kind"]
    with _timing_span("card.reference", card_kind=kind):
        reference = _local(root, asset["path"])
        supplier_reference = reference
        localize_source = image_provider() != "nervgate"
        if localize_source:
            from .localize import localize_image
            reference = localize_image(reference, root=root, kind=kind, stage="reference")
    cloud = renderer == "nervgate" and kind not in photo_for
    raw_name = f"originals/{kind}.png"
    cached = cache.setdefault("cloud_originals", {}).get(kind)
    cache_status = ("hit" if cached else "miss") if cloud else "not_applicable"
    tracing.annotate(metadata={"cache_status": cache_status, "kind": kind, "card_kind": kind})
    operation = root / ".state" / "operations" / kind
    if cached:
        try:
            _verified(root, raw_name, cached["sha256"])
        except ValueError:
            if cached.get("model") == "composite" or not (operation / "state.json").is_file():
                raise ValueError(f"Cannot restore {kind} without its saved operation")
            with _timing_span("card.generate", card_kind=kind, cache_status="repair"):
                generate_image(cached["prompt"], _local(root, planned_asset["path"]), root / raw_name, operation)
            _verified(root, raw_name, cached["sha256"])
    prompt = _prompt(product, card)
    if cloud and not cached:
        from .composite import CompositeUnavailable, composite_kinds
        if kind in composite_kinds():
            try:
                from .composite import generate as composite_generate
                with _timing_span("card.composite", card_kind=kind):
                    state = composite_generate(kind, reference, root / raw_name,
                                               root / ".state" / "composite" / kind)
                cached = {"sha256": _sha((root / raw_name).read_bytes()), "model": state["model"],
                          "status": state["status"], "prompt": f"composite:{kind}"}
            except CompositeUnavailable as exc:
                tracing.annotate(metadata={"composite_fallback": type(exc).__name__})
        if not cached:
            with _timing_span("card.generate", card_kind=kind, cache_status=cache_status):
                state = generate_image(prompt, reference, root / raw_name, operation)
            cached = {"sha256": _sha((root / raw_name).read_bytes()), "model": state.get("model"),
                      "status": state.get("status"), "prompt": prompt}
        cache["cloud_originals"][kind] = cached
        write_json(cache_file, cache)
    if cloud:
        source = root / raw_name
        method = "composite" if cached and cached.get("model") == "composite" else image_provider()
    else:
        source = reference
        method = "source_photo"
        if not cached:
            raw_name = f"originals/{kind}-source{supplier_reference.suffix}"
            write_bytes(root / raw_name, supplier_reference.read_bytes())
    if cloud and image_provider() == "cloudflare" and (os.environ.get("CF_REPAIR") or "1").strip() != "0":
        from .cloudflare import repair_generated
        source = repair_generated(source, root=root, kind=kind)
    target = f"images/{kind}.png"
    with _timing_span("card.typeset", card_kind=kind, cache_status=cache_status):
        if localize_source:
            source = localize_image(source, root=root, kind=kind, stage="rendered",
                                    labels=[card["title"], *card["lines"]])
        metrics = render_card(card, source, root / target, cloud=cloud)
    result = {"kind": kind, "path": target, "asset_id": asset["id"], "method": method, "reference": asset["path"],
              "original": raw_name, "metrics": metrics, "sha256": _sha((root / target).read_bytes())}
    result.update(planned_asset_id=planned_asset["id"], planned_reference=planned_asset["path"])
    if cached:
        result["cloud_original"] = dict(cached, path=raw_name, reference=planned_asset["path"])
    return result


def _select_photos(state: AgentState, runtime: Runtime[RunContext]):
    root = runtime.context.root
    manifest = dict(state["manifest"], original_plan="plan.json", effective_plan="effective-plan.json")
    if runtime.context.reasoning_model is not None:
        manifest["reasoning_model"] = state["original_plan"]["reasoning_model"]
    plan, overrides = _effective_plan(state["original_plan"], state["product"], manifest["photo_for"])
    cards = plan["cards"]
    kinds = [card["kind"] for card in cards]
    if len(set(kinds)) != len(kinds) or any(kind not in CARD_RULES for kind in kinds):
        raise ValueError("Plan contains a duplicate or unknown card kind")
    write_json(root / "effective-plan.json", plan)
    write_json(root / "copy.json", [{k: c[k] for k in ("kind", "title", "lines", "fact_ids")} for c in cards])
    (root / "originals").mkdir(exist_ok=True)
    write_json(root / "manifest.json", manifest)
    return {"effective_plan": plan, "photo_for": overrides, "manifest": manifest}


def _next_card(state: AgentState) -> Literal["render_card", "quality_check"]:
    if len(state["manifest"]["rendered"]) < len(state["effective_plan"]["cards"]):
        return "render_card"
    return "quality_check"


def _render_next(state: AgentState, runtime: Runtime[RunContext]):
    ctx = runtime.context
    manifest, product, plan = state["manifest"], state["product"], state["effective_plan"]
    index = len(manifest["rendered"])
    card = plan["cards"][index]
    kind = card["kind"]
    tracing.annotate(metadata={"kind": kind, "card_number": index + 1})
    print(f"[{index + 1}/{len(plan['cards'])}] {kind}", flush=True)
    assets = {a["id"]: a for a in product["assets"]}
    asset = assets.get(card["asset_id"])
    if not asset or not legal_asset_roles(plan, asset).intersection(CARD_RULES[kind][2]):
        raise ValueError(f"Invalid selected reference for {kind}")
    planned_asset = assets[state["original_plan"]["cards"][index]["asset_id"]]
    cache = state["cache"]
    # The node's observation span is the per-card total the viewer uses as the
    # gantt lane baseline; _traced_node annotates its cache status.
    with _timing_span("card.total", card_kind=kind, card_number=index + 1):
        rendered = _render(manifest["renderer"], ctx.root, product, card, asset, planned_asset,
                           state["photo_for"], cache, ctx.cache_file)
    attempts = load_attempts(ctx.root)
    if attempts:
        rendered = restore_attempts(ctx.root, card, rendered, _local(ctx.root, rendered["path"]), attempts)
    manifest = dict(manifest, rendered=[*manifest["rendered"], rendered])
    write_json(ctx.root / "manifest.json", manifest)
    return {"manifest": manifest, "cache": cache}


def _quality_check(state: AgentState, runtime: Runtime[RunContext]):
    root = runtime.context.root
    qa = check_set(state["product"], state["effective_plan"], root, state["manifest"]["rendered"])
    write_json(root / "qa.json", qa)
    manifest = dict(state["manifest"], qa_status="passed" if qa["passed"] else "failed")
    write_json(root / "manifest.json", manifest)
    tracing.annotate(output={"qa_status": manifest["qa_status"], "issue_count": len(qa["issues"])})
    if not qa["passed"]:
        raise ValueError(f"Output failed QA: {qa['issues']}")
    return {"manifest": manifest}


def _after_qa(state: AgentState, runtime: Runtime[RunContext]) -> Literal["visual_review", "finish"]:
    ctx = runtime.context
    if ctx.request_review or (ctx.root / "visual-review.json").is_file() or (ctx.root / ".state/visual-reviews.json").is_file():
        return "visual_review"
    return "finish"


def _trace_review(review):
    """Select only fixed verdicts. Cached receipts can also contain arbitrary provider text."""
    cards = []
    for row in review.get("cards", []):
        if row["kind"] not in CARD_RULES:
            continue
        card = {"kind": row["kind"]}
        for key in ("decision", "model_decision"):
            if row.get(key) in ("review", "pass"):
                card[key] = row[key]
        checks = row.get("checks")
        if isinstance(checks, dict):
            card["checks"] = {k: checks[k] for k in ("product", "copy", "layout")
                              if checks.get(k) in ("pass", "flag", "unsure")}
        numbers = row.get("number_check")
        if isinstance(numbers, dict) and numbers.get("status") in ("not_applicable", "review", "pass"):
            card["number_check"] = {"status": numbers["status"]}
        if row.get("receipt_issue") in ("ocr_unavailable", "malformed_receipt"):
            card["receipt_issue"] = row["receipt_issue"]
        cards.append(card)
    # retry_plan generates action and automatic locally. Kind and counts can originate in the archive.
    steps = []
    for step in review["retry_plan"]:
        if step["kind"] in CARD_RULES:
            item = {k: step[k] for k in ("kind", "action", "automatic")}
            if type(step.get("attempts_used")) is int:
                item["attempts_used"] = step["attempts_used"]
            steps.append(item)
    tracing.annotate(output={"visual_review_status": review["status"], "cards": cards, "retry_plan": steps})


def _visual_review(state: AgentState, runtime: Runtime[RunContext]):
    ctx = runtime.context
    manifest = dict(state["manifest"])
    rendered = manifest["rendered"]
    ordinals = {item["kind"]: item["receipt_attempt"] for item in rendered if item.get("receipt_attempt")}
    review = review_images(state["product"], state["effective_plan"], ctx.root, manifest["rendered"],
                           cache_path=ctx.root / ".state/visual-reviews.json", request=ctx.request_review,
                           receipt_attempts=ordinals)
    attempts = load_attempts(ctx.root)
    review["retry_plan"] = retry_plan(review, rendered, attempts, ctx.review_retries)
    _trace_review(review)
    record_outcomes(ctx.root, attempts, rendered, review)
    write_json(ctx.root / "visual-review.json", review)
    manifest["visual_review_status"] = review["status"]
    manifest.pop("visual_review_reason", None)
    if "reason" in review:
        manifest["visual_review_reason"] = review["reason"]
    return {"manifest": manifest, "review": review}


def _after_review(state: AgentState, runtime: Runtime[RunContext]) -> Literal["retry_review", "finish"]:
    if (runtime.context.request_review and state["review"]["status"] == "review"
            and any(step["automatic"] for step in state["review"]["retry_plan"])):
        return "retry_review"
    return "finish"


def _retry_review(state: AgentState, runtime: Runtime[RunContext]):
    root = runtime.context.root
    review, manifest = state["review"], dict(state["manifest"])
    cards = {card["kind"]: card for card in state["effective_plan"]["cards"]}
    reports = {report["kind"]: report for report in review["cards"]}
    steps = {step["kind"]: step for step in review["retry_plan"] if step["automatic"]}
    attempts = load_attempts(root)
    start = len(attempts)
    for item in manifest["rendered"]:
        kind = item["kind"]
        if kind in steps:
            print(f"Retry {kind}: {steps[kind]['action']}", flush=True)
            attempts.append(prepare_attempt(root, cards[kind], item, _local(root, item["path"]),
                                            _local(root, item["reference"]), reports[kind], steps[kind]))
    tracing.annotate(output={"attempts": [{k: entry[k] for k in ("kind", "action", "attempt")}
                                          for entry in attempts[start:]]})
    # Publish the journal before any final changes or new provider submissions.
    save_attempts(root, attempts)
    manifest["rendered"] = [restore_attempts(root, cards[i["kind"]], i, _local(root, i["path"]), attempts)
                            for i in manifest["rendered"]]
    manifest["visual_review_status"] = "pending"
    write_json(root / "manifest.json", manifest)
    return {"manifest": manifest}


def _load_archive(state: AgentState, runtime: Runtime[RunContext]):
    root = runtime.context.root
    manifest = _read(_local(root, "manifest.json"))
    if manifest.get("status") != "complete":
        raise ValueError("Visual review requires a completed output directory")
    product = _read(_local(root, "product.json"))
    if "effective_plan" in manifest or (root / "effective-plan.json").is_file():
        plan = _read(_local(root, manifest.get("effective_plan", "effective-plan.json")))
    else:
        original = _read(_local(root, manifest.get("original_plan", "plan.json")))
        plan, _ = _effective_plan(original, product, manifest.get("photo_for", []))
    if manifest.get("sku") != product["sku"]:
        raise ValueError("Archived SKU differs from the rendered set")
    materials = {a["id"]: a["path"] for a in product["assets"]}
    cards = {card["kind"]: card for card in plan["cards"]}
    attempts = load_attempts(root)
    restored = []
    for item in manifest["rendered"]:
        final = _local(root, item["path"])
        reference = _local(root, materials[item["asset_id"]])
        if item.get("reference", materials[item["asset_id"]]) != materials[item["asset_id"]]:
            raise ValueError(f"Archived reference differs for {item['kind']}")
        # prepare_product stores each supplier photo under its SHA-256 prefix.
        digest = _sha(reference.read_bytes())
        if not reference.stem.endswith("-" + digest[:16]):
            raise ValueError(f"Archived reference digest differs for {item['kind']}")
        item = dict(item, reference=materials[item["asset_id"]])
        restored.append(restore_attempts(root, cards[item["kind"]], item, final, attempts))
    if restored != manifest["rendered"]:
        manifest.update(rendered=restored, visual_review_status="pending")
        write_json(root / "manifest.json", manifest)
    return {"product": product, "effective_plan": plan, "manifest": manifest}


def _finish(state: AgentState, runtime: Runtime[RunContext]):
    root = runtime.context.root
    manifest = dict(state["manifest"], status="complete")
    write_json(root / "manifest.json", manifest)
    print(f"Visual review: {manifest['visual_review_status']} {manifest.get('visual_review_reason', '')}".rstrip(),
          flush=True)
    for step in state.get("review", {}).get("retry_plan", []):
        print(f"{step['kind']}: {step['instruction']}", flush=True)
    if state["command"] == "run":
        print(f"Saved {len(manifest['rendered'])} cards and QA to {root}", flush=True)
    return {"manifest": manifest}


def _traced_node(name, function):
    def node(state: AgentState, runtime: Runtime[RunContext]):
        fields = {"metadata": {"cache_status": "not_applicable"}} if name == "render_card" else {}
        with tracing.observation(name, **fields):
            return function(state, runtime)
    return node


def _build_agent():
    graph = StateGraph(AgentState, context_schema=RunContext)
    for name, function in (
        ("load_product", _load_product), ("plan_cards", _plan_cards), ("select_photos", _select_photos),
        ("render_card", _render_next), ("quality_check", _quality_check), ("load_archive", _load_archive),
        ("visual_review", _visual_review), ("retry_review", _retry_review), ("finish", _finish),
    ):
        graph.add_node(name, _traced_node(name, function))
    graph.add_conditional_edges(START, lambda state: state["command"], {"run": "load_product", "review": "load_archive"})
    graph.add_edge("load_product", "plan_cards")
    graph.add_edge("plan_cards", "select_photos")
    graph.add_conditional_edges("select_photos", _next_card)
    graph.add_conditional_edges("render_card", _next_card)
    graph.add_conditional_edges("quality_check", _after_qa)
    graph.add_edge("load_archive", "visual_review")
    graph.add_conditional_edges("visual_review", _after_review)
    graph.add_edge("retry_review", "quality_check")
    graph.add_edge("finish", END)
    return graph.compile(name="ozon_agent")


AGENT = _build_agent()


def _invoke(state, context):
    return AGENT.invoke(state, context=context, config={"recursion_limit": 25 + 3 * context.review_retries})


def _trace_manifest(manifest):
    sku = manifest.get("sku")
    identifiers = {"offer_id": manifest.get("offer_id"), "sku_id": sku.get("id") if isinstance(sku, dict) else None}
    metadata = {key: str(value) for key, value in identifiers.items()
                if isinstance(value, (str, int)) and re.fullmatch(r"[0-9]{1,32}", str(value))}
    rendered = manifest.get("rendered", [])
    counts = [item.get("review_retry_count") for item in rendered if isinstance(item, dict)]
    output = {"card_count": len(rendered), "retry_count": sum(c for c in counts if type(c) is int and c > 0)}
    for key, values in (("status", ("running", "complete", "failed")), ("qa_status", ("passed", "failed", "pending")),
                        ("visual_review_status", ("pending", "review", "pass", "unavailable"))):
        if manifest.get(key) in values:
            output[key] = manifest[key]
    tracing.annotate(metadata=metadata, output=output)


def _timing_options(args):
    path = getattr(args, "timing", None)
    metadata_path = getattr(args, "timing_metadata", None)
    metadata = None
    if metadata_path is not None:
        metadata = _read(metadata_path)
        if not isinstance(metadata, dict):
            raise ValueError("Timing metadata must be a JSON object")
    return {"timing_path": path, "timing_metadata": metadata}


def review_archive(directory, *, review_retries=DEFAULT_RETRIES, timing_path=None, timing_metadata=None,
                   progress_path=None):
    root = directory.resolve()
    with tracing.trace_run("review", root, metadata={"review_retries": review_retries},
                           timing_path=timing_path, timing_metadata=timing_metadata,
                           progress_path=progress_path):
        _local(root, "manifest.json")
        if any(p.is_symlink() for p in root.rglob("*")):
            raise ValueError("Output directory must not contain symlinks")
        with locked(root / ".state" / "run.lock"):
            result = _invoke({"command": "review"}, RunContext(root, request_review=True, review_retries=review_retries))
            _trace_manifest(result["manifest"])
            return result["manifest"]


def execute(args):
    root = args.out.resolve()
    with tracing.trace_run("run", root, metadata={"review_retries": args.review_retries,
                                                 "request_review": args.visual_review},
                           progress_path=getattr(args, "progress", None), **_timing_options(args)):
        manifest = _execute(args, root)
        _trace_manifest(manifest)
        return manifest


def _execute(args, root):
    input_bytes = args.input.read_bytes()
    evidence_bytes = args.evidence.read_bytes() if args.evidence else None
    base, signature = _inputs(args, input_bytes, evidence_bytes)
    root.mkdir(parents=True, exist_ok=True)
    state = root / ".state"
    identity = state / "input.json"
    allowed = {"run.json", "input"} if getattr(args, "allow_input", False) else {"run.json"}
    if state.is_symlink() or (not identity.is_file() and any(p != state and p.name not in allowed for p in root.iterdir())):
        raise ValueError("Refusing to overwrite an existing output directory; choose an empty directory")
    if any(p.is_symlink() for p in root.rglob("*")):
        raise ValueError("Output directory must not contain symlinks")
    state.mkdir(mode=0o700, exist_ok=True)
    with locked(state / "run.lock"):
        if not identity.is_file() and any(p.name not in {"run.lock", "timing-metadata.json", "timing.jsonl", "events.jsonl"} for p in state.iterdir()):
            raise ValueError("Output state belongs to an unknown run")
        if identity.exists() and _read(identity) != signature:
            raise ValueError("Run inputs changed; use a new output directory")
        reasoning_model = None
        if args.analysis == "model":
            from .llm import model_name
            reasoning_model = model_name()
            _check_cached_model(root, reasoning_model)
        context = RunContext(root, request_review=args.visual_review, supplier_dir=base,
                             reasoning_model=reasoning_model, review_retries=args.review_retries)
        write_json(identity, signature)
        manifest = dict(status="running", input=signature, analysis=args.analysis, renderer=args.renderer,
                        photo_for=sorted(set(args.photo_for)), rendered=[], qa_status="pending",
                        visual_review_status="pending")
        write_json(root / "manifest.json", manifest)
        write_json(root / "qa.json", {"status": "pending", "passed": False, "issues": []})
        try:
            write_bytes(root / "collector.json", input_bytes)
            if evidence_bytes is not None:
                write_bytes(root / "evidence.json", evidence_bytes)
            result = _invoke({"command": "run", "manifest": manifest}, context)
            return result["manifest"]
        except Exception as exc:
            # The most recently published node may contain cards rendered before the failing node.
            manifest = _read(root / "manifest.json")
            manifest.update(status="failed", error=type(exc).__name__)
            _trace_manifest(manifest)
            write_json(root / "manifest.json", manifest)
            raise


def main(argv=None):
    args = parser().parse_args(argv)
    from dotenv import load_dotenv
    load_dotenv()
    if args.command == "serve":
        from .web import serve
        try:
            serve(host=args.host, port=args.port, runs=args.runs, open_browser=not args.no_open)
        except (OSError, ValueError, RuntimeError) as exc:
            print(f"Server failed: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        with startup_tracing(getattr(args, "trace", None)):
            if args.command == "review":
                review_archive(args.out, review_retries=args.review_retries, **_timing_options(args))
            else:
                execute(args)
    except (ValueError, OSError, RuntimeError, KeyError) as exc:
        print(f"Run failed: {exc}", file=sys.stderr)
        return 1
    return 0
