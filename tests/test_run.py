import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

from pipeline import run


REPO = Path(__file__).resolve().parents[1]


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "result"
        self.input = self.tmp / "export.json"
        side = self.tmp / "evidence"
        side.mkdir()
        self.side = side / "audit.json"
        photo = Image.new("RGB", (64, 64), "white")
        ImageDraw.Draw(photo).ellipse((8, 10, 50, 52), fill="red")
        self.photo = side / "piece.png"
        photo.save(self.photo)
        self.url = "https://detail.1688.com/offer/123.html"
        raw = {"offerId": "123", "productName": "红色杯", "sourceUrl": self.url,
               "skuList": [{"name": "红色", "_skuId": "101", "_skuImage": "https://a.alicdn.com/red.png"}]}
        self.input.write_text(json.dumps([dict(raw, offerId="999"), raw]))
        self.side.write_text(json.dumps({
            "offer_id": "123", "sku": "101", "selection_reason": "原图红色",
            "assets": [{"id": "piece", "role": "sku", "file": "piece.png", "source_url": "https://a.alicdn.com/red.png"}],
            "observations": [
                {"id": "name", "kind": "text", "text": "杯", "ru": "Чашка", "fact_kind": "identity"},
                {"id": "cup", "kind": "text", "text": "用于喝茶", "ru": "Для чая", "fact_kind": "function"},
            ],
        }))
        self.enterContext(patch.dict(os.environ, {"REASONING_MODEL": "test-reasoning-model"}))
        self.args = ["run", "--input", str(self.input), "--sku", "101", "--url", self.url,
                     "--evidence", str(self.side), "--out", str(self.out), "--analysis", "evidence",
                     "--renderer", "local"]

    def cli(self, *extra):
        return subprocess.run([sys.executable, "-m", "pipeline", *self.args, *extra], cwd=REPO,
                              env={**os.environ, "PYTHON_DOTENV_DISABLED": "1"},
                              text=True, capture_output=True)

    def data(self, name):
        return json.loads((self.out / name).read_text())

    def test_real_cli_builds_checked_set_for_exact_offer_and_evidence_directory(self):
        result = self.cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("hero", result.stdout)
        self.assertIn("function", result.stdout)
        for path in ("collector.json", "evidence.json", "product.json", "facts.json", "plan.json", "copy.json", "qa.json", "manifest.json"):
            self.assertTrue((self.out / path).is_file(), path)
        self.assertEqual((self.out / "collector.json").read_bytes(), self.input.read_bytes())
        self.assertEqual((self.out / "evidence.json").read_bytes(), self.side.read_bytes())
        self.assertTrue(self.data("qa.json")["passed"])
        manifest = self.data("manifest.json")
        self.assertEqual(manifest["status"], "complete")
        self.assertEqual(manifest["visual_review_status"], "pending")
        for item in manifest["rendered"]:
            self.assertTrue((self.out / item["original"]).is_file())
            with Image.open(self.out / item["path"]) as im:
                self.assertEqual(im.size, (900, 1200))

    def test_cli_local_timing_is_independent_of_langfuse_and_tracks_cache_hits(self):
        metadata = self.tmp / "timing-metadata.json"
        metadata.write_text(json.dumps({"sample_id": "cli-local", "cache_state": "cold", "private": "drop"}))
        first = self.tmp / "timings" / "first.jsonl"
        result = self.cli("--no-trace", "--timing", str(first), "--timing-metadata", str(metadata))
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in first.read_text().splitlines()]
        root = next(row for row in rows if row["name"] == "ozon.run")
        load = next(row for row in rows if row["name"] == "load_product")
        originals = [row for row in rows if row["name"] == "render_card"]
        self.assertEqual(root["metadata"]["sample_id"], "cli-local")
        self.assertNotIn("private", root["metadata"])
        self.assertEqual(load["attributes"]["cache_status"], "miss")
        self.assertTrue(originals)
        self.assertEqual({row["attributes"]["cache_status"] for row in originals},
                         {"not_applicable"})
        second = self.tmp / "timings" / "second.jsonl"
        result = self.cli("--no-trace", "--timing", str(second))
        self.assertEqual(result.returncode, 0, result.stderr)
        second_rows = [json.loads(line) for line in second.read_text().splitlines()]
        second_load = next(row for row in second_rows if row["name"] == "load_product")
        second_plan = next(row for row in second_rows if row["name"] == "plan_cards")
        second_originals = [row for row in second_rows if row["name"] == "render_card"]
        self.assertEqual(second_load["attributes"]["cache_status"], "hit")
        self.assertEqual(second_plan["attributes"]["cache_status"], "hit")
        self.assertEqual({row["attributes"]["cache_status"] for row in second_originals},
                         {"not_applicable"})
        self.assertNotEqual(root["run_id"], next(row["run_id"] for row in second_rows))

    def replace_cached_model(self, name):
        plan = self.data("plan.json")
        if name is None:
            plan.pop("reasoning_model", None)
        else:
            plan["reasoning_model"] = name
        file = self.out / "plan.json"
        file.write_text(json.dumps(plan))
        cache = self.data(".state/cache.json")
        cache["plan"] = hashlib.sha256(file.read_bytes()).hexdigest()
        (self.out / ".state/cache.json").write_text(json.dumps(cache))

    def test_model_plan_provenance_replans_legacy_then_reuses_astra(self):
        args = run.parser().parse_args(self.args)
        args.analysis = "model"
        with patch("pipeline.planning._model_json", return_value={"facts":[], "cards":[]}) as extractor:
            run.execute(args)
            for previous in (None, "k3"):
                self.replace_cached_model(previous)
                with self.subTest(previous=previous):
                    extractor.reset_mock()
                    manifest = run.execute(args)
                    run.execute(args)
                    extractor.assert_called_once()
                    self.assertEqual(manifest.get("reasoning_model"), "test-reasoning-model")
                    for file in ("plan.json", "effective-plan.json"):
                        self.assertEqual(self.data(file)["reasoning_model"], "test-reasoning-model")

    def test_missing_hidden_plan_record_still_protects_a_paid_model_archive(self):
        args = run.parser().parse_args(self.args)
        args.analysis = "model"
        with patch("pipeline.planning._model_json", return_value={"facts":[], "cards":[]}):
            run.execute(args)
        self.replace_cached_model(None)
        (self.out / ".state/cache.json").unlink()
        operation = self.out / ".state/operations/hero/state.json"
        operation.parent.mkdir(parents=True)
        operation.write_text('{"operation":"unresolved"}')
        before = (self.out / "manifest.json").read_bytes()
        with patch("pipeline.run.make_plan", side_effect=AssertionError("replanned protected archive")):
            with self.assertRaisesRegex(ValueError, "new output directory"):
                run.execute(args)
        self.assertEqual(before, (self.out / "manifest.json").read_bytes())

    def test_model_mismatch_protects_historical_paid_run_and_archived_review(self):
        args = run.parser().parse_args(self.args)
        args.analysis = "model"
        with patch("pipeline.planning._model_json", return_value={"facts":[], "cards":[]}):
            run.execute(args)
        self.replace_cached_model("old-model")
        manifest = self.data("manifest.json")
        manifest.pop("reasoning_model", None)
        (self.out / "manifest.json").write_text(json.dumps(manifest))
        operation = self.out / ".state/operations/hero/state.json"
        operation.parent.mkdir(parents=True)
        operation.write_text('{"operation":"existing"}')
        saved = {p:p.read_bytes() for p in self.out.rglob("*") if p.is_file()}
        with patch("pipeline.run.make_plan", side_effect=AssertionError("replanned paid archive")):
            with self.assertRaisesRegex(ValueError, "new output directory"):
                run.execute(args)
            for path, data in saved.items():
                self.assertEqual(path.read_bytes(), data, str(path))
            with patch("pipeline.run.review_images", return_value={"status":"review"}):
                reviewed = run.review_archive(self.out)
            self.assertEqual(reviewed["status"], "complete")
            self.assertNotIn("reasoning_model", reviewed)

    def test_changed_sidecar_image_protects_completed_run(self):
        self.assertEqual(self.cli().returncode, 0)
        before = (self.out / "manifest.json").read_bytes()
        Image.new("RGB", (64, 64), "green").save(self.photo)
        self.assertNotEqual(self.cli().returncode, 0)
        self.assertEqual((self.out / "manifest.json").read_bytes(), before)

    def test_wrong_source_link_and_unowned_output_are_rejected(self):
        self.args[self.args.index("--url") + 1] = self.url.replace("detail.1688.com", "example.org")
        self.assertNotEqual(self.cli().returncode, 0)
        self.args[self.args.index("--url") + 1] = self.url
        self.out.mkdir(exist_ok=True)
        (self.out / "private.txt").write_text("keep")
        self.assertNotEqual(self.cli().returncode, 0)
        self.assertEqual((self.out / "private.txt").read_text(), "keep")

    def test_unrelated_sku_cloud_prompt_does_not_introduce_poker_brand(self):
        prompts = []
        def cloud(prompt, reference, target, state):
            prompts.append(prompt)
            with Image.open(reference) as image:
                image.save(target)
            return {"status":"delivered","model":"test-model"}
        self.args[-1] = "nervgate"
        with patch("pipeline.run.generate_image", cloud):
            run.execute(run.parser().parse_args(self.args))
        self.assertTrue(prompts)
        self.assertFalse(any("WPT" in p for p in prompts))

    def test_cloud_delivery_before_typeset_failure_is_checkpointed_without_resubmission(self):
        self.args[-1] = "nervgate"
        calls = []
        def cloud(prompt, reference, target, state):
            calls.append(target.stem)
            with Image.open(reference) as image:
                image.save(target)
            state.mkdir(parents=True, exist_ok=True)
            (state / "state.json").write_text(json.dumps({"operation": f"op-{target.stem}"}))
            return {"status": "delivered", "model": "test-model"}
        original = run.render_card
        def interrupt(card, *args, **kwargs):
            if card["kind"] == "function":
                raise RuntimeError("typeset interrupted")
            return original(card, *args, **kwargs)
        with patch("pipeline.run.generate_image", side_effect=cloud), \
                patch("pipeline.run.render_card", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "typeset interrupted"):
                run.execute(run.parser().parse_args(self.args))
        self.assertEqual(calls, ["hero", "function"])
        failed = self.data("manifest.json")
        self.assertEqual(failed["status"], "failed")
        self.assertEqual([item["kind"] for item in failed["rendered"]], ["hero"])
        cache = self.data(".state/cache.json")
        self.assertEqual(set(cache["cloud_originals"]), {"hero", "function"})
        self.assertTrue((self.out / ".state/operations/function/state.json").is_file())
        with patch("pipeline.run.generate_image", side_effect=AssertionError("duplicate paid submission")):
            completed = run.execute(run.parser().parse_args(self.args))
        self.assertEqual(completed["status"], "complete")
        self.assertEqual([item["kind"] for item in completed["rendered"]], ["hero", "function"])

    def test_new_plan_with_legacy_gallery_confirmation_cannot_reach_render(self):
        prepare = run.prepare_product
        plan_for = run.make_plan
        def prepare_with_gallery(*args, **kwargs):
            product = prepare(*args, **kwargs)
            product["assets"][0]["role"] = "gallery"
            return product
        def reviewed(product, root, *, mode):
            as_selected = dict(product, assets=[dict(product["assets"][0], role="sku")])
            result = plan_for(as_selected, root, mode=mode)
            result["asset_roles"] = {"piece":{"role":"product","basis":"matching red cup and printed SKU",
                                              "sku_label":"101","verified":True}}
            return result
        with patch("pipeline.run.prepare_product", prepare_with_gallery), patch("pipeline.run.make_plan", reviewed), \
                patch("pipeline.run._render", side_effect=AssertionError("unverified card reached renderer")):
            with self.assertRaisesRegex(ValueError, "Image 2.5"):
                run.execute(run.parser().parse_args(self.args))
        self.assertNotIn("plan", self.data(".state/cache.json"))

    def write_legacy_plan(self):
        plan = self.data("plan.json")
        plan["asset_roles"] = {"piece":{"role":"product","basis":"legacy Kimi comparison",
                                        "sku_label":"101","verified":True}}
        file = self.out / "plan.json"
        file.write_text(json.dumps(plan))
        cache = self.data(".state/cache.json")
        cache["plan"] = hashlib.sha256(file.read_bytes()).hexdigest()
        (self.out / ".state/cache.json").write_text(json.dumps(cache))

    def test_cached_legacy_plan_rebuilds_in_place_and_survives_interrupted_verification(self):
        from pipeline.image_review import ReviewUnavailable
        args = run.parser().parse_args(self.args)
        run.execute(args)
        self.write_legacy_plan()
        old_images = {p.name:p.read_bytes() for p in (self.out/"images").iterdir()}
        with patch("pipeline.run.make_plan", side_effect=ReviewUnavailable("retry source verification")), \
                patch("pipeline.run._render", side_effect=AssertionError("unverified card reached renderer")):
            with self.assertRaises(ReviewUnavailable):
                run.execute(args)
        with patch("pipeline.run.prepare_product", side_effect=AssertionError("redownloaded")), \
                patch("pipeline.run.make_plan", wraps=run.make_plan) as planner:
            run.execute(args)
            run.execute(args)
            planner.assert_called_once()
        self.assertEqual(old_images, {p.name:p.read_bytes() for p in (self.out/"images").iterdir()})
        self.assertTrue(self.data("qa.json")["passed"])

    def test_cached_legacy_plan_cannot_reuse_cloud_original_or_pending_operation(self):
        args = run.parser().parse_args(self.args)
        run.execute(args)
        self.write_legacy_plan()
        old_plan = (self.out/"plan.json").read_bytes()
        cache_file = self.out/".state/cache.json"
        cache = self.data(".state/cache.json")
        with patch("pipeline.run._render", side_effect=AssertionError("unverified card reached renderer")), \
                patch("pipeline.run.make_plan", side_effect=AssertionError("replanned with stale cloud state")):
            cache.setdefault("cloud_originals", {})["hero"] = {"sha256":"0"*64}
            cache_file.write_text(json.dumps(cache))
            with self.assertRaisesRegex(ValueError, "new output directory"):
                run.execute(args)
            cache["cloud_originals"].clear()
            cache_file.write_text(json.dumps(cache))
            operation = self.out/".state/operations/hero/state.json"
            operation.parent.mkdir(parents=True)
            operation.write_text('{"operation":"pending"}')
            with self.assertRaisesRegex(ValueError, "new output directory"):
                run.execute(args)
        self.assertEqual((self.out/"plan.json").read_bytes(), old_plan)

    def test_cloud_resume_reuses_prepared_product_plan_and_relayouts_without_resubmission(self):
        self.args[-1] = "nervgate"
        calls = []
        def cloud(prompt, reference, target, state):
            calls.append((target.stem, state))
            if target.stem == "function" and len(calls) == 2:
                raise RuntimeError("retry same operation")
            state.mkdir(parents=True, exist_ok=True)
            with Image.open(reference) as photo:
                photo.save(target)
            return {"operation": target.stem + "-operation", "status": "delivered"}
        with patch("pipeline.run.generate_image", cloud):
            with self.assertRaisesRegex(RuntimeError, "same operation"):
                run.execute(run.parser().parse_args(self.args))
            self.assertFalse(self.data("qa.json")["passed"])
            self.assertEqual(self.data("manifest.json")["status"], "failed")
            first_raw = (self.out / "originals/hero.png").read_bytes()
            with patch("pipeline.run.prepare_product", side_effect=AssertionError("downloaded again")), \
                 patch("pipeline.run.make_plan", side_effect=AssertionError("planned again")):
                run.execute(run.parser().parse_args([*self.args, "--photo-for", "hero"]))
        self.assertEqual([c[0] for c in calls], ["hero", "function", "function"])
        self.assertEqual(calls[1][1], calls[2][1])
        self.assertEqual((self.out / "originals/hero.png").read_bytes(), first_raw)
        hero = self.data("manifest.json")["rendered"][0]
        self.assertEqual(hero["method"], "source_photo")
        self.assertEqual(hero["original"], "originals/hero.png")
        self.assertTrue(self.data("qa.json")["passed"])

    def test_corrupted_cached_raw_can_only_recover_with_its_saved_operation(self):
        self.args[-1] = "nervgate"
        calls = []
        def cloud(prompt, reference, target, state):
            state.mkdir(parents=True, exist_ok=True)
            (state / "state.json").write_text('{"operation": "previous"}')
            with Image.open(reference) as im:
                im.save(target)
            calls.append(target.stem)
            return {"status": "delivered"}
        args = run.parser().parse_args(self.args)
        with patch("pipeline.run.generate_image", cloud):
            run.execute(args)
            (self.out / "originals/hero.png").write_bytes(b"broken")
            run.execute(args)
            self.assertEqual(calls, ["hero", "function", "hero"])
            (self.out / "originals/hero.png").unlink()
            (self.out / ".state/operations/hero/state.json").unlink()
            with self.assertRaises(ValueError):
                run.execute(args)
            self.assertEqual(calls, ["hero", "function", "hero"])

    def test_invalid_photo_override_clears_previous_qa_on_a_matching_rerun(self):
        self.assertEqual(self.cli().returncode, 0)
        result = self.cli("--photo-for", "scene")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.data("qa.json")["passed"])
        self.assertEqual(self.data("manifest.json")["status"], "failed")
