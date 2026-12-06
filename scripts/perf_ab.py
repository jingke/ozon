#!/usr/bin/env python3
"""Run and summarize serial, independent-process interleaved A/B baselines."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any


README = """
Scenario JSON has sample_id, cache_state, cache_snapshot_id, a, b, pilot,
repetitions and order="ABBA". Each variant has an argv array and cwd. pilot and
repetitions are numbers of four-run ABBA blocks; pilot blocks run first. The
optional snapshot is a directory copied into every fresh per-run output
directory. Relative cwd and snapshot paths are resolved from the scenario file.
In argv, {output} expands to that run's directory and {timing} to its timing
path, which may contain legacy JSON or the current span-per-line JSONL.

Example:
  python scripts/perf_ab.py run --scenario baseline.json --output out/ab
  python scripts/perf_ab.py summarize --input out/ab

A cold scenario whose argv contains nervgate or review (case-insensitive,
conservative substring matching) requires --allow-paid. This heuristic cannot
prove that a command is free. Explicitly marking the scenario with paid=true is
more reliable; paid=true always requires --allow-paid, regardless of cache
state. A paid=false label does not bypass the cold-command guard.

run writes raw.json after every invocation and summary.json at the end.
summarize reads raw.json and atomically replaces summary.json. Each raw record
contains the resolved argv, but never the process environment. wall_p50 and
wall_p95 are subprocess wall-clock seconds. Legacy timing reads
root.duration_seconds (also duration_s, duration or duration_ms). JSONL timing
reads the ozon.run or ozon.review root span with parent_span_id=null and converts
its duration_ms to seconds. Invalid JSONL lines produce a line-numbered
timing_error without discarding valid spans. Missing timing is timing=null and
is not an error, so uninstrumented legacy commands remain valid baselines.

variants contains only phase="repetition" measurements. pilot_variants is
separate and is empty when there are no pilots. run_count counts all raw runs;
measured_run_count and pilot_run_count count their respective phases. P50/P95
use nearest rank without interpolation. Each phase/variant also reports
http_attempts (nervgate.http spans with attributes.http_status), http_429,
error_spans (status="error") and timing_n. HTTP/error counters are zero when timing is
missing; use timing_n to distinguish unobserved zeros from measured zeros.
Legacy JSON has no HTTP/error span counters. A completed run exits 1 if any
child failed, and exits 2 for scenario or payment validation errors.
"""

SCHEMA_VERSION = 2
ORDER = "ABBA"
VARIANTS = ("a", "b")
SEQUENCE = ("a", "b", "b", "a")
RAW_NAME = "raw.json"
SUMMARY_NAME = "summary.json"


class ScenarioError(ValueError):
    """Invalid scenario or unsafe paid invocation."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _path(value: Any, base: Path, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ScenarioError(f"{label} must be a non-empty path string")
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    return str(candidate.resolve())


def _variant(data: Any, base: Path, name: str) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ScenarioError(f"variant {name} must be an object")
    argv = data.get("argv")
    if (not isinstance(argv, list) or not argv
            or any(not isinstance(arg, str) or not arg for arg in argv)):
        raise ScenarioError(f"variant {name}.argv must be a non-empty string array")
    paid = data.get("paid", False)
    if not isinstance(paid, bool):
        raise ScenarioError(f"variant {name}.paid must be boolean")
    return {
        "argv": list(argv),
        "cwd": _path(data.get("cwd"), base, f"variant {name}.cwd"),
        "paid": paid,
    }


