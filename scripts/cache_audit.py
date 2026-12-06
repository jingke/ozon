#!/usr/bin/env python3
"""Offline cache manifests and strict ozon-timing-v1 span audits.

``ok`` in an audit report describes only cache expectations and evidence
validity. ``healthy`` separately describes child return codes and error spans;
therefore a healthy failure does not change a successful cache audit's exit 0.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from typing import Any


STATUSES = {"hit", "miss", "not_applicable"}
ROOT_SPAN_NAMES = {"ozon.run", "ozon.review"}
OBSERVATION_SPANS = {
    "load_product": "product",
    "plan_cards": "plan",
    "render_card": "cloud_originals",
    "review.cache": "final_reviews",
}
SCALAR_TARGETS = ("product", "plan")
CARD_TARGETS = ("cloud_originals", "final_reviews")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
DRIVE_RE = re.compile(r"[A-Za-z]:")


class AuditError(ValueError):
    """An invalid input, unsafe path, or local I/O failure."""


def _pairs_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise AuditError(f"duplicate JSON key: {key!r}")
        result[key] = value
    return result


def _invalid_constant(value: str) -> None:
    raise AuditError(f"invalid JSON number: {value}")


def _loads(text: str) -> Any:
    return json.loads(text, object_pairs_hook=_pairs_object,
                      parse_constant=_invalid_constant)


def _load_json(path: Path, label: str) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        raise AuditError(f"cannot read {label}: {type(error).__name__}: {error}") from error
    try:
        return _loads(text)
    except json.JSONDecodeError as error:
        raise AuditError(f"invalid {label} JSON: {error}") from error


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def _digest_json(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _atomic_write(path: Path, value: Any) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
        )
    except OSError as error:
        raise AuditError(f"cannot prepare output {path}: {error}") from error
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(_canonical(value))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except (OSError, ValueError) as error:
        raise AuditError(f"cannot write output {path}: {error}") from error
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _resolved_root(value: str | os.PathLike[str]) -> Path:
    supplied = Path(value).expanduser()
    try:
        mode = supplied.lstat().st_mode
    except OSError as error:
        raise AuditError(f"cannot stat root {supplied}: {error}") from error
    if stat.S_ISLNK(mode) or not stat.S_ISDIR(mode):
        raise AuditError("root must be a real directory, not a symlink")
    return supplied.resolve()


def _scan(root: Path) -> dict[str, Any]:
    directories: list[str] = ["."]
    files: list[dict[str, Any]] = []

    def visit(directory: Path, relative: str) -> None:
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError as error:
            raise AuditError(f"cannot scan {directory}: {error}") from error
        for entry in entries:
            path = Path(entry.path)
            child = entry.name if relative == "." else f"{relative}/{entry.name}"
            try:
                mode = entry.stat(follow_symlinks=False).st_mode
            except OSError as error:
                raise AuditError(f"cannot stat {path}: {error}") from error
            if stat.S_ISLNK(mode):
                raise AuditError(f"symlink is not allowed: {child}")
            if stat.S_ISDIR(mode):
                directories.append(child)
                visit(path, child)
            elif stat.S_ISREG(mode):
                digest = hashlib.sha256()
                size = 0
                try:
                    with path.open("rb") as handle:
                        while True:
                            block = handle.read(1024 * 1024)
                            if not block:
                                break
                            size += len(block)
                            digest.update(block)
                except OSError as error:
                    raise AuditError(f"cannot read {path}: {error}") from error
                files.append({"path": child, "size": size,
                              "sha256": digest.hexdigest()})
            else:
                raise AuditError(f"special file is not allowed: {child}")

    visit(root, ".")
    directories.sort()
    files.sort(key=lambda item: item["path"])
    return {"schema_version": 1, "algorithm": "sha256",
            "directories": directories, "files": files}


def _validate_relative_path(value: Any, *, directory: bool) -> str:
    if not isinstance(value, str) or not value:
        raise AuditError("manifest paths must be non-empty strings")
    if value == ".":
        if directory:
            return value
        raise AuditError("root directory cannot also be a file")
    if "\x00" in value or "\\" in value:
        raise AuditError(f"unsafe manifest path: {value!r}")
    if value.startswith("/") or DRIVE_RE.match(value):
        raise AuditError(f"absolute manifest path is not allowed: {value!r}")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise AuditError(f"non-canonical or traversing manifest path: {value!r}")
    return value


def _validate_manifest(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AuditError("manifest must be a JSON object")
    if set(value) != {"schema_version", "algorithm", "directories", "files"}:
        raise AuditError("manifest has missing or unknown fields")
    if value["schema_version"] != 1 or isinstance(value["schema_version"], bool):
        raise AuditError("unsupported manifest schema_version")
    if value["algorithm"] != "sha256":
        raise AuditError("unsupported manifest algorithm")
    raw_directories = value["directories"]
    raw_files = value["files"]
    if not isinstance(raw_directories, list) or not isinstance(raw_files, list):
        raise AuditError("manifest directories and files must be arrays")

    directories: list[str] = []
    for item in raw_directories:
        directories.append(_validate_relative_path(item, directory=True))
    if len(set(directories)) != len(directories):
        raise AuditError("duplicate manifest directory")
    if directories != sorted(directories) or "." not in directories:
        raise AuditError("manifest directories must be sorted and include '.'")

    files: list[dict[str, Any]] = []
    paths: list[str] = []
    for item in raw_files:
        if not isinstance(item, dict) or set(item) != {"path", "size", "sha256"}:
            raise AuditError("each manifest file must have path, size and sha256")
        path = _validate_relative_path(item["path"], directory=False)
        size = item["size"]
        digest = item["sha256"]
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise AuditError(f"invalid file size for {path!r}")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest):
            raise AuditError(f"invalid sha256 for {path!r}")
        paths.append(path)
        files.append(item)
    if len(set(paths)) != len(paths):
        raise AuditError("duplicate manifest file")
    if paths != sorted(paths):
        raise AuditError("manifest files must be sorted by path")

    directory_set = set(directories)
    file_set = set(paths)
    conflict = sorted(directory_set & file_set)
    if conflict:
        raise AuditError(f"file/directory conflict: {conflict[0]!r}")
    for path in sorted(file_set | (directory_set - {"."})):
        parts = path.split("/")
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index])
            if parent in file_set:
                raise AuditError(f"file/directory conflict: {parent!r}")
            if parent not in directory_set:
                raise AuditError(f"missing parent directory {parent!r} for {path!r}")
    return value


def freeze(root_value: str, output_value: str) -> dict[str, Any]:
    root = _resolved_root(root_value)
    output = Path(output_value).expanduser().resolve()
    if output == root or root in output.parents:
        raise AuditError("freeze output must be outside root")
    if os.path.lexists(output):
        raise AuditError(f"freeze output already exists: {output}")
    manifest = _scan(root)
    _atomic_write(output, manifest)
    return {"ok": True, "manifest_sha256": _digest_json(manifest),
            "file_count": len(manifest["files"]),
            "directory_count": len(manifest["directories"])}


def verify(root_value: str, manifest_value: str) -> tuple[dict[str, Any], bool]:
    expected = _validate_manifest(_load_json(
        Path(manifest_value).expanduser(), "manifest"
    ))
    actual = _scan(_resolved_root(root_value))
    expected_files = {item["path"]: item for item in expected["files"]}
    actual_files = {item["path"]: item for item in actual["files"]}
    expected_directories = set(expected["directories"])
    actual_directories = set(actual["directories"])

    changed_paths = sorted(
        (set(expected_files) & actual_directories)
        | (expected_directories & set(actual_files))
    )
    changed_set = set(changed_paths)
    type_changes = [{
        "path": path,
        "expected": "file" if path in expected_files else "directory",
        "actual": "directory" if path in actual_directories else "file",
    } for path in changed_paths]
    missing_files = sorted(set(expected_files) - set(actual_files) - changed_set)
    extra_files = sorted(set(actual_files) - set(expected_files) - changed_set)
    missing_directories = sorted(
        expected_directories - actual_directories - changed_set
    )
    extra_directories = sorted(
        actual_directories - expected_directories - changed_set
    )

    size_mismatches: list[dict[str, Any]] = []
    digest_mismatches: list[dict[str, Any]] = []
    for path in sorted(set(expected_files) & set(actual_files)):
        before = expected_files[path]
        after = actual_files[path]
        if before["size"] != after["size"]:
            size_mismatches.append({"path": path, "expected": before["size"],
                                    "actual": after["size"]})
        if before["sha256"] != after["sha256"]:
            digest_mismatches.append({"path": path,
                                      "expected_sha256": before["sha256"],
                                      "actual_sha256": after["sha256"]})

    differences = (missing_files or extra_files or missing_directories
                   or extra_directories or type_changes or size_mismatches
                   or digest_mismatches)
    report = {
        "ok": not differences,
        "expected_manifest_sha256": _digest_json(expected),
        "actual_manifest_sha256": _digest_json(actual),
        "missing_files": missing_files,
        "extra_files": extra_files,
        "missing_directories": missing_directories,
        "extra_directories": extra_directories,
        "type_changes": type_changes,
        "size_mismatches": size_mismatches,
        "digest_mismatches": digest_mismatches,
    }
    return report, not differences


def _validate_status(value: Any, label: str) -> str:
    if not isinstance(value, str) or value not in STATUSES:
        raise AuditError(f"{label} must be hit, miss or not_applicable")
    return value


def _validate_expected(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise AuditError("expected must be a JSON object")
    if set(value) != {"schema_version", "extractor", "variants"}:
        raise AuditError("expected has missing or unknown fields")
    if value["schema_version"] != 1 or isinstance(value["schema_version"], bool):
        raise AuditError("unsupported expected schema_version")
    if value["extractor"] != "ozon-timing-v1":
        raise AuditError("expected extractor must be ozon-timing-v1")
    variants = value["variants"]
    if not isinstance(variants, dict) or set(variants) != {"a", "b"}:
        raise AuditError("expected variants must contain exactly a and b")
    for variant, vector in variants.items():
        if not isinstance(vector, dict) or set(vector) != {
                "product", "plan", "cloud_originals", "final_reviews"}:
            raise AuditError(f"invalid expected vector for variant {variant}")
        _validate_status(vector["product"], f"{variant}.product")
        _validate_status(vector["plan"], f"{variant}.plan")
        for field in CARD_TARGETS:
            cards = vector[field]
            if not isinstance(cards, dict):
                raise AuditError(f"{variant}.{field} must be a card mapping")
            for card, status in cards.items():
                if not isinstance(card, str) or not card:
                    raise AuditError(f"invalid card name in {variant}.{field}")
                _validate_status(status, f"{variant}.{field}.{card}")
    return value


def _validate_raw(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, dict):
        raise AuditError("raw must be a JSON object")
    if value.get("schema_version") != 2 or isinstance(value.get("schema_version"), bool):
        raise AuditError("raw schema_version must be 2")
    if value.get("status") != "completed":
        raise AuditError("raw status must be completed")
    runs = value.get("runs")
    if not isinstance(runs, list):
        raise AuditError("raw runs must be an array")
    if not runs:
        raise AuditError("raw runs must not be empty")
    sequences: set[int] = set()
    for index, run in enumerate(runs):
        if not isinstance(run, dict):
            raise AuditError(f"raw run {index} must be an object")
        sequence = run.get("sequence")
        if (not isinstance(sequence, int) or isinstance(sequence, bool)
                or sequence < 0):
            raise AuditError(f"raw run {index} has an invalid sequence")
        if sequence in sequences:
            raise AuditError(f"duplicate raw sequence: {sequence}")
        sequences.add(sequence)
        variant = run.get("variant")
        if not isinstance(variant, str) or variant not in {"a", "b"}:
            raise AuditError(f"raw sequence {sequence} has an invalid variant")
        phase = run.get("phase")
        if not isinstance(phase, str) or phase not in {"pilot", "repetition"}:
            raise AuditError(f"raw sequence {sequence} has an invalid phase")
        timing = run.get("timing")
        if timing is not None and (not isinstance(timing, str) or not timing):
            raise AuditError(f"raw sequence {sequence} has an invalid timing path")
        returncode = run.get("returncode")
        if not isinstance(returncode, int) or isinstance(returncode, bool):
            raise AuditError(f"raw sequence {sequence} has an invalid returncode")
        if "error_spans" in run:
            count = run["error_spans"]
            if not isinstance(count, int) or isinstance(count, bool) or count < 0:
                raise AuditError(f"raw sequence {sequence} has invalid error_spans")
    return runs


def _error(kind: str, message: str, **details: Any) -> dict[str, Any]:
    return {"kind": kind, "message": message, **details}


def _is_error_span(span: dict[str, Any]) -> bool:
    status = span.get("status")
    if isinstance(status, dict):
        status = status.get("code")
    return isinstance(status, str) and status.strip().lower() in {
        "error", "status_code_error"
    }


def _target_observation(span: dict[str, Any]) -> tuple[str | None, str | None]:
    name = span.get("name")
    if not isinstance(name, str):
        return None, None
    field = OBSERVATION_SPANS.get(name)
    if field is None:
        return None, None
    if field in SCALAR_TARGETS:
        return field, None
    attributes = span.get("attributes")
    if isinstance(attributes, dict):
        card = attributes.get("card_kind")
        if isinstance(card, str) and card:
            return f"{field}.{card}", None
        return field, "card_kind must be a non-empty string"
    return field, "attributes must be an object with card_kind and cache_status"


def _read_timing(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = {
        "read": False, "run_id": None, "error_spans": 0,
        "observations": {}, "evidence_errors": [],
    }
    try:
        text = path.read_text(encoding="utf-8")
        result["read"] = True
    except (OSError, UnicodeError) as error:
        result["evidence_errors"].append(_error(
            "timing_unreadable", f"{type(error).__name__}: {error}"
        ))
        return result
    if not text.strip():
        result["evidence_errors"].append(_error("empty_timing", "timing file is empty"))
        return result

    spans: list[tuple[int, dict[str, Any]]] = []
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            span = _loads(line)
        except (json.JSONDecodeError, AuditError) as error:
            result["evidence_errors"].append(_error(
                "bad_timing_line", str(error), line=line_number
            ))
            continue
        if not isinstance(span, dict):
            result["evidence_errors"].append(_error(
                "bad_timing_line", "expected a JSON object", line=line_number
            ))
            continue
        spans.append((line_number, span))

    run_ids: set[str] = set()
    span_ids: set[str] = set()
    duplicate_span_ids: set[str] = set()
    roots: list[dict[str, Any]] = []
    for line_number, span in spans:
        run_id = span.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            result["evidence_errors"].append(_error(
                "invalid_span", "run_id must be a non-empty string",
                line=line_number
            ))
        else:
            run_ids.add(run_id)
        span_id = span.get("span_id")
        if not isinstance(span_id, str) or not span_id:
            result["evidence_errors"].append(_error(
                "invalid_span", "span_id must be a non-empty string",
                line=line_number
            ))
        elif span_id in span_ids:
            duplicate_span_ids.add(span_id)
        else:
            span_ids.add(span_id)
        name = span.get("name")
        if (isinstance(name, str) and name in ROOT_SPAN_NAMES
                and "parent_span_id" in span and span["parent_span_id"] is None):
            roots.append(span)
        if _is_error_span(span):
            result["error_spans"] += 1

        target, problem = _target_observation(span)
        if target is None:
            continue
        attributes = span.get("attributes")
        status = (attributes.get("cache_status")
                  if isinstance(attributes, dict) else None)
        if not isinstance(status, str) or status not in STATUSES:
            problem = "cache_status must be hit, miss or not_applicable"
        if problem is not None:
            result["evidence_errors"].append(_error(
                "invalid_observation", problem, line=line_number,
                target=target, span_id=span_id if isinstance(span_id, str) else None
            ))
            continue
        result["observations"].setdefault(target, []).append(status)

    if len(run_ids) == 1:
        result["run_id"] = next(iter(run_ids))
    elif len(run_ids) > 1:
        result["evidence_errors"].append(_error(
            "multiple_run_ids", "timing file contains multiple run_id values",
            run_ids=sorted(run_ids)
        ))
    for span_id in sorted(duplicate_span_ids):
        result["evidence_errors"].append(_error(
            "duplicate_span_id", f"duplicate span_id: {span_id}", span_id=span_id
        ))
    if not roots:
        result["evidence_errors"].append(_error(
            "missing_business_root",
            "exactly one parentless ozon.run or ozon.review span is required"
        ))
    elif len(roots) > 1:
        result["evidence_errors"].append(_error(
            "multiple_business_roots", "timing file has multiple business roots",
            span_ids=sorted(str(span.get("span_id")) for span in roots)
        ))
    return result


def _expected_status(vector: dict[str, Any], target: str) -> str | None:
    if target in SCALAR_TARGETS:
        return vector[target]
    field, card = target.split(".", 1)
    cards = vector[field]
    return cards.get(card, cards.get("*"))


def _all_targets(vector: dict[str, Any], observations: dict[str, list[str]]) -> list[str]:
    targets = set(observations) | set(SCALAR_TARGETS)
    for field in CARD_TARGETS:
        targets.update(f"{field}.{card}" for card in vector[field] if card != "*")
    return sorted(targets)


def _target_reports(vector: dict[str, Any], observations: dict[str, list[str]],
                    evidence_errors: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    targets: dict[str, Any] = {"product": None, "plan": None,
                               "cloud_originals": {}, "final_reviews": {}}
    deviations: list[dict[str, Any]] = []
    for target in _all_targets(vector, observations):
        expected = _expected_status(vector, target)
        seen = observations.get(target, [])
        statuses = sorted(set(seen))
        actual = statuses[0] if len(statuses) == 1 else (
            "conflict" if statuses else "unknown"
        )
        item = {"expected": expected, "actual": actual,
                "observations": len(seen)}
        if target in SCALAR_TARGETS:
            targets[target] = item
        else:
            field, card = target.split(".", 1)
            targets[field][card] = item
        if len(statuses) > 1:
            evidence_errors.append(_error(
                "conflicting_observation", "target has conflicting cache statuses",
                target=target, statuses=statuses
            ))
        kind = None
        if expected is None and actual != "unknown":
            kind = "missing_expectation"
        elif expected == "not_applicable" and actual not in {"unknown", "not_applicable"}:
            kind = "unexpected_observation"
        elif expected in {"hit", "miss"} and actual == "unknown":
            kind = "missing_observation"
        elif expected in {"hit", "miss"} and actual not in {expected, "conflict"}:
            kind = "status_mismatch"
        if kind is not None:
            deviations.append({"kind": kind, "target": target,
                               "expected": expected, "actual": actual,
                               "observations": len(seen)})
    return targets, deviations


def _timing_path(raw_path: Path, value: str | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = raw_path.parent / path
    return path.resolve()


def audit(raw_value: str, expected_value: str, output_value: str) -> tuple[dict[str, Any], bool]:
    raw_path = Path(raw_value).expanduser().resolve()
    expected_path = Path(expected_value).expanduser().resolve()
    output = Path(output_value).expanduser().resolve()
    raw = _load_json(raw_path, "raw")
    runs = _validate_raw(raw)
    expected = _validate_expected(_load_json(expected_path, "expected"))
    timing_paths = [_timing_path(raw_path, run.get("timing")) for run in runs]
    protected = {raw_path, expected_path} | {path for path in timing_paths if path}
    if output in protected:
        raise AuditError("audit output must not overwrite raw, expected or timing input")

    parsed_by_path: dict[Path, dict[str, Any]] = {}
    path_users: dict[Path, list[int]] = {}
    for index, path in enumerate(timing_paths):
        if path is not None:
            path_users.setdefault(path, []).append(index)
    for path in sorted(path_users, key=str):
        parsed_by_path[path] = _read_timing(path)

    reports: list[dict[str, Any]] = []
    for index, (run, path) in enumerate(zip(runs, timing_paths)):
        if path is None:
            parsed = {"read": False, "run_id": None, "error_spans": 0,
                      "observations": {},
                      "evidence_errors": [_error("missing_timing", "run has no timing file")]}
        else:
            source = parsed_by_path[path]
            parsed = {**source,
                      "observations": {key: list(value) for key, value
                                       in source["observations"].items()},
                      "evidence_errors": list(source["evidence_errors"])}
            if len(path_users[path]) > 1:
                parsed["evidence_errors"].append(_error(
                    "shared_timing", "timing file is shared by multiple raw runs",
                    sequences=[runs[item]["sequence"] for item in path_users[path]]
                ))
        raw_timing_error = run.get("timing_error")
        if raw_timing_error is not None:
            parsed["evidence_errors"].append(_error(
                "raw_timing_error", "raw run already has timing_error",
                timing_error=raw_timing_error
            ))
        targets, deviations = _target_reports(
            expected["variants"][run["variant"]], parsed["observations"],
            parsed["evidence_errors"]
        )
        error_spans = (parsed["error_spans"] if parsed["read"]
                       else run.get("error_spans", 0))
        health_ok = run["returncode"] == 0 and error_spans == 0
        verifiable = not parsed["evidence_errors"]
        reports.append({
            "sequence": run["sequence"], "variant": run["variant"],
            "phase": run["phase"], "run_id": parsed["run_id"],
            "ok": verifiable and not deviations, "verifiable": verifiable,
            "targets": targets, "deviations": deviations,
            "evidence_errors": parsed["evidence_errors"],
            "timing_error": raw_timing_error,
            "run_health": {"returncode": run["returncode"],
                           "error_spans": error_spans, "ok": health_ok},
        })
    reports.sort(key=lambda item: item["sequence"])
    ok = all(report["ok"] for report in reports)
    healthy = all(report["run_health"]["ok"] for report in reports)
    report = {
        "schema_version": 1, "extractor": "ozon-timing-v1",
        "ok": ok, "healthy": healthy, "runs": reports,
        "summary": {
            "run_count": len(reports),
            "deviation_count": sum(len(item["deviations"]) for item in reports),
            "evidence_error_count": sum(len(item["evidence_errors"]) for item in reports),
            "failed_run_count": sum(not item["run_health"]["ok"] for item in reports),
            "error_span_count": sum(item["run_health"]["error_spans"] for item in reports),
        },
    }
    _atomic_write(output, report)
    return report, ok


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze_parser = commands.add_parser("freeze", help="freeze an offline directory")
    freeze_parser.add_argument("--root", required=True)
    freeze_parser.add_argument("--output", required=True)
    verify_parser = commands.add_parser("verify", help="verify an offline directory")
    verify_parser.add_argument("--root", required=True)
    verify_parser.add_argument("--manifest", required=True)
    audit_parser = commands.add_parser("audit", help="audit cache timing spans")
    audit_parser.add_argument("--raw", required=True)
    audit_parser.add_argument("--expected", required=True)
    audit_parser.add_argument("--output", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "freeze":
            print(_canonical(freeze(args.root, args.output)))
            return 0
        if args.command == "verify":
            report, ok = verify(args.root, args.manifest)
            print(_canonical(report))
            return 0 if ok else 1
        report, ok = audit(args.raw, args.expected, args.output)
        print(_canonical({"ok": report["ok"], "healthy": report["healthy"],
                          **report["summary"]}))
        return 0 if ok else 1
    except (AuditError, OSError) as error:
        print(f"cache_audit: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
