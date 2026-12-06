import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image


class ImageReviewTest(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec("pipeline.image_review"), "Image 2.5 reviewer is missing")
        from pipeline import image_review
        self.api = image_review
        self.enterContext(patch.dict(os.environ, {"IMAGE_MODEL": "test-review-model"}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ref = self.root / "source.jpg"
        self.final = self.root / "result.png"
        Image.new("RGB", (120, 90), "red").save(self.ref)
        Image.new("RGB", (90, 120), "blue").save(self.final)
        self.lines = ["REF 123456", "FINAL: 234567", "PRODUCT: FLAG", "COPY PASS", "LAYOUT: PASS",
                      "LEFT Red circle", "RIGHT Blue square replaces", "the red circle."]

    def test_sheet_contains_the_two_pixel_only_codes_and_each_individual_verdict(self):
        checks, reasons = self.api.parse_slip(self.lines, "123456", "234567")
        self.assertEqual(checks, {"product":"flag", "copy":"pass", "layout":"pass"})
        self.assertIn("the red circle.", " ".join(reasons))
        for modified in (["REF 123457", *self.lines[1:]], self.lines[:2] + ["PRODUCT PASS","PRODUCT FLAG"] + self.lines[3:],
                         self.lines[:4] + self.lines[5:], self.lines[:6], self.lines[:4]+["LAYOUT PASS OR FLAG"]+self.lines[5:]):
            with self.subTest(lines=modified), self.assertRaises(ValueError):
                self.api.parse_slip(modified, "123456", "234567")

    def test_bad_service_output_and_wrong_readbacks_never_pass(self):
        calls = []
        def generate(prompt, reference, target, state_dir, *, model, additional_references):
            calls.append((prompt,model))
            sources = [reference,*additional_references]
            self.assertEqual(len(sources),2)
            for src,expect in zip(sources,("red","blue")):
                with Image.open(src) as image:
                    self.assertGreater(image.height, 100)
                    pixel = image.getpixel((image.width//2,image.height-10))
                    self.assertGreater(pixel[0] if expect == "red" else pixel[2], 245)
                    self.assertLess(pixel[2] if expect == "red" else pixel[0], 8)
            target.parent.mkdir(parents=True,exist_ok=True)
            Image.new("RGB",(40,40),"white").save(target)
        payload={"sku":{"id":"a","name":"table"},"card":{"title":"Стол","lines":["Размер 45 см"]},"facts":[]}
        with patch("pipeline.image_review.generate_image",generate), patch("pipeline.image_review.read_report",
                return_value=("apple_vision", ["REF 111111", "FINAL 222222", "PRODUCT PASS","COPY PASS",
                                                "LAYOUT PASS","LEFT A table","RIGHT A table"])):
            r=self.api.review_card("hero",payload,self.ref,self.final,root=self.root,fingerprint="f"*64)
        self.assertEqual(calls[0][1], "test-review-model")
        self.assertIn("Размер 45 см",calls[0][0])
        self.assertEqual((r["decision"],r["readable"]),("review",False))
        self.assertEqual(r.get("receipt_issue"), "malformed_receipt")
        self.assertTrue((self.root/r["report_file"]).is_file())

    def test_blank_receipt_is_distinct_from_unavailable_local_ocr(self):
        from pipeline.report_ocr import BlankReviewSlip
        key = "1" * 64
        report = self.root / "visual-evidence" / f"hero-{key}.png"
        report.parent.mkdir()
        Image.new("RGB", (200, 200), "white").save(report)
        for error, issue in [(BlankReviewSlip(), "malformed_receipt"), (OSError(), "ocr_unavailable")]:
            with self.subTest(issue=issue), patch("pipeline.image_review.read_report", side_effect=error):
                row = self.api.read_card("hero", self.root, key)
                self.assertEqual((row.get("receipt_issue"), row["readable"], row["decision"]), (issue, False, "review"))

    def test_printed_reference_and_final_identifiers_are_never_in_the_written_prompt(self):
        fingerprint="1"*64
        ref_num,final_num=self.api.pair_codes(fingerprint)
        self.assertNotEqual(ref_num,final_num)
        payload={"sku":{"id":"a"},"card":{"title":"Стол","lines":[]},"facts":[]}
        def make(prompt, reference, target, state_dir, **kwargs):
            self.assertNotIn(ref_num,prompt)
            self.assertNotIn(final_num,prompt)
            target.parent.mkdir(parents=True,exist_ok=True)
            Image.new("RGB",(40,40),"white").save(target)
        complete=[f"REF {ref_num}",f"FINAL {final_num}","PRODUCT PASS","COPY PASS","LAYOUT PASS","LEFT Red table","RIGHT Red table"]
        with patch("pipeline.image_review.generate_image",make),patch("pipeline.image_review.read_report",return_value=("tesseract",complete)):
            r=self.api.review_card("hero",payload,self.ref,self.final,root=self.root,fingerprint=fingerprint)
        self.assertEqual((r["decision"],r["readable"]),("pass",True))

    def test_endpoint_cannot_expose_credentials_in_the_fingerprint_or_on_the_wire(self):
        for url in ("http://bad.example/v1","https://user:pass@bad.example/v1","https://good.example/v1?key=y","https://good.example/v1#extra"):
            with self.subTest(url=url), patch.dict("os.environ",{"IMAGE_BASE_URL":url}), self.assertRaises(ValueError):
                self.api.review_endpoint()
