import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw


PASS = json.dumps({"product": "pass", "copy": "pass", "layout": "pass",
                   "left": "Black folding table, white top", "right": "Same table with caption", "issues": ""}, ensure_ascii=False)
FLAG = json.dumps({"product": "flag", "copy": "pass", "layout": "pass",
                   "left": "Black folding table", "right": "Table is white instead of black",
                   "issues": "Product colour changed"}, ensure_ascii=False)


class VisionCardReviewTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "REVIEW_PROVIDER": "vision",
            "REASONING_BASE_URL": "https://reasoning.example/v1", "REASONING_MODEL": "test-vision-model",
        }, clear=True))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.reference = self.root / "reference.png"
        self.final = self.root / "final.png"
        Image.new("RGB", (60, 80), "black").save(self.reference)
        Image.new("RGB", (90, 120), "white").save(self.final)
        self.payload = {"sku": {"id": "1", "name": "黑色桌"},
                        "card": {"kind": "hero", "title": "Стол", "lines": []}, "facts": []}
        self.fingerprint = hashlib.sha256(b"pair").hexdigest()

    def review(self, answer=PASS):
        from pipeline.vision_review import review_card_vision
        with patch("pipeline.vision_review.chat", return_value=answer) as model:
            record = review_card_vision("hero", self.payload, self.reference, self.final,
                                        root=self.root, fingerprint=self.fingerprint)
        return record, model

    def test_pass_verdict_is_persisted_and_reused_without_another_call(self):
        record, model = self.review()
        self.assertEqual(record["decision"], "pass")
        self.assertEqual(record["checks"], {"product": "pass", "copy": "pass", "layout": "pass"})
        self.assertEqual((record["reader"], record["model"]), ("vision_llm", "test-vision-model"))
        receipt = self.root / record["report_file"]
        self.assertEqual(receipt.suffix, ".json")
        self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(), record["report_sha256"])
        saved = json.loads(receipt.read_text())
        self.assertEqual(saved["fingerprint"], self.fingerprint)
        self.assertEqual(saved["caption"], ["Стол"])
        record2, model2 = self.review()
        model2.assert_not_called()
        self.assertEqual(record2["report_sha256"], record["report_sha256"])

    def test_flag_verdict_marks_review_and_keeps_reasons(self):
        record, _ = self.review(FLAG)
        self.assertEqual(record["decision"], "review")
        self.assertEqual(record["checks"]["product"], "flag")
        self.assertTrue(any("colour" in reason for reason in record["reasons"]))

    def test_malformed_or_ambiguous_answers_raise_review_unavailable(self):
        from pipeline.image_review import ReviewUnavailable
        for answer in ("no json at all", '{"product": "maybe", "copy": "pass", "layout": "pass"}',
                       '{"product": "pass"}'):
            with self.subTest(answer=answer):
                fingerprint = hashlib.sha256(answer.encode()).hexdigest()
                with patch("pipeline.vision_review.chat", return_value=answer):
                    from pipeline.vision_review import review_card_vision
                    with self.assertRaises(ReviewUnavailable):
                        review_card_vision("hero", self.payload, self.reference, self.final,
                                           root=self.root, fingerprint=fingerprint)

    def test_read_verdict_reuses_the_receipt_and_flags_a_missing_one(self):
        record, _ = self.review()
        from pipeline.vision_review import read_verdict
        again = read_verdict("hero", self.root, self.fingerprint)
        self.assertEqual((again["decision"], again["report_sha256"]), ("pass", record["report_sha256"]))
        missing = read_verdict("hero", self.root, hashlib.sha256(b"other").hexdigest())
        self.assertEqual((missing["readable"], missing["receipt_issue"]), (False, "malformed_receipt"))

    def test_dispatch_follows_review_provider(self):
        from pipeline import image_review
        self.assertEqual(image_review.review_model(), "test-vision-model")
        self.assertEqual(image_review.review_endpoint(), "https://reasoning.example/v1")
        self.assertEqual(image_review.review_protocol(), "vision-verdict-v1")
        self.assertEqual(image_review.review_method(), "vision_verdict")
        with patch.dict(os.environ, {"REVIEW_PROVIDER": "image", "IMAGE_MODEL": "slip-model"}):
            self.assertEqual(image_review.review_model(), "slip-model")
            self.assertEqual(image_review.review_protocol(), "image25-report-v1")


class VisionSourceReviewTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "REVIEW_PROVIDER": "vision",
            "REASONING_BASE_URL": "https://reasoning.example/v1", "REASONING_MODEL": "test-vision-model",
        }, clear=True))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.anchor = self.root / "anchor.png"
        self.source = self.root / "source.png"
        Image.new("RGB", (60, 60), "red").save(self.anchor)
        Image.new("RGB", (60, 60), "blue").save(self.source)
        self.sku = {"id": "606", "name": "15尺双翼"}

    def verify(self, answer, **kwargs):
        from pipeline.vision_review import verify_source_vision
        options = dict(root=self.root, sku=self.sku, anchor_id="anchor", asset_id="source",
                       purpose="role:product", statement="Whole product visible")
        options.update(kwargs)
        with patch("pipeline.vision_review.chat", return_value=answer) as model:
            return verify_source_vision(self.anchor, self.source, **options), model

    def test_supported_role_check_returns_a_bound_receipt(self):
        answer = json.dumps({"match": "yes", "object": "product", "support": "yes",
                             "basis": "Same folding house with blue door panel"}, ensure_ascii=False)
        result, model = self.verify(answer)
        self.assertTrue(all(result[k] for k in ("matched", "product", "supported", "readable")))
        self.assertEqual(result["reader"], "vision_llm")
        receipt = self.root / result["report_file"]
        self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(), result["report_sha256"])
        # A second identical verification reuses the receipt without a model call.
        again, model2 = self.verify(answer)
        model2.assert_not_called()
        self.assertEqual(again["report_sha256"], result["report_sha256"])

    def test_receipt_passes_source_review_validation(self):
        from pipeline.source_review import valid_source_receipt
        answer = json.dumps({"match": "yes", "object": "product", "support": "yes",
                             "basis": "Same folding house with blue door panel"}, ensure_ascii=False)
        result, _ = self.verify(answer)
        check = dict(result, asset_id="source", anchor_id="anchor", selected_sku=True, object="product")
        assets = {"anchor": {"path": "anchor.png", "role": "sku"}, "source": {"path": "source.png", "role": "gallery"}}
        self.assertTrue(valid_source_receipt(check, self.root, assets, self.sku, "source",
                                             "role:product", "Whole product visible"))
        tampered = dict(check, report_sha256="0" * 64)
        self.assertFalse(valid_source_receipt(tampered, self.root, assets, self.sku, "source",
                                              "role:product", "Whole product visible"))

    def test_ocr_clause_must_match_the_candidate_transcription(self):
        answer = json.dumps({"match": "yes", "object": "product", "support": "yes",
                             "basis": "Printed clause beside the house", "clause": "展开尺寸 590 cm"}, ensure_ascii=False)
        result, _ = self.verify(answer, purpose="ocr", statement="展开尺寸 590 cm / Размер 590 см",
                                transcription="展开尺寸 590 cm")
        self.assertTrue(result["supported"])
        mismatched, _ = self.verify(answer, purpose="ocr", statement="展开尺寸 590 cm / Размер 590 см",
                                    transcription="展开尺寸 600 cm")
        self.assertFalse(mismatched["supported"])

    def test_unanchored_identity_needs_the_printed_label(self):
        answer = json.dumps({"match": "yes", "object": "product", "support": "yes",
                             "basis": "Label beside the product", "label": "15尺双翼"}, ensure_ascii=False)
        result, _ = self.verify(answer, anchor_id=None, sku_label="15尺双翼")
        self.assertTrue(result["matched"])
        wrong, _ = self.verify(answer, anchor_id=None, sku_label="15尺双翼", statement="x")
        self.assertTrue(wrong["matched"])
        missing_label, _ = self.verify(answer.replace("15尺双翼", "UNKNOWN"), anchor_id=None,
                                       sku_label="15尺双翼", statement="Label check without a label")
        self.assertFalse(missing_label["matched"])


class VisionQualityIntegrationTests(unittest.TestCase):
    """review_images must run end to end on the vision backend, including the retry plan."""

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            "PYTHON_DOTENV_DISABLED": "1", "REVIEW_PROVIDER": "vision",
            "REASONING_BASE_URL": "https://reasoning.example/v1", "REASONING_MODEL": "test-vision-model",
        }, clear=True))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        image = Image.new("RGB", (90, 120), "white")
        ImageDraw.Draw(image).rectangle((20, 20, 60, 90), fill="red")
        image.save(self.root / "original.png")
        image.save(self.root / "hero.png")
        self.product = {"sku": {"id": "1", "name": "折叠房"},
                        "assets": [{"id": "base", "role": "sku", "path": "original.png"}],
                        "sources": [{"id": "name", "kind": "text", "text": "折叠房",
                                     "ru": "Складной дом", "fact_kind": "identity"}]}
        self.plan = {"facts": [{"id": "name-f", "kind": "identity", "source_ids": ["name"],
                                "ru": "Складной дом"}],
                     "cards": [{"kind": "hero", "asset_id": "base", "fact_ids": ["name-f"],
                                "title": "Складной дом", "lines": []}]}
        self.rendered = [dict(kind="hero", asset_id="base", path="hero.png",
                              metrics={"width": 90, "height": 120, "text_fits": True})]

    def test_pass_then_cached_and_flag_produces_source_photo_fallback(self):
        from pipeline.quality import review_images
        from pipeline.review_retry import retry_plan
        cache = self.root / ".state" / "visual-reviews.json"
        with patch("pipeline.vision_review.chat", return_value=PASS) as model:
            review = review_images(self.product, self.plan, self.root, self.rendered, cache_path=cache)
            self.assertEqual(review["status"], "pass")
            self.assertEqual(review["method"], "vision_verdict")
            self.assertEqual(model.call_count, 1)
            again = review_images(self.product, self.plan, self.root, self.rendered, cache_path=cache)
            self.assertEqual(model.call_count, 1, "cached verdict must be reused")
            self.assertEqual(again["status"], "pass")
        (self.root / "hero.png").unlink()
        image = Image.new("RGB", (90, 120), "white")
        ImageDraw.Draw(image).rectangle((20, 20, 60, 90), fill="blue")
        image.save(self.root / "hero.png")
        self.rendered[0] = dict(self.rendered[0])
        with patch("pipeline.vision_review.chat", return_value=FLAG):
            review = review_images(self.product, self.plan, self.root, self.rendered, cache_path=cache)
        self.assertEqual(review["status"], "review")
        steps = retry_plan(review, self.rendered, [], 3)
        self.assertEqual(steps[0]["action"], "source_photo")
        self.assertTrue(steps[0]["automatic"])


if __name__ == "__main__":
    unittest.main()
