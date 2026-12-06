import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("perf_ab", ROOT / "scripts" / "perf_ab.py")
perf_ab = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(perf_ab)


# Same schema and field shapes as pipeline.tracing._TimingSession.write.
REAL_TIMING_JSONL = """\
{"schema_version":1,"run_id":"0123456789abcdef0123456789abcdef","archive_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","span_id":"10000000000000000000000000000000","parent_span_id":null,"name":"langfuse.initialize","start_utc":"2026-12-04T10:00:00.000Z","duration_ms":1.25,"status":"ok","error_type":null,"attributes":{"http_status":429},"command":"review","metadata":{"sample_id":"wpt-local"}}
{"schema_version":1,"run_id":"0123456789abcdef0123456789abcdef","archive_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","span_id":"20000000000000000000000000000000","parent_span_id":"50000000000000000000000000000000","name":"nervgate.http","start_utc":"2026-12-04T10:00:01.000Z","duration_ms":100.0,"status":"ok","error_type":null,"attributes":{"http_method":"POST","http_status":202}}
{"schema_version":1,"run_id":"0123456789abcdef0123456789abcdef","archive_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","span_id":"30000000000000000000000000000000","parent_span_id":"50000000000000000000000000000000","name":"nervgate.http","start_utc":"2026-12-04T10:00:02.000Z","duration_ms":200.0,"status":"error","error_type":"RuntimeError","attributes":{"http_method":"GET","http_status":429}}
{"schema_version":1,"run_id":"0123456789abcdef0123456789abcdef","archive_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","span_id":"40000000000000000000000000000000","parent_span_id":"50000000000000000000000000000000","name":"render.typeset","start_utc":"2026-12-04T10:00:03.000Z","duration_ms":50.0,"status":"error","error_type":"ValueError","attributes":{"card_kind":"hero"}}
{"schema_version":1,"run_id":"0123456789abcdef0123456789abcdef","archive_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","span_id":"50000000000000000000000000000000","parent_span_id":null,"name":"ozon.review","start_utc":"2026-12-04T10:00:00.000Z","duration_ms":2500.0,"status":"error","error_type":"RuntimeError","attributes":{},"command":"review","metadata":{"sample_id":"wpt-local","cache_state":"cold"}}
"""


