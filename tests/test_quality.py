import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from pipeline.quality import check_set, review_images


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"IMAGE_MODEL": "test-review-model"}))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        image = Image.new("RGB", (90, 120), "white")
        ImageDraw.Draw(image).rectangle((30, 40, 60, 80), fill="red")
        image.save(self.root / "original.png")
        image.save(self.root / "hero.png")
        image.save(self.root / "dims.png")
        self.product = {
            "sku": {"id": "1", "name": "黑色桌"}, "assets": [
                {"id": "base", "role": "sku", "path": "original.png"}],
            "sources": [
                {"id": "name", "kind": "text", "text": "折叠桌", "ru": "Складной стол", "fact_kind": "identity"},
                {"id": "size", "kind": "text", "text": "桌面长 45 厘米", "ru": "Длина 45 см", "fact_kind": "dimensions"},
            ]}
        self.plan = {"facts": [
            {"id": "name-f", "kind": "identity", "source_ids": ["name"], "ru": "Складной стол"},
            {"id": "size-f", "kind": "dimensions", "source_ids": ["size"], "ru": "Длина 45 см"},
        ], "cards": [
            {"kind": "hero", "asset_id": "base", "fact_ids": ["name-f"], "title": "Складной стол", "lines": []},
            {"kind": "dimensions", "asset_id": "base", "fact_ids": ["size-f"], "title": "Размеры", "lines": ["Длина 45 см"]},
        ]}
        self.rendered = [
            dict(kind=kind, asset_id="base", path=path, metrics={"width": 90, "height": 120, "text_fits": True})
            for kind, path in (("hero", "hero.png"), ("dimensions", "dims.png"))
        ]

    def report(self):
        return check_set(self.product, self.plan, self.root, self.rendered)

    def codes(self):
        report = self.report()
        self.assertFalse(report["passed"])
        return {issue["code"] for issue in report["issues"]}

    def test_verified_output_records_separate_pending_visual_questions(self):
        result = self.report()
        self.assertTrue(result["passed"], result["issues"])
        self.assertEqual(result["issues"], [])
        self.assertEqual({q["status"] for q in result["visual_review"]}, {"pending"})
        self.assertGreaterEqual(len(result["visual_review"]), 3)

    def test_decode_actual_image_and_detect_broken_or_invisible_images(self):
        (self.root / "hero.png").write_bytes(b"unreadable")
        self.assertIn("decode", self.codes())
        Image.new("RGB", (90, 120), "blue").save(self.root / "hero.png")
        self.assertIn("blank", self.codes())
        image = Image.new("RGBA", (90, 120), (255, 255, 255, 0))
        image.putpixel((10, 10), (0, 0, 0, 0))
        image.save(self.root / "hero.png")
        self.assertIn("blank", self.codes())

    def test_decode_overrides_render_metrics_and_overflow_is_reported(self):
        with Image.open(self.root / "hero.png") as original:
            original.resize((60, 60)).save(self.root / "hero.png")
        self.rendered[0]["metrics"]["text_fits"] = False
        self.assertGreaterEqual(self.codes(), {"aspect_ratio", "render_metrics", "text_overflow"})

    def test_all_outputs_must_match_the_requested_set_exactly(self):
        self.rendered = [self.rendered[0], self.rendered[0], dict(self.rendered[1], kind="scene")]
        self.assertGreaterEqual(self.codes(), {"duplicate_output", "missing_output", "unexpected_output"})

    def test_asset_role_and_rendered_reference_must_match_the_plan(self):
        self.product["assets"][0]["role"] = "gallery"
        self.rendered[0]["asset_id"] = "other"
        self.assertGreaterEqual(self.codes(), {"asset_role", "asset_mismatch"})

    def test_packaging_and_missing_citations_fail_even_if_the_png_is_valid(self):
        self.product["sources"][1]["kind"] = "packaging"
        self.plan["cards"][0]["fact_ids"] = ["unknown"]
        self.assertGreaterEqual(self.codes(), {"packaging", "fact_reference"})

    def test_untraceable_russian_and_untranslated_text_fail(self):
        self.plan["cards"][1]["lines"] = ["Длина 45 см и гарантия 10 лет", "Product size"]
        self.assertGreaterEqual(self.codes(), {"copy_provenance", "russian_copy"})

    def test_modified_fact_and_new_numbers_fail_at_source_boundary(self):
        self.plan["facts"][1]["ru"] = "Длина 450 см"
        self.plan["cards"][1]["lines"] = ["Длина 450 см"]
        self.assertGreaterEqual(self.codes(), {"source_copy", "source_numbers"})

    def test_valid_body_clause_in_mixed_source_survives_qa_but_package_does_not(self):
        self.product["sources"][1]["text"] = "本体长度 45 厘米；包装长度 51 厘米"
        self.plan["facts"][1]["evidence"] = [{"source_id":"size","quote":"长度 45 厘米","clause":"本体长度 45 厘米","mode":"text"}]
        self.assertTrue(self.report()["passed"])
        self.plan["facts"][1]["evidence"][0].update(quote="长度 51 厘米",clause="长度 51 厘米")
        self.assertFalse(self.report()["passed"])

    def test_changed_raster_digest_fails_even_with_identical_shape_and_layout_metrics(self):
        self.rendered[0]["sha256"] = hashlib.sha256((self.root/"hero.png").read_bytes()).hexdigest()
        image = Image.new("RGB",(90,120),"green")
        image.putpixel((20,30),(65,0,32))
        image.save(self.root/"hero.png")
        self.assertIn("output_digest", self.codes())

    def test_missing_source_and_external_output_paths_fail(self):
        self.plan["facts"][1]["source_ids"] = ["missing"]
        self.rendered[0]["path"] = str(Path(__file__).resolve())
        self.assertGreaterEqual(self.codes(), {"source_reference", "output_path"})

    def test_raw_image_caption_cannot_claim_reviewed_text_provenance(self):
        size = self.product["sources"][1]
        size.pop("ru")
        size.pop("fact_kind")
        size.update(kind="image", asset_id="base")
        self.plan["facts"][1]["evidence"] = [
            {"source_id":"size", "mode":"text", "quote":size["text"], "clause":size["text"]}]
        self.assertIn("source_reference", self.codes())

    def test_legacy_gallery_role_needs_a_bound_source_report(self):
        self.product["assets"][0]["role"] = "gallery"
        self.plan["asset_roles"] = {
            "base": {"role":"product", "verified":True, "basis":"Matching silhouette", "sku_label":"1"}}
        self.assertIn("source_reference", self.codes())

    def test_missing_fact_source_list_remains_a_qa_issue(self):
        self.plan["facts"][1].pop("source_ids")
        self.assertIn("source_reference", self.codes())

    def test_final_review_sends_both_verified_images_and_copy_to_image25(self):
        seen = []
        def compare(kind, payload, reference, final, *, root, fingerprint):
            self.assertEqual(payload["card"], self.plan["cards"][len(seen)])
            for path in (reference, final):
                with Image.open(path) as image:
                    image.verify()
            seen.append((reference.name, final.name))
            report = root / "visual-evidence" / f"{kind}-{fingerprint}.png"
            report.parent.mkdir(exist_ok=True)
            report.write_bytes(final.read_bytes())
            return dict(kind=kind, decision="review", reasons=["主体需核对"], model="test-review-model",
                        checks={"product": "flag", "copy": "pass", "layout": "pass"},
                        report_file=report.relative_to(root).as_posix(),
                        report_sha256=hashlib.sha256(report.read_bytes()).hexdigest(),
                        readable=True, reader="tesseract")

        with patch("pipeline.quality.review_card", compare), \
                patch("pipeline.llm.chat", side_effect=AssertionError("Final QA called the reasoning model")):
            result = review_images(self.product, self.plan, self.root, self.rendered)
        self.assertEqual(seen, [("original.png", "hero.png"), ("original.png", "dims.png")])
        self.assertEqual((result["method"], result["model"], result["protocol"], result["status"]),
                         ("image_report", "test-review-model", "image25-report-v1", "review"))
        self.assertEqual([r["kind"] for r in result["cards"]], ["hero", "dimensions"])

    def test_verdict_without_image_evidence_never_passes(self):
        with patch("pipeline.quality.review_card", return_value={"decision": "pass"}), \
                patch("pipeline.llm.chat", side_effect=AssertionError("Final QA called the reasoning model")):
            with self.assertRaisesRegex(ValueError, "hero"):
                review_images(self.product, self.plan, self.root, self.rendered)
