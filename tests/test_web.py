import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from pipeline import run, web


COLLECTOR = {
    "offerId": 739997259706,
    "sourceUrl": "https://detail.1688.com/offer/739997259706.html",
    "productName": "WPT red test deck",
    "skuList": [{"_skuId": "5101809700294", "name": "red"}],
    "images": ["https://cbu01.alicdn.com/a.jpg"],
    "detailImages": [],
}


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _event(root, start, name, duration_ms, *, span_id, parent=None, attrs=None, status="ok"):
    started = start.isoformat().replace("+00:00", "Z")
    ended = (start + timedelta(milliseconds=duration_ms)).isoformat().replace("+00:00", "Z")
    rows = [
        {"event": "span.start", "span_id": span_id, "parent_span_id": parent,
         "name": name, "start_utc": started, "attributes": attrs or {}},
        {"event": "span.end", "span_id": span_id, "parent_span_id": parent,
         "name": name, "start_utc": started,
         "duration_ms": duration_ms, "status": status, "attributes": attrs or {}},
    ]
    path = root / ".state" / "events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


class WebViewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name) / "run"
        self.root.mkdir()
        self.base = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        # Minimal archive: the viewer must work from files even when the event
        # stream is absent or partial.
        _write_json(self.root / "manifest.json", {
            "status": "complete", "analysis": "evidence", "renderer": "local",
            "photo_for": [], "visual_review": False, "review_retries": 0,
            "started_at": "2026-01-01T12:00:00Z", "finished_at": "2026-01-01T12:00:02Z",
            "rendered": [
                {"kind": "hero", "path": "images/hero.png", "reference": "materials/hero.jpg",
                 "original": "originals/hero-source.jpg"},
                {"kind": "detail", "path": "images/detail.png", "reference": "materials/detail.jpg",
                 "original": "originals/detail-source.jpg"},
            ],
        })
        _write_json(self.root / "effective-plan.json", {
            "facts": [{"id": "f1", "kind": "copy", "ru": "x"}],
            "cards": [
                {"kind": "hero", "title": "Hero", "lines": ["l1"], "fact_ids": ["f1"], "asset_id": "a"},
                {"kind": "detail", "title": "Detail", "lines": ["l2"], "fact_ids": ["f1"], "asset_id": "a"},
            ],
        })
        _write_json(self.root / "product.json", {
            "title": "WPT red test deck", "offer_id": "739997259706", "sku": {"id": "5101809700294"},
            "assets": [],
        })
        _write_json(self.root / "qa.json", {"passed": True, "issues": []})
        (self.root / "collector.json").write_text(json.dumps(COLLECTOR), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_view_exposes_cards_lanes_artifacts_and_timings(self):
        _event(self.root, self.base, "ozon.run", 2000, span_id="run")
        _event(self.root, self.base + timedelta(milliseconds=50), "load_product", 100,
               span_id="load", parent="run", attrs={"cache_status": "miss"})
        _event(self.root, self.base + timedelta(milliseconds=150), "card.total", 300,
               span_id="total-hero", parent="run", attrs={"card_kind": "hero"})
        _event(self.root, self.base + timedelta(milliseconds=160), "card.typeset", 200,
               span_id="typeset-hero", parent="total-hero", attrs={"card_kind": "hero"})
        # The second card starts before the first ends: the API must carry both
        # offsets so the UI can draw overlapping parallel lanes.
        _event(self.root, self.base + timedelta(milliseconds=250), "card.total", 300,
               span_id="total-detail", parent="run", attrs={"card_kind": "detail"})
        _event(self.root, self.base + timedelta(milliseconds=260), "card.typeset", 200,
               span_id="typeset-detail", parent="total-detail", attrs={"card_kind": "detail"})
        (self.root / "images").mkdir()
        (self.root / "images" / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        view = web.build_view(self.root, "demo", read_only=True)

        self.assertEqual(view["status"], "complete")
        self.assertEqual(len(view["cards"]), 2)
        self.assertEqual([card["duration_ms"] for card in view["cards"]], [300.0, 300.0])
        self.assertEqual([card["phases"][0]["offset_ms"] for card in view["cards"]], [160.0, 260.0])
        self.assertEqual(view["steps"][3]["duration_ms"], 600.0)
        self.assertEqual(view["steps"][0]["duration_ms"], 100.0)
        self.assertIn("/api/runs/demo/file?path=images%2Fhero.png", view["cards"][0]["image_url"])
        self.assertEqual(view["events_source"], "events.jsonl")
        self.assertTrue(any("只读快照" in item for item in view["warnings"]))
        self.assertEqual(view["files"][0]["url"].split("?")[0], "/api/runs/demo/file")

    def test_file_path_rejects_traversal_and_symlinks(self):
        store = web.RunStore(Path(self.tmp.name) / "runs")
        run = Path(self.tmp.name) / "runs" / "abc"
        run.mkdir(parents=True)
        (run / "manifest.json").write_text("{}", encoding="utf-8")
        (run / "safe.txt").write_text("ok", encoding="utf-8")
        self.assertEqual(store.file_path("abc", "safe.txt"), (run / "safe.txt").resolve())
        for rel in ("../secret", "/etc/passwd", "safe/../../etc/passwd"):
            with self.assertRaises(ValueError):
                store.file_path("abc", rel)
        outside = Path(self.tmp.name) / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        (run / "link").symlink_to(outside)
        with self.assertRaises((ValueError, FileNotFoundError)):
            store.file_path("abc", "link")


class RunStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.runs = Path(self.tmp.name) / "runs"

    def tearDown(self):
        self.tmp.cleanup()

    def _executor(self):
        def execute(args, root):
            _write_json(root / "manifest.json", {
                "status": "complete", "analysis": args.analysis, "renderer": args.renderer,
                "rendered": [{"kind": "hero", "path": "images/hero.png"}], "photo_for": [],
                "visual_review": False, "review_retries": 0,
            })
            (root / "images").mkdir(exist_ok=True)
            (root / "images" / "hero.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            _write_json(root / "effective-plan.json", {"cards": [{"kind": "hero", "title": "Hero"}]})
            return {"status": "complete"}
        return execute

    def test_create_copies_inputs_and_executes_in_background(self):
        store = web.RunStore(self.runs, executor=self._executor())
        view = store.create({"collector": COLLECTOR, "analysis": "evidence", "renderer": "local",
                             "review_retries": 0})
        run_id = view["run_id"]
        deadline = time.time() + 3
        current = view
        while time.time() < deadline:
            current, root, _ = store.view(run_id)
            if current["status"] != "running":
                break
            time.sleep(0.02)
        self.assertEqual(current["status"], "complete")
        self.assertTrue((root / "input" / "collector.json").is_file())
        self.assertEqual(current["config"]["analysis"], "evidence")
        self.assertEqual(current["config"]["renderer"], "local")
        self.assertEqual(len(current["cards"]), 1)
        self.assertFalse((root / "input" / "evidence.json").exists())

    def test_run_thread_applies_model_overrides_without_mutating_environment(self):
        from pipeline import imagegen, llm
        seen = {}

        def fake_execute(args):
            seen["llm"] = llm.model_name()
            seen["image"] = imagegen.model_name()
            seen["env"] = os.environ.get("REASONING_MODEL")
            return {"status": "complete"}

        with patch.dict(os.environ, {"REASONING_MODEL": "env-model"}, clear=False), \
                patch.object(web.run, "execute", side_effect=fake_execute):
            store = web.RunStore(self.runs)
            view = store.create({"collector": COLLECTOR, "analysis": "model", "renderer": "local",
                                 "model": "chosen-model", "image_model": "chosen-image"})
            deadline = time.time() + 3
            while time.time() < deadline:
                current, _, _ = store.view(view["run_id"])
                if current["status"] != "running":
                    break
                time.sleep(0.02)
        self.assertEqual(seen, {"llm": "chosen-model", "image": "chosen-image", "env": "env-model"})

    def test_missing_uploaded_evidence_media_says_what_to_do(self):
        store = web.RunStore(self.runs, executor=self._executor())
        evidence = {"offer_id": "739997259706", "sku": "5101809700294",
                    "assets": [{"id": "a", "role": "sku", "file": "media/a.jpg"}]}
        with self.assertRaises(ValueError) as caught:
            store.create({"collector": COLLECTOR, "evidence": evidence,
                          "analysis": "evidence", "renderer": "local"})
        self.assertIn("本地素材缺失", str(caught.exception))
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_model_analysis_requires_a_model_or_environment(self):
        store = web.RunStore(self.runs, executor=self._executor())
        with patch.dict(os.environ, {"REASONING_MODEL": ""}, clear=False):
            os.environ.pop("REASONING_MODEL", None)
            with self.assertRaises(ValueError) as caught:
                store.create({"collector": COLLECTOR, "analysis": "model", "renderer": "local"})
        self.assertIn("model", str(caught.exception))

    def test_web_output_guard_allows_the_copied_input_directory(self):
        store = web.RunStore(self.runs)
        root = self.runs / "guarded"
        (root / "input").mkdir(parents=True)
        collector = web.ROOT / "samples" / "wpt-red" / "input" / "collector.json"
        copied = root / "input" / "collector.json"
        copied.write_bytes(collector.read_bytes())
        args = store._args(root, copied, None, "739997259706", "5101809700294",
                           "evidence", "local", [], False, 0)
        self.assertTrue(args.allow_input)
        with patch.object(run, "_invoke", return_value={"manifest": {"status": "complete"}}):
            manifest = run._execute(args, root)
        self.assertEqual(manifest["status"], "complete")
        self.assertTrue((root / "collector.json").is_file())

    def test_create_rejects_unknown_offer_without_leaving_a_run_directory(self):
        store = web.RunStore(self.runs, executor=self._executor())
        with self.assertRaises(ValueError):
            store.create({"collector": COLLECTOR, "offer": "1", "analysis": "evidence", "renderer": "local"})
        self.assertEqual(list(self.runs.iterdir()), [])


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.store = web.RunStore(Path(self.tmp.name) / "runs", executor=lambda args, root: {"status": "complete"})
        self.server = web.Server(("127.0.0.1", 0), self.store)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.tmp.cleanup()

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=3) as response:
            return response.status, response.read()

    def test_get_config_and_static_shell(self):
        status, body = self._get("/api/config")
        self.assertEqual(status, 200)
        self.assertIn("models", json.loads(body))
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn(b"Pipeline Studio", body)

    def test_post_inspect_and_run_consumes_body(self):
        request = urllib.request.Request(
            self.base + "/api/inspect", data=json.dumps({"collector": COLLECTOR}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=3) as response:
            payload = json.loads(response.read())
        self.assertEqual(payload["offers"][0]["offer_id"], "739997259706")

        request = urllib.request.Request(
            self.base + "/api/runs", data=json.dumps({
                "collector": COLLECTOR, "analysis": "evidence", "renderer": "local", "review_retries": 0,
            }).encode(), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=3) as response:
            self.assertEqual(response.status, 201)
            payload = json.loads(response.read())
        self.assertTrue(payload["run_id"])
        status, _ = self._get("/api/runs/" + payload["run_id"])
        self.assertEqual(status, 200)

    def test_bad_json_returns_400_and_keeps_connection_usable(self):
        request = urllib.request.Request(
            self.base + "/api/inspect", data=b"{", headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=3)
        self.assertEqual(caught.exception.code, 400)
        status, _ = self._get("/api/config")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