class PerfABTests(unittest.TestCase):
    def setUp(self):
        self.temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temporary)
        self.cwd_a = self.root / "cwd-a"
        self.cwd_b = self.root / "cwd-b"
        self.cwd_a.mkdir()
        self.cwd_b.mkdir()

    def write_scenario(self, argv_a, argv_b, *, name="scenario.json", **changes):
        data = {
            "sample_id": "offline-sample",
            "cache_state": "warm",
            "cache_snapshot_id": "snapshot-v1",
            "pilot": 0,
            "repetitions": 1,
            "order": "ABBA",
            "paid": False,
            "a": {"argv": argv_a, "cwd": str(self.cwd_a)},
            "b": {"argv": argv_b, "cwd": str(self.cwd_b)},
        }
        data.update(changes)
        path = self.root / name
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def invoke(self, arguments):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = perf_ab.main(arguments)
        return result, stdout.getvalue(), stderr.getvalue()

    def test_abba_placeholders_cwd_and_independent_snapshot_restore(self):
        snapshot = self.root / "snapshot"
        snapshot.mkdir()
        (snapshot / "restored.txt").write_text("from snapshot", encoding="utf-8")
        code = (
            "import json, os, sys; from pathlib import Path; "
            "out=Path(sys.argv[1]); timing=Path(sys.argv[2]); label=sys.argv[3]; "
            "expected=Path(sys.argv[4]); "
            "assert (out / 'restored.txt').read_text() == 'from snapshot'; "
            "assert Path.cwd() == expected.resolve(); "
            "(out / 'marker.json').write_text(json.dumps({"
            "'output': str(out), 'timing': str(timing), 'label': label})); "
            "timing.write_text(json.dumps({'root': {'duration_seconds': "
            "(100.0 if '-pilot-' in out.name else "
            "{'a': 1.0, 'b': 2.0}[label])}}))"
        )
        argv_a = [sys.executable, "-c", code, "{output}", "{timing}", "a",
                  str(self.cwd_a)]
        argv_b = [sys.executable, "-c", code, "{output}", "{timing}", "b",
                  str(self.cwd_b)]
        scenario = self.write_scenario(argv_a, argv_b, pilot=1, repetitions=1,
                                       snapshot=str(snapshot))
        output = self.root / "results"
        secret = "PERF_AB_TEST_SECRET_MUST_NOT_BE_SAVED"
        with patch.dict(os.environ, {"PERF_AB_TEST_SECRET": secret}):
            result, _, errors = self.invoke([
                "run", "--scenario", str(scenario), "--output", str(output)
            ])
        self.assertEqual(result, 0, errors)
        raw = json.loads((output / "raw.json").read_text(encoding="utf-8"))
        self.assertEqual([run["variant"] for run in raw["runs"]],
                         ["a", "b", "b", "a"] * 2)
        self.assertEqual([run["phase"] for run in raw["runs"]],
                         ["pilot"] * 4 + ["repetition"] * 4)
        self.assertEqual(len({run["output_directory"] for run in raw["runs"]}), 8)
        for run in raw["runs"]:
            run_output = Path(run["output_directory"])
            marker = json.loads((run_output / "marker.json").read_text(encoding="utf-8"))
            self.assertEqual(marker["output"], str(run_output))
            self.assertEqual(Path(marker["timing"]).parent, output.resolve())
            self.assertEqual(run["timing"], marker["timing"])
            self.assertEqual(run["returncode"], 0)
            self.assertIn("commit", run)
            self.assertIn("dirty", run)
            self.assertGreaterEqual(run["wall_seconds"], 0)
            self.assertEqual((run_output / "restored.txt").read_text(encoding="utf-8"),
                             "from snapshot")
            self.assertNotIn("{output}", " ".join(run["argv"]))
            self.assertNotIn("{timing}", " ".join(run["argv"]))
        serialized = (output / "raw.json").read_text(encoding="utf-8")
        self.assertNotIn(secret, serialized)
        self.assertNotIn('"env"', serialized)
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["run_count"], 8)
        self.assertEqual(summary["measured_run_count"], 4)
        self.assertEqual(summary["pilot_run_count"], 4)
        self.assertEqual(summary["variants"]["a"]["n"], 2)
        self.assertEqual(summary["variants"]["b"]["n"], 2)
        self.assertEqual(summary["variants"]["a"]["root_duration_p50"], 1.0)
        self.assertEqual(summary["variants"]["a"]["root_duration_p95"], 1.0)
        self.assertEqual(summary["variants"]["b"]["root_duration_p50"], 2.0)
        self.assertEqual(summary["variants"]["b"]["root_duration_p95"], 2.0)
        self.assertEqual(summary["variants"]["a"]["timing_n"], 2)
        self.assertEqual(summary["pilot_variants"]["a"]["n"], 2)
        self.assertEqual(summary["pilot_variants"]["b"]["n"], 2)
        self.assertEqual(summary["pilot_variants"]["a"]["root_duration_p50"], 100.0)
        self.assertEqual(summary["pilot_variants"]["b"]["root_duration_p95"], 100.0)
        self.assertEqual(list(output.glob("*.tmp")), [])

    def test_missing_timing_and_child_failures_are_recorded_and_summarized(self):
        scenario = self.write_scenario(
            [sys.executable, "-c", "raise SystemExit(7)"],
            [sys.executable, "-c", "pass"],
            cache_state="cold",
            cache_snapshot_id=None,
        )
        output = self.root / "failures"
        result, _, errors = self.invoke([
            "run", "--scenario", str(scenario), "--output", str(output)
        ])
        self.assertEqual(result, 1, errors)
        raw = json.loads((output / "raw.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["status"], "completed")
        self.assertEqual([run["returncode"] for run in raw["runs"]], [7, 0, 0, 7])
        self.assertTrue(all(run["timing"] is None for run in raw["runs"]))
        self.assertTrue(all(run["root_duration_seconds"] is None for run in raw["runs"]))
        result, stdout, errors = self.invoke(["summarize", "--input", str(output)])
        self.assertEqual(result, 0, errors)
        summary = json.loads(stdout)
        self.assertEqual(summary["variants"]["a"]["failures"], 2)
        self.assertEqual(summary["variants"]["b"]["failures"], 0)
        self.assertEqual(summary["variants"]["a"]["root_duration_n"], 0)
        self.assertIsNone(summary["variants"]["a"]["root_duration_p50"])
        self.assertIsNone(summary["variants"]["a"]["root_duration_p95"])
        self.assertIsNotNone(summary["variants"]["a"]["wall_p50"])
        self.assertEqual(summary["variants"]["a"]["timing_n"], 0)
        self.assertEqual(summary["variants"]["a"]["http_attempts"], 0)
        self.assertEqual(summary["variants"]["a"]["http_429"], 0)
        self.assertEqual(summary["variants"]["a"]["error_spans"], 0)
        self.assertEqual(summary["run_count"], 4)
        self.assertEqual(summary["measured_run_count"], 4)
        self.assertEqual(summary["pilot_run_count"], 0)
        self.assertEqual(summary["pilot_variants"], {})
        self.assertEqual(summary, json.loads(
            (output / "summary.json").read_text(encoding="utf-8")
        ))

    def test_real_jsonl_root_duration_span_counters_and_bad_line_error(self):
        for root_name in ("ozon.run", "ozon.review"):
            with self.subTest(root_name=root_name):
                path = self.root / f"{root_name}.jsonl"
                path.write_text(REAL_TIMING_JSONL.replace("ozon.review", root_name),
                                encoding="utf-8")
                duration, error = perf_ab._read_timing(path)
                self.assertEqual(duration, 2.5)
                self.assertIsNone(error)
                details = perf_ab._read_timing_details(path)
                self.assertEqual(details["timing_format"], "jsonl")
                self.assertEqual(details["http_attempts"], 2)
                self.assertEqual(details["http_429"], 1)
                self.assertEqual(details["error_spans"], 3)
        bad = self.root / "bad-line.jsonl"
        bad.write_text(REAL_TIMING_JSONL + "{not valid json}\n", encoding="utf-8")
        duration, error = perf_ab._read_timing(bad)
        self.assertEqual(duration, 2.5)
        self.assertIn("line 6", error)
        self.assertIn("JSONDecodeError", error)
        details = perf_ab._read_timing_details(bad)
        self.assertEqual(details["http_attempts"], 2)
        self.assertEqual(details["http_429"], 1)
        self.assertEqual(details["error_spans"], 3)

    def test_summary_separates_formal_pilot_and_observed_http_counters(self):
        formal_timing = self.root / "formal.jsonl"
        formal_timing.write_text(REAL_TIMING_JSONL, encoding="utf-8")
        pilot_timing = self.root / "pilot.json"
        pilot_timing.write_text(json.dumps({"root": {"duration_ms": 9000}}),
                                encoding="utf-8")
        raw = {
            "scenario": {"sample_id": "s", "cache_state": "cold",
                         "cache_snapshot_id": "c"},
            "runs": [
                {"variant": "a", "phase": "repetition", "wall_seconds": 3.0,
                 "returncode": 0, "timing": str(formal_timing)},
                {"variant": "b", "phase": "repetition", "wall_seconds": 4.0,
                 "returncode": 1, "timing": None},
                {"variant": "a", "phase": "pilot", "wall_seconds": 100.0,
                 "returncode": 0, "timing": str(pilot_timing)},
            ],
        }
        summary = perf_ab.build_summary(raw)
        self.assertEqual(summary["run_count"], 3)
        self.assertEqual(summary["measured_run_count"], 2)
        self.assertEqual(summary["pilot_run_count"], 1)
        formal_a = summary["variants"]["a"]
        self.assertEqual(formal_a["n"], 1)
        self.assertEqual(formal_a["wall_p95"], 3.0)
        self.assertEqual(formal_a["root_duration_p50"], 2.5)
        self.assertEqual(formal_a["timing_n"], 1)
        self.assertEqual(formal_a["http_attempts"], 2)
        self.assertEqual(formal_a["http_429"], 1)
        self.assertEqual(formal_a["error_spans"], 3)
        formal_b = summary["variants"]["b"]
        self.assertEqual(formal_b["n"], 1)
        self.assertEqual(formal_b["failures"], 1)
        self.assertEqual(formal_b["timing_n"], 0)
        self.assertEqual(formal_b["http_attempts"], 0)
        self.assertEqual(formal_b["http_429"], 0)
        self.assertEqual(formal_b["error_spans"], 0)
        self.assertEqual(summary["pilot_variants"]["a"]["wall_p95"], 100.0)
        self.assertEqual(summary["pilot_variants"]["a"]["root_duration_p95"], 9.0)
        self.assertEqual(summary["pilot_variants"]["a"]["http_attempts"], 0)
        self.assertEqual(summary["pilot_variants"]["b"]["n"], 0)

    def test_paid_guards_reject_before_creating_output_or_launching(self):
        safe = [sys.executable, "-c", "pass"]
        for index, token in enumerate(("nervgate", "review", "/tmp/preview")):
            with self.subTest(token=token):
                scenario = self.write_scenario(
                    [token], safe, name=f"cold-{index}.json", cache_state="cold"
                )
                output = self.root / f"blocked-cold-{index}"
                result, _, errors = self.invoke([
                    "run", "--scenario", str(scenario), "--output", str(output)
                ])
                self.assertEqual(result, 2)
                self.assertIn("--allow-paid", errors)
                self.assertFalse(output.exists())
        scenario = self.write_scenario(safe, safe, name="explicit-paid.json",
                                       cache_state="hot", paid=True)
        output = self.root / "blocked-explicit"
        result, _, errors = self.invoke([
            "run", "--scenario", str(scenario), "--output", str(output)
        ])
        self.assertEqual(result, 2)
        self.assertIn("paid=true", errors)
        self.assertFalse(output.exists())
        result, _, errors = self.invoke([
            "run", "--scenario", str(scenario), "--output", str(output),
            "--allow-paid",
        ])
        self.assertEqual(result, 0, errors)
        self.assertTrue((output / "summary.json").is_file())
        self.assertIn("paid=true", perf_ab.README)
        self.assertIn("more reliable", perf_ab.README)

    def test_summarize_uses_fixed_nearest_rank_p95_and_counts_failures(self):
        runs = []
        for index in range(20):
            runs.append({
                "variant": "a",
                "phase": "repetition",
                "wall_seconds": float(index + 1),
                "root_duration_seconds": float(index + 101),
                "returncode": 1 if index == 7 else 0,
            })
        runs.append({"variant": "b", "phase": "repetition", "wall_seconds": 5.0,
                     "returncode": 0, "timing": None})
        raw = {
            "scenario": {"sample_id": "s", "cache_state": "warm",
                         "cache_snapshot_id": "c"},
            "runs": runs,
        }
        output = self.root / "summary-only"
        output.mkdir()
        perf_ab.atomic_write_json(output / "raw.json", raw)
        result, _, errors = self.invoke(["summarize", "--input", str(output)])
        self.assertEqual(result, 0, errors)
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        a = summary["variants"]["a"]
        self.assertEqual(a["n"], 20)
        self.assertEqual(a["wall_p50"], 10.0)
        self.assertEqual(a["wall_p95"], 19.0)
        self.assertEqual(a["root_duration_p50"], 110.0)
        self.assertEqual(a["root_duration_p95"], 119.0)
        self.assertEqual(a["failures"], 1)
        self.assertEqual(summary["variants"]["b"]["root_duration_n"], 0)
        self.assertIsNone(summary["variants"]["b"]["root_duration_p95"])
        self.assertEqual(perf_ab.nearest_rank(list(range(1, 21)), 95), 19)


if __name__ == "__main__":
    unittest.main()
