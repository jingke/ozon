import json
import os
import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline import quality
from pipeline.render import render_card
from pipeline.report_ocr import BlankReviewSlip


RUN = Path(__file__).resolve().parents[1] / "samples/wpt-red/run"


def archive(name):
    return json.loads((RUN / name).read_text(encoding="utf-8"))


class CaptionOCRTests(unittest.TestCase):
    def setUp(self):
        self.plan = archive("effective-plan.json")
        self.cards = {c["kind"]: c for c in self.plan["cards"]}
        self.rendered = archive("manifest.json")["rendered"]
        self.outputs = {o["kind"]: o for o in self.rendered}

    def inspect(self, kind):
        from pipeline.caption_ocr import check_numbers
        row = self.outputs[kind]
        return check_numbers(self.cards[kind], RUN / row["path"], row["metrics"])

    def test_model_pass_and_wrong_visible_digit_produce_review_with_distinct_evidence(self):
        raw = {r["kind"]: r for r in archive("visual-review.json")["cards"]}
        from pipeline.image_review import review_model
        def service(kind, *args, **kwargs):
            return dict(raw[kind], decision=raw[kind].get("model_decision", raw[kind]["decision"]),
                        model=review_model())

        with patch.dict(os.environ, {"IMAGE_BASE_URL": "https://www.nervgate.com/v1",
                              "IMAGE_MODEL": "GPT-Image-2.5-Flare"}), \
                patch("pipeline.quality.review_card", side_effect=service), \
                patch("pipeline.quality.read_card",
                      side_effect=lambda kind, root, key: dict(raw[kind], readable=True)), \
                patch("pipeline.caption_ocr.read_report", side_effect=[
                    ("apple_vision", ["55 карт"]), ("apple_vision", ["98 × 63 мм"]),
                    ("apple_vision", ["63 мM"]), ("apple_vision", ["88 MM"])]) as ocr:
            reviewed = quality.review_images(archive("product.json"), self.plan, RUN, self.rendered)
        result = {r["kind"]: r for r in reviewed["cards"]}
        self.assertEqual(ocr.call_count, 4)
        self.assertEqual(result["hero"]["decision"], "pass")
        self.assertEqual(result["detail"]["number_check"]["status"], "not_applicable")
        row = result["dimensions"]
        self.assertEqual((row["checks"]["copy"], row["model_decision"], row["decision"]), ("pass", "pass", "review"))
        self.assertEqual(row["report_sha256"], raw["dimensions"]["report_sha256"])
        numbers = row["number_check"]
        self.assertEqual((numbers["method"], numbers["status"]), ("final_pixels_ocr", "review"))
        self.assertEqual([c["match"] for c in numbers["regions"]], [False, True, True])
        self.assertEqual(numbers["regions"][0]["observed"], ["98 × 63 мм"])

    def test_units_order_and_schematic_are_checked_even_when_all_digits_are_present(self):
        cases = [
            (["８８ х ６３ мM", "63 MM", "88 мм"], "pass"),
            (["88 × 63 см", "63 мм", "88 мм"], "review"),
            (["63 × 88 мм", "63 мм", "88 мм"], "review"),
            (["88 + 63 мм", "63 мм", "88 мм"], "review"),
            (["88 × 63 мм", "63 мм", "98 мм"], "review"),
        ]
        for readings, status in cases:
            with self.subTest(readings=readings), patch("pipeline.caption_ocr.read_report",
                    side_effect=[("tesseract", [line]) for line in readings]):
                self.assertEqual(self.inspect("dimensions")["status"], status)

    def test_missing_reader_or_unusable_coordinates_leave_review_open(self):
        with patch("pipeline.caption_ocr.read_report", side_effect=OSError("no reader")):
            check = self.inspect("hero")
        self.assertEqual(check["status"], "review")
        self.assertEqual(check.get("issue"), "ocr_unavailable")
        self.assertFalse(check["regions"][0]["match"])
        self.outputs["hero"]["metrics"]["text_runs"] = []
        with patch("pipeline.caption_ocr.read_report", side_effect=AssertionError("no valid crop")):
            self.assertEqual(self.inspect("hero")["status"], "review")

    def test_successful_reader_with_no_legible_text_marks_numbers_unreadable(self):
        with patch("pipeline.caption_ocr.read_report", side_effect=BlankReviewSlip("no text")):
            check = self.inspect("hero")
        self.assertEqual(check["status"], "review")
        self.assertEqual(check.get("issue"), "unreadable_numbers")
        self.assertFalse(check["regions"][0]["match"])

    def test_range_punctuation_preserves_signed_endpoints_units_and_decimals(self):
        cases = [
            ("1–3 см", "1-3 см", "pass"),
            ("1–3 см", "1 - 3 см", "pass"),
            ("−1,5–−0,5 см", "-1.5--0.5 см", "pass"),
            ("1–3 см", "1 3 см", "review"),
            ("1–3 см", "1 -3 см", "review"),
            ("1–3 см", "3-1 см", "review"),
            ("1–3 см", "1-3 мм", "review"),
            ("−1,5–−0,5 см", "1.5--0.5 см", "review"),
            ("1,5–3 см", "15-3 см", "review"),
            ("−3 см", "3 см", "review"),
        ]
        for expected, observed, status in cases:
            with self.subTest(expected=expected, observed=observed), patch(
                    "pipeline.caption_ocr.read_report", return_value=("apple_vision", [observed])):
                self.cards["hero"] = {"title": "Размеры", "lines": [expected]}
                self.assertEqual(self.inspect("hero")["status"], status)

    def test_installed_reader_checks_actual_wpt_count_dimensions_and_a_changed_final(self):
        try:
            packs = subprocess.check_output(["tesseract", "--list-langs"], text=True, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            packs = ""
        if not ({"eng", "rus"} <= set(packs.splitlines()) or (platform.system() == "Darwin" and shutil.which("swift"))):
            self.skipTest("Requires Russian and English Tesseract packs or macOS Vision")
        from pipeline.caption_ocr import check_numbers
        for kind in ("hero", "dimensions"):
            self.assertEqual(self.inspect(kind)["status"], "pass", kind)
        expected = self.cards["dimensions"]
        changed = dict(expected, lines=[line.replace("88", "98") for line in expected["lines"]])
        with tempfile.TemporaryDirectory() as directory:
            final = Path(directory) / "changed.png"
            metrics = render_card(changed, RUN / self.outputs["dimensions"]["reference"], final)
            result = check_numbers(expected, final, metrics)
        self.assertEqual(result["status"], "review")
        self.assertIn("98", " ".join(result["regions"][0]["observed"]))
        self.assertFalse(result["regions"][0]["match"])
