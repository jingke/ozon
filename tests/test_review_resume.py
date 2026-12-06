import base64
import contextlib
import hashlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from pipeline import quality, run, tracing
from pipeline.image_review import MODEL, pair_codes, review_endpoint


class ReviewResumeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "output"
        self.enterContext(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}))
        offer = "https://detail.1688.com/offer/123.html"
        raw = {"offerId":"123","sourceUrl":offer,"productName":"红色桌","skuList":[{"name":"红色","_skuId":"1"}]}
        asset_ids = ["base","alt","corner","other-corner"]
        assets = []
        for i, (name, role) in enumerate(zip(asset_ids, ["sku","product","detail","detail"])):
            photo = Image.new("RGB", (100, 120), "white")
            ImageDraw.Draw(photo).rectangle((i*4,15,60,55), fill="red")
            photo.save(self.root / (name + ".png"))
            assets.append({"id":name,"role":role,"file":name+".png","source_url":"https://a.alicdn.com/"+name+".png"})
        raw["images"] = [a["source_url"] for a in assets]
        raw["skuList"][0]["_skuImage"] = assets[0]["source_url"]
        evidence = {"offer_id":"123","sku":"1","assets":assets,"observations":[
            {"id":"name","kind":"text","fact_kind":"identity","text":"桌","ru":"Стол"},
            {"id":"detail","kind":"image","fact_kind":"detail","asset_id":"corner","text":"圆角","ru":"Скруглённые углы"},
            {"id":"fold","kind":"text","fact_kind":"function","text":"桌腿可折叠","ru":"Ножки складываются"}]}
        for name, contents in [("collector",raw),("evidence",evidence)]:
            (self.root / (name + ".json")).write_text(json.dumps(contents))
        self.args = ["run","--input",str(self.root/"collector.json"),"--sku","1","--evidence",str(self.root/"evidence.json"),
                     "--out",str(self.out),"--analysis","evidence","--renderer","nervgate"]
        def cloud(prompt, reference, target, state):
            with Image.open(reference) as im:
                im.save(target)
            return {"status":"delivered"}
        self.enterContext(patch("pipeline.run.generate_image", cloud))

    def execute(self, *extra):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            manifest = run.execute(run.parser().parse_args(self.args + list(extra)))
        return manifest, stdout.getvalue()

    def data(self, name):
        return json.loads((self.out / name).read_text())

    def compare(self, kind, payload, reference, final, *, root, fingerprint):
        report = root / "visual-evidence" / f"{kind}-{fingerprint}.png"
        report.parent.mkdir(exist_ok=True)
        slip = Image.new("RGB", (510, 380), "white")
        lines = self.slip_lines(fingerprint)
        ImageDraw.Draw(slip).multiline_text((22, 20), "\n".join(lines), fill="black", font_size=24, spacing=12)
        slip.save(report)
        return dict(kind=kind, decision="pass", reasons=["主体相符"], model=MODEL,
                    checks={"product": "pass", "copy": "pass", "layout": "pass"}, readable=True,
                    reader="tesseract", report_file=report.relative_to(root).as_posix(),
                    report_sha256=hashlib.sha256(report.read_bytes()).hexdigest())

    def slip_lines(self, key, layout="PASS"):
        left, right = pair_codes(key)
        return [f"REF {left}", f"FINAL {right}", "PRODUCT PASS", "COPY PASS", f"LAYOUT {layout}",
                "LEFT Red table", "RIGHT Red table"]

    def local_ocr(self, path):
        kind, key = path.stem.split("-", 1)
        return "tesseract", self.slip_lines(key, layout="FLAG" if kind == "detail" else "PASS")

    def test_review_cache_timing_distinguishes_direct_hits_from_archive_rereads(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            manifest, _ = self.execute("--visual-review")
        args = (self.data("product.json"), self.data("effective-plan.json"), self.out, manifest["rendered"])
        cache = self.out / ".state/visual-reviews.json"

        def statuses(path):
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            reviews = [row for row in rows if row["name"] == "review.cache"]
            self.assertEqual(len(reviews), 3)
            return {row["attributes"]["card_kind"]: row["attributes"]["cache_status"]
                    for row in reviews}

        first = self.root / "review-hit.jsonl"
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"}), \
                tracing.trace_run("review", self.out, timing_path=first):
            quality.review_images(*args, cache_path=cache)
        self.assertEqual(statuses(first), {"hero": "hit", "detail": "hit", "function": "hit"})

        cache.unlink()
        second = self.root / "review-reread.jsonl"
        with patch.dict(os.environ, {"LANGFUSE_TRACING_ENABLED": "false"}), \
                patch("pipeline.quality.review_card", side_effect=AssertionError("paid twice")), \
                patch("pipeline.image_review.read_report", side_effect=self.local_ocr), \
                tracing.trace_run("review", self.out, timing_path=second):
            quality.review_images(*args, cache_path=cache)
        self.assertEqual(statuses(second), {"hero": "miss", "detail": "miss", "function": "miss"})

    def test_receipt_attempt_resumes_the_original_operation_and_leaves_peer_receipts_intact(self):
        manifest, _ = self.execute()
        args = (self.data("product.json"), self.data("effective-plan.json"), self.out, manifest["rendered"])
        cache = self.out / ".state/visual-reviews.json"
        encoded = base64.b64encode((self.root / "base.png").read_bytes()).decode()
        delivered = (200, {}, json.dumps({"data": [{"b64_json": encoded}]}).encode())
        def read(path):
            key = path.stem.split("-", 1)[1]
            return "tesseract", self.slip_lines(key)

        with patch.dict(os.environ, {"IMAGE_API_KEY": "test", "IMAGE_BASE_URL": "https://test.example/v1"}), \
                patch("pipeline.image_review.read_report", side_effect=read), \
                patch("pipeline.nervgate._request", return_value=delivered) as http:
            original = quality.review_images(*args, cache_path=cache)
            self.assertEqual(http.call_count, 3)
            first = original["cards"][0]
            first_upload = http.call_args_list[0].kwargs["json"]["image"]
            replay = quality.review_images(*args, cache_path=cache, receipt_attempts={"hero": 0})
            self.assertEqual(replay, original)
            self.assertEqual(http.call_count, 3)

            http.side_effect = [(202, {"Retry-After": "90"}, b'{"status":"processing"}'), delivered]
            opts = {"receipt_attempts": {"hero": 1}, "cache_path": cache}
            waiting = quality.review_images(*args, **opts)
            self.assertEqual((waiting["status"], waiting["pending"]), ("unavailable", ["hero"]))
            retry = http.call_args
            self.assertEqual(retry.args[1], "POST")
            self.assertTrue(all(a != b for a, b in zip(first_upload, retry.kwargs["json"]["image"], strict=True)))
            finished = quality.review_images(*args, **opts)
            self.assertEqual(finished["status"], "pass")
            new = finished["cards"][0]
            self.assertEqual(new["receipt_attempt"], 1)
            self.assertNotEqual(new["fingerprint"], first["fingerprint"])
            self.assertNotEqual(pair_codes(new["fingerprint"]), pair_codes(first["fingerprint"]))
            for card in (first, new):
                self.assertTrue((self.out / card["report_file"]).is_file())
                state = self.data(f".state/review-operations/{card['fingerprint']}/state.json")
                self.assertEqual(state["status"], "delivered")
            self.assertEqual(state["operation"], retry.kwargs["headers"]["Idempotency-Key"])
            self.assertEqual(http.call_args.args[1:3], ("GET", state["poll_url"]))
            self.assertEqual(finished["cards"][1:], original["cards"][1:])
            self.assertEqual(quality.review_images(*args, **opts, request=False), finished)
            self.assertEqual(http.call_count, 5)

    def test_published_verdict_is_read_from_its_slip_before_local_caching(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            self.execute("--visual-review")
        shutil.rmtree(self.out / ".state")
        with patch("pipeline.quality.review_card", side_effect=AssertionError("paid twice")), \
                patch("pipeline.image_review.read_report", side_effect=self.local_ocr) as ocr:
            manifest = run.review_archive(self.out, review_retries=0)
            self.assertEqual(manifest["visual_review_status"], "review")
            self.assertEqual(ocr.call_count, 3)
            detail = next(r for r in self.data("visual-review.json")["cards"] if r["kind"] == "detail")
            self.assertEqual(detail["checks"]["layout"], "flag")
            run.review_archive(self.out, review_retries=0)
            self.assertEqual(ocr.call_count, 3)

    def test_delivered_slips_without_review_json_are_recovered_or_held_locally(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            self.execute("--visual-review")
        records = self.data("visual-review.json")["cards"]
        (self.out / "visual-review.json").unlink()
        (self.out / ".state/visual-reviews.json").unlink()
        for record in records:
            if record["kind"] == "function":
                continue  # no original operation or published hash to authenticate these pixels
            operation = self.out / ".state/review-operations" / record["fingerprint"]
            operation.mkdir(parents=True)
            operation.joinpath("state.json").write_text(json.dumps(dict(
                status="delivered", model=MODEL, base=review_endpoint(), output_sha256=record["report_sha256"])))
        with patch("pipeline.quality.review_card", side_effect=AssertionError("paid twice")), \
                patch("pipeline.image_review.read_report", side_effect=self.local_ocr):
            result = run.review_archive(self.out)
        self.assertEqual(result["visual_review_status"], "unavailable")
        summary = self.data("visual-review.json")
        self.assertEqual(summary["pending"], ["function"])
        self.assertEqual([r["decision"] for r in summary["cards"]], ["pass", "review"])

    def test_missing_archived_slip_stays_pending_across_retries_and_recovers_when_restored(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            self.execute("--visual-review")
        shutil.rmtree(self.out / ".state")
        hero = self.data("visual-review.json")["cards"][0]
        path = self.out / hero["report_file"]
        pixels = path.read_bytes()
        path.unlink()
        with patch("pipeline.quality.review_card", side_effect=AssertionError("original operation lost")), \
                patch("pipeline.image_review.read_report", side_effect=self.local_ocr):
            for _ in range(2):
                run.review_archive(self.out, review_retries=0)
                self.assertEqual(self.data("visual-review.json")["pending"], ["hero"])
            path.write_bytes(pixels)
            run.review_archive(self.out, review_retries=0)
        self.assertEqual(self.data("visual-review.json")["pending"], [])

    def test_quota_preserves_qa_and_checkpoints_completed_reviews_then_resumes(self):
        self.execute()
        originals = {p.name:p.read_bytes() for p in (self.out/"originals").iterdir()}
        def quota(kind, *args, **kwargs):
            from pipeline.image_review import ReviewUnavailable
            if kind == "detail":
                raise ReviewUnavailable("provider HTTP 429")
            return self.compare(kind, *args, **kwargs)

        with patch("pipeline.quality.review_card", side_effect=quota):
            manifest, log = self.execute("--visual-review")
        self.assertEqual(manifest["status"],"complete")
        self.assertEqual(manifest["visual_review_status"],"unavailable")
        self.assertTrue(self.data("qa.json")["passed"])
        self.assertIn("429", log)
        self.assertNotIn("secret-token",log + (self.out/"visual-review.json").read_text())
        partial = self.data("visual-review.json")
        self.assertEqual([r["kind"] for r in partial["cards"]],["hero"])
        self.assertEqual(partial["pending"],["detail","function"])
        with patch("pipeline.quality.review_card", side_effect=self.compare) as service:
            done, _ = self.execute("--visual-review")
            self.assertEqual(service.call_count, 2)
            preserved, _ = self.execute()
            self.assertEqual(service.call_count, 2)
        self.assertEqual((done["visual_review_status"],preserved["visual_review_status"]),("pass","pass"))
        self.assertEqual(originals,{p.name:p.read_bytes() for p in (self.out/"originals").iterdir()})

    def test_photo_override_keeps_original_plan_raw_and_valid_peer_reviews(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            first, _ = self.execute("--visual-review")
        function = next(c for c in self.data("effective-plan.json")["cards"] if c["kind"]=="function")
        self.assertEqual(function["title"],"Как это работает")
        original_raw = (self.out/"originals/function.png").read_bytes()
        initial = (self.out/"plan.json").read_bytes()
        base_id = next(r["asset_id"] for r in first["rendered"] if r["kind"]=="function")
        new_id = "base" if base_id=="alt" else "alt"
        corrected, _ = self.execute("--photo-for","function="+new_id)
        self.assertEqual(corrected["visual_review_status"],"pending")
        self.assertEqual(self.data("visual-review.json")["pending"],["function"])
        fn = next(r for r in corrected["rendered"] if r["kind"]=="function")
        self.assertEqual((fn["planned_asset_id"],fn["asset_id"],fn["method"]), (base_id,new_id,"source_photo"))
        self.assertEqual(next(c["asset_id"] for c in self.data("effective-plan.json")["cards"] if c["kind"]=="function"),new_id)
        self.assertEqual((self.out/"plan.json").read_bytes(),initial)
        self.assertEqual((self.out/"originals/function.png").read_bytes(),original_raw)
        with patch("pipeline.quality.review_card", side_effect=self.compare) as service:
            self.execute("--photo-for","function="+new_id,"--visual-review")
            self.assertEqual(service.call_count,1)
        self.assertTrue(self.data("qa.json")["passed"])

    def test_purpose_heading_matches_rendered_copy_on_cached_plan(self):
        path = self.root/"evidence.json"
        evidence = json.loads(path.read_text())
        evidence["observations"][2].update(ru="Для пикника",text="用于野餐")
        path.write_text(json.dumps(evidence))
        self.execute()
        immutable = (self.out/"plan.json").read_bytes()
        with patch("pipeline.run.make_plan",side_effect=AssertionError("unnecessary replan")):
            self.execute("--photo-for","function=base")
        effective = next(c for c in self.data("effective-plan.json")["cards"] if c["kind"] == "function")
        self.assertEqual(effective["title"],"Назначение")
        self.assertEqual(next(c["title"] for c in self.data("copy.json") if c["kind"] == "function"),"Назначение")
        self.assertEqual((self.out/"plan.json").read_bytes(),immutable)
        self.assertTrue(self.data("qa.json")["passed"])

    def test_reference_corrections_reject_unsupported_role_and_image_specific_fact(self):
        self.execute()
        for spec in ("hero=corner","detail=other-corner","function=missing"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.execute("--photo-for",spec)

    def test_review_command_needs_only_published_cards_and_does_not_regenerate(self):
        self.execute("--photo-for", "function=base")
        (self.out / "plan.json").unlink()  # Published effective plan contains the actual final copy and references.
        shutil.rmtree(self.out / ".state")
        snapshot = {p: p.read_bytes() for p in self.out.rglob("*") if p.is_file() and p.name != "manifest.json"}
        with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}, clear=True), \
                patch("pipeline.run.render_card", side_effect=AssertionError("regenerated final")), \
                patch("pipeline.run.make_plan", side_effect=AssertionError("reran analysis")), \
                patch("pipeline.llm.chat", side_effect=AssertionError("called the reasoning model")), \
                patch("pipeline.quality.review_card", side_effect=self.compare) as service:
            self.assertEqual(run.main(["review", "--out", str(self.out)]), 0)
            self.assertEqual(service.call_count, 3)
            self.assertEqual(run.main(["review", "--out", str(self.out)]), 0)
            self.assertEqual(service.call_count, 3)
        self.assertEqual(self.data("manifest.json")["visual_review_status"], "pass")
        self.assertTrue(all(path.read_bytes() == saved for path, saved in snapshot.items()))

    def test_review_legacy_plan_without_hidden_state_rejects_altered_final(self):
        self.execute()
        (self.out / "effective-plan.json").unlink()
        manifest = self.data("manifest.json")
        manifest.pop("effective_plan")
        (self.out / "manifest.json").write_text(json.dumps(manifest))
        shutil.rmtree(self.out / ".state")
        with patch("pipeline.quality.review_card", side_effect=self.compare) as service:
            self.assertEqual(run.main(["review", "--out", str(self.out)]), 0)
            self.assertEqual(service.call_count, 3)
            (self.out / "images/hero.png").write_bytes((self.out / "images/detail.png").read_bytes())
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(run.main(["review", "--out", str(self.out)]), 1)
            self.assertEqual(service.call_count, 3)

    def test_missing_tampered_or_redirected_report_cannot_reuse_a_pass(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            self.execute("--visual-review")
        cache_file = self.out / ".state/visual-reviews.json"
        cache = self.data(".state/visual-reviews.json")
        records = {r["kind"]: r for r in cache.values()}
        (self.out / records["hero"]["report_file"]).unlink()
        (self.out / records["detail"]["report_file"]).write_bytes(b"changed")
        records["function"]["report_file"] = str(self.root / "base.png")
        cache_file.write_text(json.dumps(cache))
        self.execute()
        self.assertEqual(self.data("visual-review.json")["pending"], ["hero", "detail", "function"])
        with patch("pipeline.quality.review_card", side_effect=AssertionError("unknown operation resubmitted")):
            self.execute("--visual-review")
            self.assertEqual(self.data("visual-review.json")["status"], "unavailable")

    def test_cache_namespace_changes_with_endpoint(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare) as service:
            self.execute("--visual-review")
            with patch.dict(os.environ, {"IMAGE_BASE_URL": "https://other.example/v1"}):
                result, _ = self.execute()
                self.assertEqual(result["visual_review_status"], "pending")
                self.execute("--visual-review")
            self.assertEqual(service.call_count, 6)

    def test_unreadable_published_report_is_reread_locally_without_a_second_request(self):
        def unreadable(kind, *args, **kwargs):
            item = self.compare(kind, *args, **kwargs)
            if kind == "hero":
                item.update(decision="review", readable=False, checks={}, reasons=["报告不能读取"])
            return item

        with patch("pipeline.quality.review_card", side_effect=unreadable):
            first, _ = self.execute("--visual-review")
        self.assertEqual(first["visual_review_status"], "review")
        self.assertFalse(self.data("visual-review.json")["cards"][0]["readable"])
        shutil.rmtree(self.out / ".state")
        with patch("pipeline.quality.review_card", side_effect=AssertionError("duplicate paid submission")), \
                patch("pipeline.image_review.read_report", side_effect=self.local_ocr) as reader:
            self.assertEqual(run.main(["review", "--out", str(self.out), "--review-retries", "0"]), 0)
            self.assertEqual(reader.call_count, 3)
        self.assertTrue(self.data("visual-review.json")["cards"][0]["readable"])

    def test_wrong_model_review_cache_is_ignored_even_with_valid_png(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            self.execute("--visual-review")
        cache = self.data(".state/visual-reviews.json")
        for item in cache.values():
            item["model"] = "k3"
        (self.out/".state/visual-reviews.json").write_text(json.dumps(cache))
        manifest, _ = self.execute()
        self.assertEqual(manifest["visual_review_status"], "pending")

    def test_v1_published_reports_survive_copy_without_hidden_state(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            self.execute("--visual-review")
        shutil.rmtree(self.out / ".state")
        with patch("pipeline.quality.review_card", side_effect=AssertionError("paid twice")), \
                patch("pipeline.image_review.read_report", side_effect=self.local_ocr):
            self.assertEqual(run.main(["review", "--out", str(self.out), "--review-retries", "0"]), 0)
        self.assertEqual(self.data("visual-review.json")["status"], "review")

    def test_corrupt_report_with_matching_hash_still_needs_review(self):
        with patch("pipeline.quality.review_card", side_effect=self.compare):
            self.execute("--visual-review")
        path = self.out / ".state/visual-reviews.json"
        cache = self.data(".state/visual-reviews.json")
        item = next(item for item in cache.values() if item["kind"] == "hero")
        (self.out / item["report_file"]).write_bytes(b"error response")
        item["report_sha256"] = hashlib.sha256(b"error response").hexdigest()
        path.write_text(json.dumps(cache))
        self.execute()
        self.assertEqual(self.data("visual-review.json")["pending"], ["hero"])

    def test_corrupt_historical_metadata_does_not_block_review_of_archived_finals(self):
        self.execute()
        (self.out / "visual-review.json").write_text("incomplete old metadata")
        with patch("pipeline.quality.review_card", side_effect=self.compare) as service:
            self.assertEqual(run.main(["review", "--out", str(self.out)]), 0)
            self.assertEqual(service.call_count, 3)

    def test_archive_repairs_only_changed_product_and_replays_the_accepted_pixels(self):
        def altered_cloud(prompt, reference, target, state):
            Image.new("RGB", (100, 120), "blue").save(target)
            return {"status": "delivered"}

        with patch("pipeline.run.generate_image", altered_cloud):
            initial, _ = self.execute()
        before = {i["kind"]: (self.out / i["path"]).read_bytes() for i in initial["rendered"]}
        originals = {p: p.read_bytes() for p in (self.out / "originals").iterdir()}
        def inspect(kind, payload, reference, final, **options):
            item = self.compare(kind, payload, reference, final, **options)
            if kind == "hero" and final.read_bytes() == before[kind]:
                item["checks"]["product"] = "flag"
                item.update(decision="review", reasons=["Blue substitute for red product"])
            return item

        with patch("pipeline.quality.review_card", side_effect=inspect) as service:
            finished = run.review_archive(self.out)
        self.assertEqual(finished["visual_review_status"], "pass")
        self.assertEqual([c.args[0] for c in service.call_args_list], ["hero", "detail", "function", "hero"])
        attempt, = self.data("review-retries.json")["attempts"]
        self.assertEqual((attempt["action"], attempt["result"]["decision"]), ("source_photo", "pass"))
        self.assertEqual((self.out / attempt["before_image"]).read_bytes(), before["hero"])
        self.assertEqual(attempt["previous_review"]["checks"]["product"], "flag")
        for key in ("previous_review", "result"):
            receipt = self.out / attempt[key]["report_file"]
            self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(), attempt[key]["report_sha256"])
        new_pixels = (self.out / "images/hero.png").read_bytes()
        self.assertNotEqual(new_pixels, before["hero"])
        self.assertTrue(all(p.read_bytes() == old for p, old in originals.items()))
        with patch("pipeline.quality.review_card", side_effect=AssertionError("duplicate submission")):
            replay, _ = self.execute("--visual-review")
            self.assertEqual(replay["visual_review_status"], "pass")
            self.assertEqual((self.out / "images/hero.png").read_bytes(), new_pixels)
            self.assertEqual(run.review_archive(self.out)["visual_review_status"], "pass")
        for kind in ("detail", "function"):
            self.assertEqual((self.out / f"images/{kind}.png").read_bytes(), before[kind])

    def test_new_receipt_survives_unavailable_provider_and_resumes_the_same_attempt(self):
        from pipeline.image_review import ReviewUnavailable
        self.execute()
        original = (self.out / "images/hero.png").read_bytes()
        hero_keys = []
        def inspect(kind, *args, **options):
            if kind == "hero":
                hero_keys.append(options["fingerprint"])
                if len(hero_keys) == 2:
                    raise ReviewUnavailable("provider HTTP 503")
            slip = self.compare(kind, *args, **options)
            if kind == "hero" and len(hero_keys) == 1:
                slip.update(decision="review", checks={}, readable=False, receipt_issue="malformed_receipt",
                            reasons=["wrong reference code"])
            return slip

        with patch("pipeline.quality.review_card", side_effect=inspect):
            first = run.review_archive(self.out)
            self.assertEqual(first["visual_review_status"], "unavailable")
            self.assertEqual(self.data("visual-review.json")["retry_plan"][0]["action"], "resume_operation")
            self.assertEqual(run.review_archive(self.out)["visual_review_status"], "pass")
        self.assertEqual(len(hero_keys), 3)
        self.assertNotEqual(hero_keys[0], hero_keys[1])
        self.assertEqual(hero_keys[1], hero_keys[2])
        entry, = self.data("review-retries.json")["attempts"]
        self.assertEqual((entry["action"], entry["result"]["receipt_attempt"]), ("new_receipt", 1))
        self.assertEqual(entry["before_sha256"], entry["after"]["sha256"])
        self.assertEqual((self.out / "images/hero.png").read_bytes(), original)

    def test_persistent_layout_failure_stops_with_a_concrete_action_and_no_repeat_charge(self):
        def flag(kind, *args, **options):
            item = self.compare(kind, *args, **options)
            if kind == "detail":
                item["checks"]["layout"] = "flag"
                item.update(decision="review", reasons=["Subject obstructed"])
            return item
        with patch("pipeline.quality.review_card", side_effect=flag) as service:
            result, _ = self.execute("--visual-review")
            self.assertEqual(result["visual_review_status"], "review")
            self.assertEqual(self.data("visual-review.json")["retry_plan"][0]["action"], "replace_source")
            self.assertEqual(self.data("review-retries.json")["attempts"][0]["action"], "review_layout")
            self.assertEqual(service.call_count, 4)
            run.review_archive(self.out)
            self.assertEqual(service.call_count, 4)

    def test_old_manifest_without_reference_can_be_corrected_from_its_selected_asset(self):
        self.execute()
        manifest = self.data("manifest.json")
        for item in manifest["rendered"]:
            item.pop("reference")
        (self.out / "manifest.json").write_text(json.dumps(manifest))
        def inspect(kind, *args, **options):
            slip = self.compare(kind, *args, **options)
            if kind == "detail" and not (self.out / "review-retries.json").exists():
                slip.update(decision="review", checks=dict(slip["checks"], product="flag"))
            return slip
        with patch("pipeline.quality.review_card", side_effect=inspect):
            self.assertEqual(run.review_archive(self.out)["visual_review_status"], "pass")

    def test_manual_photo_override_does_not_reset_cumulative_card_retry_limit(self):
        def flag(kind, *args, **options):
            slip = self.compare(kind, *args, **options)
            if kind == "function":
                slip.update(decision="review", checks=dict(slip["checks"], layout="flag"))
            return slip
        with patch("pipeline.quality.review_card", side_effect=flag):
            manifest, _ = self.execute("--visual-review", "--review-retries", "1")
            original = next(i["asset_id"] for i in manifest["rendered"] if i["kind"] == "function")
            other = "base" if original == "alt" else "alt"
            self.execute("--visual-review", "--review-retries", "1", "--photo-for", "function="+other)
        self.assertEqual(len(self.data("review-retries.json")["attempts"]), 1)
        step, = self.data("visual-review.json")["retry_plan"]
        self.assertFalse(step["automatic"])
        self.assertEqual(step["attempts_used"], 1)

    def test_journal_records_local_ocr_recovery_on_the_same_receipt(self):
        def inspect(kind, *args, **options):
            slip = self.compare(kind, *args, **options)
            if kind == "hero":
                if (self.out / "review-retries.json").exists():
                    slip.update(decision="review", readable=False, checks={}, reader="unavailable",
                                reasons=["OCR not installed"], receipt_issue="ocr_unavailable")
                else:
                    slip.update(decision="review", checks=dict(slip["checks"], layout="flag"))
            return slip
        with patch("pipeline.quality.review_card", side_effect=inspect):
            first, _ = self.execute("--visual-review")
        self.assertEqual(first["visual_review_status"], "review")
        step, = self.data("visual-review.json")["retry_plan"]
        self.assertEqual((step["action"], step["automatic"]), ("restore_ocr", False))
        with patch("pipeline.quality.review_card", side_effect=AssertionError("duplicate submission")), \
                patch("pipeline.image_review.read_report",
                      side_effect=lambda p: ("tesseract", self.slip_lines(p.stem.split("-", 1)[1]))):
            self.assertEqual(run.review_archive(self.out)["visual_review_status"], "pass")
        entry, = self.data("review-retries.json")["attempts"]
        self.assertEqual(entry["result"]["decision"], "pass")
        self.assertEqual(entry["previous_results"][0]["receipt_issue"], "ocr_unavailable")
        self.assertEqual(entry["previous_results"][0]["report_sha256"], entry["result"]["report_sha256"])

    def test_interrupted_archive_publication_recovers_prepared_correction_before_reviewing(self):
        self.execute()
        prior = self.data("manifest.json")
        def inspect(kind, *args, **options):
            slip = self.compare(kind, *args, **options)
            if kind == "hero" and not (self.out / "review-retries.json").exists():
                slip.update(decision="review", checks=dict(slip["checks"], layout="flag"))
            return slip
        write = run.write_json
        def interrupt(path, data):
            if path.name == "manifest.json" and data.get("visual_review_status") == "pending":
                raise OSError("interrupted manifest rename")
            write(path, data)

        with patch("pipeline.quality.review_card", side_effect=inspect), patch("pipeline.run.write_json", interrupt):
            with self.assertRaisesRegex(OSError, "interrupted"):
                run.review_archive(self.out)
        self.assertEqual(self.data("manifest.json"), prior)
        with patch("pipeline.quality.review_card", side_effect=inspect) as service:
            self.assertEqual(run.review_archive(self.out)["visual_review_status"], "pass")
            self.assertEqual([c.args[0] for c in service.call_args_list], ["hero"])
        self.assertEqual(len(self.data("review-retries.json")["attempts"]), 1)