def load_scenario(filename: str | os.PathLike[str]) -> dict[str, Any]:
    """Load and validate a scenario without executing commands or writing output."""
    scenario_path = Path(filename).expanduser().resolve()
    try:
        with scenario_path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise ScenarioError(f"cannot read scenario: {error}") from error
    if not isinstance(data, dict):
        raise ScenarioError("scenario must be a JSON object")
    for key in ("sample_id", "cache_state"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            raise ScenarioError(f"{key} must be a non-empty string")
    snapshot_id = data.get("cache_snapshot_id")
    if snapshot_id is not None and not isinstance(snapshot_id, (str, int)):
        raise ScenarioError("cache_snapshot_id must be a string, integer or null")
    if data.get("order", ORDER) != ORDER:
        raise ScenarioError('only order="ABBA" is supported')
    pilot = data.get("pilot", 0)
    repetitions = data.get("repetitions", 1)
    if not _is_int(pilot) or pilot < 0:
        raise ScenarioError("pilot must be a non-negative integer ABBA block count")
    if not _is_int(repetitions) or repetitions < 0:
        raise ScenarioError("repetitions must be a non-negative integer ABBA block count")
    if pilot + repetitions == 0:
        raise ScenarioError("pilot and repetitions cannot both be zero")
    paid = data.get("paid", False)
    if not isinstance(paid, bool):
        raise ScenarioError("paid must be boolean")
    base = scenario_path.parent
    if "snapshot" in data and "cache_snapshot" in data:
        raise ScenarioError("use only one of snapshot and cache_snapshot")
    snapshot_value = data.get("snapshot", data.get("cache_snapshot"))
    snapshot = None
    if snapshot_value is not None:
        if isinstance(snapshot_value, dict):
            snapshot_value = snapshot_value.get("path")
        snapshot = _path(snapshot_value, base, "snapshot")
    scenario = {
        "sample_id": data["sample_id"],
        "cache_state": data["cache_state"],
        "cache_snapshot_id": snapshot_id,
        "pilot": pilot,
        "repetitions": repetitions,
        "order": ORDER,
        "paid": paid,
        "snapshot": snapshot,
        "a": _variant(data.get("a"), base, "a"),
        "b": _variant(data.get("b"), base, "b"),
    }
    for name in VARIANTS:
        if not Path(scenario[name]["cwd"]).is_dir():
            raise ScenarioError(f"variant {name}.cwd is not a directory")
    if snapshot is not None and not Path(snapshot).is_dir():
        raise ScenarioError("snapshot must be an existing directory")
    return scenario


def validate_paid(scenario: dict[str, Any], allow_paid: bool) -> None:
    """Reject explicit or conservatively inferred paid work unless authorized."""
    if allow_paid:
        return
    if scenario["paid"] or any(scenario[name]["paid"] for name in VARIANTS):
        raise ScenarioError("paid=true requires --allow-paid")
    if scenario["cache_state"].strip().lower() != "cold":
        return
    for name in VARIANTS:
        joined = "\n".join(scenario[name]["argv"]).lower()
        if "nervgate" in joined or "review" in joined:
            raise ScenarioError(
                f"cold variant {name} argv may invoke paid work; "
                "explicit paid=true is more reliable; use --allow-paid to proceed"
            )


def atomic_write_json(filename: Path, value: Any) -> None:
    """Write one JSON value via flush, fsync and same-directory os.replace."""
    filename.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        dir=filename.parent, prefix=f".{filename.name}.", suffix=".tmp"
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, sort_keys=True,
                      allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, filename)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _git_state(cwd: str) -> tuple[str | None, bool | None]:
    """Return commit and dirty state, or nulls outside an accessible Git worktree."""
    try:
        commit = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "HEAD"],
            capture_output=True, text=True, check=False,
        )
        if commit.returncode != 0:
            return None, None
        status = subprocess.run(
            ["git", "-C", cwd, "status", "--porcelain"],
            capture_output=True, text=True, check=False,
        )
        if status.returncode != 0:
            return commit.stdout.strip() or None, None
        return commit.stdout.strip() or None, bool(status.stdout.strip())
    except OSError:
        return None, None


def _number(value: Any, scale: float = 1.0) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value) * scale
    return result if math.isfinite(result) and result >= 0 else None


def root_duration_seconds(timing: Any) -> float | None:
    """Extract a root duration in seconds from the documented timing shapes."""
    if not isinstance(timing, dict):
        return None
    root = timing.get("root", timing)
    if isinstance(root, (int, float)) and not isinstance(root, bool):
        return _number(root)
    if not isinstance(root, dict):
        return None
    for key in ("duration_seconds", "duration_s", "duration"):
        if key in root:
            value = _number(root[key])
            if value is not None:
                return value
    if "duration_ms" in root:
        return _number(root["duration_ms"], 0.001)
    return None


