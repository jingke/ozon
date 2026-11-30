"""Choose an evidence-based correction and keep its images and receipt across restarts."""

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from .planning import CARD_RULES
from .render import render_card
from .storage import write_bytes, write_json


DEFAULT_RETRIES = 3


def _correction(row, item):
    numbers = row.get("number_check", {})
    if "ocr_unavailable" in (row.get("receipt_issue"), numbers.get("issue")):
        return "restore_ocr", "恢复本地 OCR 和所需语言包，然后重新运行 review。", False
    if not row.get("readable"):
        if row.get("receipt_issue") == "malformed_receipt":
            return "new_receipt", "保留原成图，给两张输入重新编号并向 Image 2.5 获取新回执。", True
        return "inspect_receipt", "核对归档回执并恢复本地 OCR，然后重新运行 review。", False
    if row["checks"].get("product") in ("flag", "unsure") and item.get("method") != "source_photo":
        return "source_photo", "用本张卡对应的已核验 SKU 原始照片重排，核对商品细节与件数。", True
    if not item.get("review_layout"):
        return "review_layout", "完整保留已核验的原图，增加留白，用高对比度版面重新排印已核准文案。", True
    return ("replace_source", f"核对回执观察及文案证据，使用 --photo-for {row['kind']}=<已核验素材ID> "
            "选择适合这张卡的同款照片，重新运行生成与复核。", False)


def retry_plan(review, rendered, attempts, limit):
    by_kind = {item["kind"]: item for item in rendered}
    counts = Counter(entry["kind"] for entry in attempts)
    steps = []
    for row in review.get("cards", []):
        if row["decision"] == "pass":
            continue
        kind = row["kind"]
        item = by_kind[kind]
        action, instruction, automatic = _correction(row, item)
        taken = max(counts[kind], item.get("review_retry_count", 0))
        if automatic and taken >= limit:
            automatic = False
            instruction += f" 启用下一次修正时指定 --review-retries {taken + 1}。"
        steps.append(dict(kind=kind, action=action, instruction=instruction, automatic=automatic,
                          attempts_used=taken, reasons=row["reasons"]))
    for kind in review.get("pending", []):
        reason = review.get("reason", "")
        action, instruction = "resume_operation", "重新运行同一 review 命令，继续当前操作。"
        if "IMAGE_API_KEY" in reason or re.search(r"HTTP (401|403)\b", reason):
            instruction = "恢复 IMAGE_API_KEY 的生图权限后，重新运行同一 review 命令。"
        elif "图单摘要" in reason:
            action, instruction = "restore_receipt", "恢复原始回执或操作记录后，重新运行 review。"
        steps.append(dict(kind=kind, action=action, instruction=instruction, automatic=False, reasons=[reason]))
    return steps


def load_attempts(root):
    path = root / "review-retries.json"
    return json.loads(path.read_text(encoding="utf-8"))["attempts"] if path.is_file() else []


def save_attempts(root, attempts):
    write_json(root / "review-retries.json", {"attempts": attempts})


def _basis(card, item):
    # The same cloud image can be typeset against different references or copy on a later run.
    fields = {key: item.get(key) for key in ("kind", "sha256", "asset_id", "reference", "method", "review_retry_id")}
    return hashlib.sha256(json.dumps([fields, card], sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _image_path(kind, digest):
    if kind not in CARD_RULES or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("Invalid review history image identity")
    return f"review-history/{kind}/{digest}.png"


def _save_image(root, kind, data):
    digest = hashlib.sha256(data).hexdigest()
    name = _image_path(kind, digest)
    path = root / name
    if path.is_file():
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Changed review history image: {name}")
    else:
        write_bytes(path, data)
    return name, digest


def prepare_attempt(root, card, item, final, reference, previous_review, step):
    kind = card["kind"]
    action = step["action"]
    before_file, before = _save_image(root, kind, final.read_bytes())
    if before != item["sha256"]:
        raise ValueError(f"Final changed before review correction: {kind}")
    attempt = step["attempts_used"] + 1
    basis = _basis(card, item)
    retry_id = hashlib.sha256((basis + previous_review["fingerprint"]).encode()).hexdigest()
    after = dict(sha256=before, review_retry_id=retry_id, review_retry_count=attempt)
    after_file = before_file
    if action == "new_receipt":
        after["receipt_attempt"] = item.get("receipt_attempt", 0) + 1
    else:
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "card.png"
            metrics = render_card(card, reference, target, review_layout=action == "review_layout")
            data = target.read_bytes()
            # A faithful cloud source can produce the very same pixels as a normal source-photo render.
            if action == "source_photo" and hashlib.sha256(data).hexdigest() == before:
                action = "review_layout"
                metrics = render_card(card, reference, target, review_layout=True)
                data = target.read_bytes()
        after_file, digest = _save_image(root, kind, data)
        after.update(sha256=digest, method="source_photo", metrics=metrics, review_layout=action == "review_layout",
                     receipt_attempt=item.get("receipt_attempt", 0) if digest == before else 0)
    return dict(id=retry_id, kind=kind, attempt=attempt, basis=basis, action=action, before_sha256=before,
                before_image=before_file, after_image=after_file, after=after, previous_review=previous_review,
                result=None)


def restore_attempts(root, card, item, final, attempts):
    """Apply journalled transitions. A crash may leave either side of a committed rename on disk."""
    allowed = {item["sha256"]}
    for entry in attempts:
        if entry["kind"] == item["kind"] and entry["basis"] == _basis(card, item):
            item = dict(item, **entry["after"])
            allowed.add(item["sha256"])
    actual = hashlib.sha256(final.read_bytes()).hexdigest()
    if actual not in allowed:
        raise ValueError(f"Cached artifact changed: {item['path']}. Use a new output directory")
    if actual != item["sha256"]:
        source = root / _image_path(item["kind"], item["sha256"])
        data = source.read_bytes()
        if hashlib.sha256(data).hexdigest() != item["sha256"]:
            raise ValueError(f"Changed review history image: {source.name}")
        write_bytes(final, data)
    return item


def record_outcomes(root, attempts, rendered, review):
    if not attempts:
        return
    current = {item["kind"]: item.get("review_retry_id") for item in rendered}
    outcomes = {current[row["kind"]]: row for row in review.get("cards", [])}
    changed = False
    for entry in attempts:
        new = outcomes.get(entry["id"])
        if new is None or new == entry["result"]:
            continue
        if entry["result"] is not None:
            entry.setdefault("previous_results", []).append(entry["result"])
        entry["result"] = new
        changed = True
    if changed:
        save_attempts(root, attempts)
