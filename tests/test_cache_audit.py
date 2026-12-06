import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "cache_audit", ROOT / "scripts" / "cache_audit.py"
)
cache_audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cache_audit)


class CacheAuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temporary)

    def invoke(self, arguments):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = cache_audit.main(arguments)
        return result, stdout.getvalue(), stderr.getvalue()

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def freeze_tree(self, tree, name="manifest.json"):
        output = self.root / name
        result, stdout, errors = self.invoke([
            "freeze", "--root", str(tree), "--output", str(output)
        ])
        self.assertEqual(result, 0, errors)
        return output, json.loads(stdout)

    def verify_tree(self, tree, manifest):
        result, stdout, errors = self.invoke([
            "verify", "--root", str(tree), "--manifest", str(manifest)
        ])
        return result, json.loads(stdout), errors

    def test_freeze_is_deterministic_and_includes_empty_directories_and_files(self):
        tree = self.root / "tree"
        (tree / "empty").mkdir(parents=True)
        (tree / "nested").mkdir()
        (tree / "nested" / "空.txt").write_text("你好", encoding="utf-8")
        (tree / "zero").write_bytes(b"")
        first, first_summary = self.freeze_tree(tree, "first.json")
        second, second_summary = self.freeze_tree(tree, "second.json")
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(first_summary, second_summary)
        manifest = json.loads(first.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["algorithm"], "sha256")
        self.assertEqual(manifest["directories"], [".", "empty", "nested"])
        self.assertEqual([item["path"] for item in manifest["files"]],
                         ["nested/空.txt", "zero"])
        self.assertEqual(manifest["files"][1]["size"], 0)
        self.assertEqual(manifest["files"][1]["sha256"], hashlib.sha256(b"").hexdigest())
        canonical = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":"), allow_nan=False).encode("utf-8")
        self.assertEqual(first_summary["manifest_sha256"],
                         hashlib.sha256(canonical).hexdigest())
        self.assertNotIn("manifest_sha256", manifest)
        self.assertNotIn("mtime", first.read_text(encoding="utf-8"))
        self.assertEqual(first_summary["directory_count"], 3)
        self.assertEqual(first_summary["file_count"], 2)
        result, report, _ = self.verify_tree(tree, first)
        self.assertEqual(result, 0)
        self.assertTrue(report["ok"])
        self.assertEqual(report["expected_manifest_sha256"],
                         report["actual_manifest_sha256"])

    def test_freeze_rejects_output_inside_root_and_overwrite(self):
        tree = self.root / "tree"
        tree.mkdir()
        result, _, errors = self.invoke([
            "freeze", "--root", str(tree), "--output", str(tree / "manifest.json")
        ])
        self.assertEqual(result, 2)
        self.assertIn("outside root", errors)
        output, _ = self.freeze_tree(tree)
        result, _, errors = self.invoke([
            "freeze", "--root", str(tree), "--output", str(output)
        ])
        self.assertEqual(result, 2)
        self.assertIn("already exists", errors)

    def test_verify_reports_missing_extra_size_and_same_size_digest_changes(self):
        tree = self.root / "tree"
        tree.mkdir()
        (tree / "missing").write_text("gone", encoding="utf-8")
        (tree / "same-size").write_text("aaaa", encoding="utf-8")
        (tree / "resized").write_text("before", encoding="utf-8")
        manifest, _ = self.freeze_tree(tree)
        (tree / "missing").unlink()
        (tree / "extra").write_text("new", encoding="utf-8")
        (tree / "same-size").write_text("bbbb", encoding="utf-8")
        (tree / "resized").write_text("after-and-longer", encoding="utf-8")
        result, report, _ = self.verify_tree(tree, manifest)
        self.assertEqual(result, 1)
        self.assertFalse(report["ok"])
        self.assertEqual(report["missing_files"], ["missing"])
        self.assertEqual(report["extra_files"], ["extra"])
        self.assertEqual([item["path"] for item in report["digest_mismatches"]],
                         ["resized", "same-size"])
        self.assertEqual([item["path"] for item in report["size_mismatches"]],
                         ["resized"])
        self.assertNotEqual(report["expected_manifest_sha256"],
                            report["actual_manifest_sha256"])

    def test_verify_reports_directory_and_file_type_changes_without_duplicate_diffs(self):
        for original_type in ("file", "directory"):
            with self.subTest(original_type=original_type):
                tree = self.root / f"tree-{original_type}"
                tree.mkdir()
                if original_type == "file":
                    (tree / "node").write_text("x", encoding="utf-8")
                else:
                    (tree / "node").mkdir()
                manifest, _ = self.freeze_tree(tree, f"{original_type}.json")
                if original_type == "file":
                    (tree / "node").unlink()
                    (tree / "node").mkdir()
                else:
                    (tree / "node").rmdir()
                    (tree / "node").write_text("x", encoding="utf-8")
                result, report, _ = self.verify_tree(tree, manifest)
                self.assertEqual(result, 1)
                self.assertEqual([item["path"] for item in report["type_changes"]],
                                 ["node"])
                self.assertEqual(report["missing_files"], [])
                self.assertEqual(report["extra_files"], [])
                self.assertEqual(report["missing_directories"], [])
                self.assertEqual(report["extra_directories"], [])

    def test_freeze_and_verify_reject_root_and_nested_symlinks(self):
        tree = self.root / "tree"
        tree.mkdir()
        (tree / "target").write_text("x", encoding="utf-8")
        (tree / "link").symlink_to(tree / "target")
        result, _, errors = self.invoke([
            "freeze", "--root", str(tree), "--output", str(self.root / "bad.json")
        ])
        self.assertEqual(result, 2)
        self.assertIn("symlink", errors)
        (tree / "link").unlink()
        manifest, _ = self.freeze_tree(tree)
        (tree / "link").symlink_to(tree / "target")
        result, _, errors = self.invoke([
            "verify", "--root", str(tree), "--manifest", str(manifest)
        ])
        self.assertEqual(result, 2)
        self.assertIn("symlink", errors)
        root_link = self.root / "root-link"
        root_link.symlink_to(tree, target_is_directory=True)
        result, _, _ = self.invoke([
            "freeze", "--root", str(root_link), "--output", str(self.root / "root.json")
        ])
        self.assertEqual(result, 2)

    def test_verify_rejects_unsafe_duplicate_conflicting_and_malformed_manifests(self):
        valid_file = {"path": "a", "size": 0, "sha256": "0" * 64}
        cases = {
            "traversal": {"schema_version": 1, "algorithm": "sha256",
                          "directories": ["."],
                          "files": [dict(valid_file, path="../a")]},
            "absolute": {"schema_version": 1, "algorithm": "sha256",
                         "directories": ["."],
                         "files": [dict(valid_file, path="/a")]},
            "backslash": {"schema_version": 1, "algorithm": "sha256",
                          "directories": ["."],
                          "files": [dict(valid_file, path="a\\b")]},
            "nul": {"schema_version": 1, "algorithm": "sha256",
                    "directories": ["."],
                    "files": [dict(valid_file, path="a\x00b")]},
            "duplicate-file": {"schema_version": 1, "algorithm": "sha256",
                               "directories": ["."], "files": [valid_file, valid_file]},
            "duplicate-directory": {"schema_version": 1, "algorithm": "sha256",
                                    "directories": [".", "."], "files": []},
            "direct-conflict": {"schema_version": 1, "algorithm": "sha256",
                                "directories": [".", "a"], "files": [valid_file]},
            "ancestor-conflict": {"schema_version": 1, "algorithm": "sha256",
                                  "directories": ["."],
                                  "files": [valid_file, dict(valid_file, path="a/b")]},
            "bad-hash": {"schema_version": 1, "algorithm": "sha256",
                         "directories": ["."],
                         "files": [dict(valid_file, sha256="xyz")]},
            "negative-size": {"schema_version": 1, "algorithm": "sha256",
                              "directories": ["."],
                              "files": [dict(valid_file, size=-1)]},
            "unknown-schema": {"schema_version": 2, "algorithm": "sha256",
                               "directories": ["."], "files": []},
        }
        tree = self.root / "tree"
        tree.mkdir()
        for name, manifest in cases.items():
            with self.subTest(name=name):
                path = self.write_json(self.root / f"{name}.json", manifest)
                result, _, errors = self.invoke([
                    "verify", "--root", str(tree), "--manifest", str(path)
                ])
                self.assertEqual(result, 2)
                self.assertIn("cache_audit:", errors)

    @staticmethod
    def vector(product="hit", plan="hit", cloud=None, review=None):
        return {"product": product, "plan": plan,
                "cloud_originals": {"hero": "hit"} if cloud is None else cloud,
                "final_reviews": {"hero": "hit"} if review is None else review}

    def expected(self, *, a=None, b=None):
        return {"schema_version": 1, "extractor": "ozon-timing-v1",
                "variants": {"a": self.vector() if a is None else a,
                             "b": self.vector() if b is None else b}}

    @staticmethod
    def span(name, number, *, run_id="run-1", attributes=None, parent="root",
             status="ok", span_id=None):
        return {"schema_version": 1, "run_id": run_id,
                "span_id": f"{name}-{number}" if span_id is None else span_id,
                "parent_span_id": parent, "name": name, "status": status,
                "duration_ms": 1, "attributes": {} if attributes is None else attributes}

    def timing_spans(self, observations=None, *, run_id="run-1", root=True,
                     other_root=True):
        spans = []
        if other_root:
            spans.append(self.span("langfuse.initialize", 0, run_id=run_id,
                                   parent=None, span_id="initialize"))
        if root:
            spans.append(self.span("ozon.review", 0, run_id=run_id, parent=None,
                                   span_id="root"))
        for number, (name, attributes) in enumerate(observations or [], 1):
            spans.append(self.span(name, number, run_id=run_id, attributes=attributes))
        return spans

    @staticmethod
    def observations(product="hit", plan="hit", cloud="hit", review="hit"):
        result = [("load_product", {"cache_status": product}),
                  ("plan_cards", {"cache_status": plan})]
        if cloud is not None:
            result.append(("render_card", {"card_kind": "hero", "cache_status": cloud}))
        if review is not None:
            result.append(("review.cache", {"card_kind": "hero", "cache_status": review}))
        return result

    def write_timing(self, path, spans=None, *, observations=None, raw_text=None):
        if raw_text is not None:
            path.write_text(raw_text, encoding="utf-8")
        else:
            if spans is None:
                spans = self.timing_spans(observations)
            path.write_text("".join(json.dumps(span) + "\n" for span in spans),
                            encoding="utf-8")
        return path

    def run_record(self, sequence, timing, *, variant="a", phase="repetition",
                   returncode=0, **extra):
        return {"sequence": sequence, "variant": variant, "phase": phase,
                "returncode": returncode, "timing": str(timing) if timing else None,
                **extra}

    def run_audit(self, runs, expected=None, name="case"):
        directory = self.root / name
        directory.mkdir()
        raw = self.write_json(directory / "raw.json", {
            "schema_version": 2, "status": "completed", "runs": runs
        })
        expected_path = self.write_json(
            directory / "expected.json", self.expected() if expected is None else expected
        )
        output = directory / "report.json"
        code, stdout, errors = self.invoke([
            "audit", "--raw", str(raw), "--expected", str(expected_path),
            "--output", str(output)
        ])
        report = json.loads(output.read_text(encoding="utf-8")) if output.exists() else None
        return code, report, json.loads(stdout) if stdout else None, errors

    def test_single_run_all_four_vectors_pass_and_duplicate_observations_are_counted(self):
        observations = self.observations()
        observations.insert(1, ("load_product", {"cache_status": "hit"}))
        timing = self.write_timing(self.root / "pass.jsonl", observations=observations)
        code, report, summary, errors = self.run_audit(
            [self.run_record(0, timing)], name="pass"
        )
        self.assertEqual(code, 0, errors)
        self.assertTrue(report["ok"])
        self.assertTrue(report["healthy"])
        self.assertTrue(report["runs"][0]["verifiable"])
        run = report["runs"][0]
        self.assertEqual(run["targets"]["product"],
                         {"expected": "hit", "actual": "hit", "observations": 2})
        self.assertEqual(run["targets"]["plan"]["actual"], "hit")
        self.assertEqual(run["targets"]["cloud_originals"]["hero"]["actual"], "hit")
        self.assertEqual(run["targets"]["final_reviews"]["hero"]["actual"], "hit")
        self.assertEqual(run["deviations"], [])
        self.assertEqual(summary["run_count"], 1)
        self.assertEqual(list((self.root / "pass").glob("*.tmp")), [])

    def test_hit_miss_not_applicable_and_wildcard_with_specific_override(self):
        vector = self.vector(product="hit", plan="miss",
                             cloud={"*": "miss", "hero": "hit",
                                    "local": "not_applicable"},
                             review={"*": "not_applicable"})
        observations = self.observations(product="hit", plan="miss", cloud="hit",
                                         review=None)
        observations.append(("render_card", {"card_kind": "detail",
                                             "cache_status": "miss"}))
        observations.append(("render_card", {"card_kind": "local",
                                             "cache_status": "not_applicable"}))
        timing = self.write_timing(self.root / "wild.jsonl", observations=observations)
        code, report, _, errors = self.run_audit(
            [self.run_record(0, timing)],
            self.expected(a=vector, b=vector), name="wild"
        )
        self.assertEqual(code, 0, errors)
        targets = report["runs"][0]["targets"]
        self.assertEqual(targets["plan"]["actual"], "miss")
        self.assertEqual(targets["cloud_originals"]["hero"]["expected"], "hit")
        self.assertEqual(targets["cloud_originals"]["detail"]["expected"], "miss")
        self.assertEqual(targets["cloud_originals"]["local"]["actual"], "not_applicable")
        self.assertEqual(targets["final_reviews"], {})

    def test_cache_deviation_kinds(self):
        cases = [
            ("missing", self.vector(product="hit"),
             self.observations(product=None), "missing_observation", "product"),
            ("unexpected", self.vector(product="not_applicable"),
             self.observations(product="hit"), "unexpected_observation", "product"),
            ("mismatch", self.vector(product="hit"),
             self.observations(product="miss"), "status_mismatch", "product"),
            ("undeclared", self.vector(cloud={}),
             self.observations(cloud="hit"), "missing_expectation", "cloud_originals.hero"),
        ]
        for name, vector, observations, kind, target in cases:
            with self.subTest(name=name):
                # None for scalar observations means an invalid value; omit the span instead.
                observations = [item for item in observations
                                if not (name == "missing" and item[0] == "load_product")]
                timing = self.write_timing(self.root / f"{name}.jsonl",
                                           observations=observations)
                code, report, _, _ = self.run_audit(
                    [self.run_record(0, timing)],
                    self.expected(a=vector, b=vector), name=name
                )
                self.assertEqual(code, 1)
                self.assertFalse(report["ok"])
                deviation = next(item for item in report["runs"][0]["deviations"]
                                 if item["target"] == target)
                self.assertEqual(deviation["kind"], kind)
                if kind == "missing_observation":
                    self.assertEqual(deviation["actual"], "unknown")
                    self.assertEqual(deviation["observations"], 0)

    def test_conflicting_and_invalid_observations_are_evidence_errors(self):
        observations = self.observations()
        observations.append(("load_product", {"cache_status": "miss"}))
        observations.append(("render_card", {"cache_status": "hit"}))
        observations.append(("review.cache", {"card_kind": "hero",
                                              "cache_status": "sometimes"}))
        timing = self.write_timing(self.root / "conflict.jsonl", observations=observations)
        code, report, _, _ = self.run_audit([self.run_record(0, timing)], name="conflict")
        self.assertEqual(code, 1)
        run = report["runs"][0]
        self.assertFalse(run["verifiable"])
        self.assertEqual(run["targets"]["product"]["actual"], "conflict")
        self.assertEqual(run["targets"]["product"]["observations"], 2)
        kinds = {item["kind"] for item in run["evidence_errors"]}
        self.assertIn("conflicting_observation", kinds)
        self.assertEqual(sum(item["kind"] == "invalid_observation"
                             for item in run["evidence_errors"]), 2)

    def test_bad_jsonl_line_retains_partial_actual_but_fails_verification(self):
        spans = self.timing_spans(self.observations())
        text = "".join(json.dumps(span) + "\n" for span in spans)
        text += "\n{not json}\n[]\n"
        timing = self.write_timing(self.root / "bad-line.jsonl", raw_text=text)
        code, report, _, _ = self.run_audit([self.run_record(0, timing)], name="bad-line")
        self.assertEqual(code, 1)
        run = report["runs"][0]
        self.assertFalse(run["verifiable"])
        self.assertEqual(run["targets"]["product"]["actual"], "hit")
        self.assertEqual(sum(item["kind"] == "bad_timing_line"
                             for item in run["evidence_errors"]), 2)
        self.assertEqual(run["deviations"], [])

    def test_missing_or_multiple_roots_runs_and_duplicate_span_ids_fail(self):
        base = self.timing_spans(self.observations())
        cases = {}
        cases["missing-root"] = [span for span in base if span["span_id"] != "root"]
        multi_root = list(base)
        multi_root.append(self.span("ozon.run", 9, parent=None, span_id="root-2"))
        cases["multiple-roots"] = multi_root
        multi_run = list(base)
        multi_run.append(self.span("other", 9, run_id="run-2", span_id="other-run"))
        cases["multiple-runs"] = multi_run
        duplicate = list(base)
        duplicate.append(self.span("load_product", 9, attributes={"cache_status": "hit"},
                                   span_id="load_product-1"))
        cases["duplicate-span"] = duplicate
        for name, spans in cases.items():
            with self.subTest(name=name):
                timing = self.write_timing(self.root / f"{name}.jsonl", spans=spans)
                code, report, _, _ = self.run_audit([self.run_record(0, timing)], name=name)
                self.assertEqual(code, 1)
                self.assertFalse(report["runs"][0]["verifiable"])
                self.assertTrue(report["runs"][0]["evidence_errors"])

    def test_missing_empty_unreadable_shared_and_raw_error_timing_fail(self):
        valid = self.write_timing(self.root / "valid.jsonl",
                                  observations=self.observations())
        empty = self.root / "empty.jsonl"
        empty.write_text("\n", encoding="utf-8")
        missing = self.root / "missing.jsonl"
        cases = [
            ("missing-file", [self.run_record(0, missing)]),
            ("empty", [self.run_record(0, empty)]),
            ("no-timing", [self.run_record(0, None)]),
            ("shared", [self.run_record(0, valid), self.run_record(1, valid, variant="b")]),
            ("raw-error", [self.run_record(0, valid, timing_error="old parse error")]),
        ]
        for name, runs in cases:
            with self.subTest(name=name):
                code, report, _, _ = self.run_audit(runs, name=name)
                self.assertEqual(code, 1)
                self.assertFalse(report["ok"])
                self.assertTrue(all(not run["verifiable"] for run in report["runs"]))
                if name == "raw-error":
                    self.assertEqual(report["runs"][0]["timing_error"], "old parse error")
                    self.assertIn("raw_timing_error", {
                        item["kind"] for item in report["runs"][0]["evidence_errors"]
                    })
                if name == "shared":
                    self.assertTrue(all("shared_timing" in {
                        item["kind"] for item in run["evidence_errors"]
                    } for run in report["runs"]))

    def test_pilot_repetition_and_failed_run_health_are_separate_from_cache_ok(self):
        first = self.write_timing(self.root / "pilot.jsonl",
                                  observations=self.observations())
        second_spans = self.timing_spans(self.observations(), run_id="run-2")
        second_spans.append(self.span("render.failed", 9, run_id="run-2", status="error"))
        second = self.write_timing(self.root / "repetition.jsonl", spans=second_spans)
        runs = [self.run_record(0, first, variant="a", phase="pilot"),
                self.run_record(1, second, variant="b", phase="repetition", returncode=7)]
        code, report, summary, errors = self.run_audit(runs, name="health")
        self.assertEqual(code, 0, errors)
        self.assertTrue(report["ok"])
        self.assertFalse(report["healthy"])
        self.assertEqual([run["phase"] for run in report["runs"]],
                         ["pilot", "repetition"])
        self.assertEqual(report["runs"][0]["run_health"],
                         {"returncode": 0, "error_spans": 0, "ok": True})
        self.assertEqual(report["runs"][1]["run_health"],
                         {"returncode": 7, "error_spans": 1, "ok": False})
        self.assertEqual(summary["failed_run_count"], 1)
        self.assertEqual(summary["error_span_count"], 1)

    def test_raw_schema_and_expected_schema_errors_return_two_without_report(self):
        raw = self.write_json(self.root / "invalid-raw.json", {
            "schema_version": 2, "status": "completed",
            "runs": [self.run_record(0, None), self.run_record(0, None)]
        })
        expected = self.write_json(self.root / "invalid-expected.json", self.expected())
        output = self.root / "invalid-report.json"
        code, _, errors = self.invoke([
            "audit", "--raw", str(raw), "--expected", str(expected), "--output", str(output)
        ])
        self.assertEqual(code, 2)
        self.assertIn("duplicate raw sequence", errors)
        self.assertFalse(output.exists())
        valid_raw = self.write_json(self.root / "valid-raw.json", {
            "schema_version": 2, "status": "completed", "runs": []
        })
        bad_expected = self.expected()
        bad_expected["extractor"] = "other"
        expected = self.write_json(self.root / "bad-expected.json", bad_expected)
        code, _, errors = self.invoke([
            "audit", "--raw", str(valid_raw), "--expected", str(expected),
            "--output", str(output)
        ])
        self.assertEqual(code, 2)
        self.assertFalse(output.exists())
        valid_expected = self.write_json(self.root / "valid-expected.json", self.expected())
        code, _, errors = self.invoke([
            "audit", "--raw", str(valid_raw), "--expected", str(valid_expected),
            "--output", str(output)
        ])
        self.assertEqual(code, 2)
        self.assertIn("must not be empty", errors)
        self.assertFalse(output.exists())

    def test_audit_uses_no_network_or_subprocess(self):
        timing = self.write_timing(self.root / "offline.jsonl",
                                   observations=self.observations())
        raw = self.write_json(self.root / "offline-raw.json", {
            "schema_version": 2, "status": "completed",
            "runs": [self.run_record(0, timing)]
        })
        expected = self.write_json(self.root / "offline-expected.json", self.expected())
        with patch.object(subprocess, "run", side_effect=AssertionError("subprocess")), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("subprocess")), \
                patch.object(socket, "socket", side_effect=AssertionError("network")), \
                patch.object(socket, "create_connection", side_effect=AssertionError("network")):
            code, _, errors = self.invoke([
                "audit", "--raw", str(raw), "--expected", str(expected),
                "--output", str(self.root / "offline-report.json")
            ])
        self.assertEqual(code, 0, errors)


if __name__ == "__main__":
    unittest.main()