ROOT_SPAN_NAMES = {"ozon.run", "ozon.review"}
TIMING_COUNTERS = ("http_attempts", "http_429", "error_spans")


def _empty_timing_details() -> dict[str, Any]:
    return {
        "root_duration_seconds": None,
        "http_attempts": 0,
        "http_429": 0,
        "error_spans": 0,
        "timing_error": None,
        "timing_format": None,
    }


def _http_status(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and not value.is_integer():
        return None
    try:
        status = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return status if 100 <= status <= 599 else None


def _is_error_status(value: Any) -> bool:
    if isinstance(value, dict):
        value = value.get("code")
    return isinstance(value, str) and value.strip().lower() in {
        "error", "status_code_error",
    }


def _span_timing_details(spans: list[dict[str, Any]]) -> dict[str, Any]:
    details = _empty_timing_details()
    details["timing_format"] = "jsonl"
    for span in spans:
        attributes = span.get("attributes")
        if (span.get("name") == "nervgate.http"
                and isinstance(attributes, dict) and "http_status" in attributes):
            status = _http_status(attributes["http_status"])
            if status is not None:
                details["http_attempts"] += 1
                if status == 429:
                    details["http_429"] += 1
        if _is_error_status(span.get("status")):
            details["error_spans"] += 1
        if (span.get("name") in ROOT_SPAN_NAMES
                and span.get("parent_span_id") is None):
            details["root_duration_seconds"] = _number(
                span.get("duration_ms"), 0.001
            )
    return details


def _read_timing_details(filename: Path) -> dict[str, Any]:
    """Read legacy JSON or JSONL, retaining valid spans after malformed lines."""
    try:
        text = filename.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _empty_timing_details()
    except (OSError, UnicodeError) as error:
        details = _empty_timing_details()
        details["timing_error"] = f"timing unreadable: {type(error).__name__}"
        return details
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        spans = []
        errors = []
        for line_number, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                span = json.loads(line)
            except json.JSONDecodeError as error:
                errors.append(
                    f"line {line_number}: JSONDecodeError ({error.msg})"
                )
                continue
            if not isinstance(span, dict):
                errors.append(f"line {line_number}: expected a JSON object")
                continue
            spans.append(span)
        details = _span_timing_details(spans)
        if errors:
            details["timing_error"] = "timing JSONL " + "; ".join(errors)
        return details
    if isinstance(value, dict) and (
            value.get("name") in ROOT_SPAN_NAMES
            or "span_id" in value or "run_id" in value):
        return _span_timing_details([value])
    details = _empty_timing_details()
    details["timing_format"] = "json"
    details["root_duration_seconds"] = root_duration_seconds(value)
    return details


def _read_timing(filename: Path) -> tuple[float | None, str | None]:
    """Compatibility API returning root seconds and an explicit parse error."""
    details = _read_timing_details(filename)
    return details["root_duration_seconds"], details["timing_error"]


def _output_directory(root: Path, snapshot: str | None) -> None:
    if root.exists() and any(root.iterdir()):
        raise ScenarioError("output directory must be empty or absent")
    if snapshot is not None:
        source = Path(snapshot).resolve()
        destination = root.resolve()
        if source == destination or source in destination.parents:
            raise ScenarioError("output directory cannot be inside the snapshot")
    root.mkdir(parents=True, exist_ok=True)


def run_scenario(
    scenario_filename: str | os.PathLike[str],
    output_directory: str | os.PathLike[str],
    *,
    allow_paid: bool = False,
) -> dict[str, Any]:
    """Execute all ABBA blocks serially and return the raw result document."""
    scenario = load_scenario(scenario_filename)
    validate_paid(scenario, allow_paid)
    output = Path(output_directory).expanduser().resolve()
    _output_directory(output, scenario["snapshot"])
    raw_path = output / RAW_NAME
    raw: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "scenario": scenario,
        "started_at": _utc_now(),
        "finished_at": None,
        "status": "running",
        "runs": [],
    }
    atomic_write_json(raw_path, raw)
    blocks = ([("pilot", index) for index in range(scenario["pilot"])]
              + [("repetition", index) for index in range(scenario["repetitions"])])
    sequence = 0
    for block_index, (phase, phase_index) in enumerate(blocks):
        for position, name in enumerate(SEQUENCE):
            variant = scenario[name]
            run_directory = output / (
                f"{sequence:04d}-{phase}-{phase_index:04d}-{name}"
            )
            run_directory.mkdir()
            # Keep timing outside the product output: an unowned non-empty output
            # directory is intentionally rejected by the pipeline.
            timing_path = output / f"{run_directory.name}.timing.jsonl"
            snapshot_error = None
            if scenario["snapshot"] is not None:
                try:
                    shutil.copytree(
                        scenario["snapshot"], run_directory, dirs_exist_ok=True
                    )
                except OSError as error:
                    snapshot_error = f"snapshot restore failed: {type(error).__name__}"
            try:
                timing_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                snapshot_error = "timing path is not a writable file"
            argv = [
                arg.replace("{output}", str(run_directory))
                   .replace("{timing}", str(timing_path))
                for arg in variant["argv"]
            ]
            commit, dirty = _git_state(variant["cwd"])
            record: dict[str, Any] = {
                "sequence": sequence,
                "block": block_index,
                "position": position,
                "phase": phase,
                "phase_index": phase_index,
                "pilot": phase == "pilot",
                "variant": name,
                "sample_id": scenario["sample_id"],
                "cache_state": scenario["cache_state"],
                "cache_snapshot_id": scenario["cache_snapshot_id"],
                "cwd": variant["cwd"],
                "output_directory": str(run_directory),
                "argv": argv,
                "commit": commit,
                "dirty": dirty,
                "started_at": _utc_now(),
                "wall_seconds": 0.0,
                "returncode": None,
                "timing": None,
                "timing_format": None,
                "root_duration_seconds": None,
                "http_attempts": 0,
                "http_429": 0,
                "error_spans": 0,
            }
            started = time.perf_counter()
            if snapshot_error is not None:
                record["error"] = snapshot_error
            else:
                try:
                    completed = subprocess.run(argv, cwd=variant["cwd"], check=False)
                    record["returncode"] = completed.returncode
                except OSError as error:
                    record["returncode"] = 127
                    record["error"] = f"process launch failed: {type(error).__name__}"
            record["wall_seconds"] = time.perf_counter() - started
            if timing_path.is_file():
                record["timing"] = str(timing_path)
                details = _read_timing_details(timing_path)
                for key in ("root_duration_seconds", "timing_format", *TIMING_COUNTERS):
                    record[key] = details[key]
                if details["timing_error"] is not None:
                    record["timing_error"] = details["timing_error"]
            record["finished_at"] = _utc_now()
            raw["runs"].append(record)
            atomic_write_json(raw_path, raw)
            sequence += 1
    raw["status"] = "completed"
    raw["finished_at"] = _utc_now()
    atomic_write_json(raw_path, raw)
    summarize(output)
    return raw


def nearest_rank(values: list[float], percentile: float) -> float | None:
    """Return nearest-rank percentile; P95 of 1..20 is 19, not an interpolation."""
    clean = sorted(value for value in values if math.isfinite(value))
    if not clean:
        return None
    if not 0 <= percentile <= 100:
        raise ValueError("percentile must be between 0 and 100")
    rank = max(1, math.ceil(percentile / 100 * len(clean)))
    return clean[rank - 1]


def _counter(value: Any) -> int:
    return value if _is_int(value) and value >= 0 else 0


def _record_timing(record: dict[str, Any]) -> dict[str, Any]:
    timing = record.get("timing")
    parsed = (_read_timing_details(Path(timing))
              if isinstance(timing, str) else _empty_timing_details())
    result = {
        "root_duration_seconds": _number(record.get("root_duration_seconds")),
    }
    if result["root_duration_seconds"] is None:
        result["root_duration_seconds"] = parsed["root_duration_seconds"]
    for key in TIMING_COUNTERS:
        result[key] = _counter(record[key]) if key in record else parsed[key]
    return result


def _record_root_duration(record: dict[str, Any]) -> float | None:
    return _record_timing(record)["root_duration_seconds"]


def _variant_summary(records: list[dict[str, Any]]) -> dict[str, Any]:
    wall = [_number(record.get("wall_seconds")) for record in records]
    wall_values = [value for value in wall if value is not None]
    timings = [_record_timing(record) for record in records]
    root_values = [value["root_duration_seconds"] for value in timings
                   if value["root_duration_seconds"] is not None]
    result = {
        "n": len(records),
        "wall_p50": nearest_rank(wall_values, 50),
        "wall_p95": nearest_rank(wall_values, 95),
        "root_duration_n": len(root_values),
        "root_duration_p50": nearest_rank(root_values, 50),
        "root_duration_p95": nearest_rank(root_values, 95),
        "failures": sum(record.get("returncode") != 0 for record in records),
        "timing_n": sum(isinstance(record.get("timing"), str) for record in records),
    }
    for key in TIMING_COUNTERS:
        result[key] = sum(value[key] for value in timings)
    return result


def _phase_variants(runs: list[Any], phase: str) -> dict[str, Any]:
    return {
        name: _variant_summary([
            record for record in runs
            if isinstance(record, dict) and record.get("phase") == phase
            and record.get("variant") == name
        ])
        for name in VARIANTS
    }


def build_summary(raw: dict[str, Any]) -> dict[str, Any]:
    """Separate formal and pilot statistics, including observed span counters."""
    runs = raw.get("runs", [])
    if not isinstance(runs, list):
        raise ScenarioError("raw.json runs must be an array")
    measured_run_count = sum(
        isinstance(record, dict) and record.get("phase") == "repetition"
        for record in runs
    )
    pilot_run_count = sum(
        isinstance(record, dict) and record.get("phase") == "pilot"
        for record in runs
    )
    scenario = raw.get("scenario", {})
    return {
        "schema_version": SCHEMA_VERSION,
        "sample_id": scenario.get("sample_id"),
        "cache_state": scenario.get("cache_state"),
        "cache_snapshot_id": scenario.get("cache_snapshot_id"),
        "order": ORDER,
        "run_count": len(runs),
        "measured_run_count": measured_run_count,
        "pilot_run_count": pilot_run_count,
        "variants": _phase_variants(runs, "repetition"),
        "pilot_variants": (_phase_variants(runs, "pilot")
                           if pilot_run_count else {}),
    }


def summarize(input_directory: str | os.PathLike[str]) -> dict[str, Any]:
    """Read DIR/raw.json and atomically write DIR/summary.json."""
    directory = Path(input_directory).expanduser().resolve()
    try:
        with (directory / RAW_NAME).open(encoding="utf-8") as handle:
            raw = json.load(handle)
    except (OSError, json.JSONDecodeError) as error:
        raise ScenarioError(f"cannot read {RAW_NAME}: {error}") from error
    if not isinstance(raw, dict):
        raise ScenarioError("raw.json must contain an object")
    summary = build_summary(raw)
    atomic_write_json(directory / SUMMARY_NAME, summary)
    return summary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Independent-process serial ABBA performance baselines.",
        epilog=README,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run a scenario")
    run.add_argument("--scenario", required=True, help="scenario JSON path")
    run.add_argument("--output", required=True, help="empty output directory")
    run.add_argument("--allow-paid", action="store_true",
                     help="authorize explicit or conservatively inferred paid work")
    summary = commands.add_parser("summarize", help="summarize an existing run")
    summary.add_argument("--input", required=True, help="directory containing raw.json")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point; returns 0, 1 for measured child failures, or 2 on error."""
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            raw = run_scenario(args.scenario, args.output, allow_paid=args.allow_paid)
            failures = sum(record["returncode"] != 0 for record in raw["runs"])
            print(json.dumps({
                "raw": str(Path(args.output).expanduser().resolve() / RAW_NAME),
                "summary": str(Path(args.output).expanduser().resolve() / SUMMARY_NAME),
                "runs": len(raw["runs"]),
                "failures": failures,
            }, ensure_ascii=False))
            return 1 if failures else 0
        summary = summarize(args.input)
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
        return 0
    except ScenarioError as error:
        print(f"perf_ab: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
