import hashlib
import os
import platform
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from pipeline.report_ocr import read_report


class SourceRoleSlipTests(unittest.TestCase):
    codes = ("466072", "663615")
    slip = ["REF 466072", "SOURCE 663615", "MATCH YES", "OBJECT PRODUCT", "SUPPORT YES",
            "BASIS Visible card design and", "logo matches reference.", "SUITABILITY YES"]

    def parse(self, lines, **changes):
        from pipeline.source_review import _parse_slip

        options = dict(anchored=True, ocr=False, role=True)
        options.update(changes)
        return _parse_slip(lines, self.codes, **options)

    def test_real_role_slip_accepts_wrapped_basis_and_optional_agreeing_suitability(self):
        for lines in (self.slip, self.slip[:-1]):
            with self.subTest(lines=lines):
                result = self.parse(lines)
                self.assertEqual(result["BASIS"], "Visible card design and logo matches reference.")
                self.assertEqual((result["MATCH"], result["OBJECT"], result["SUPPORT"]),
                                 ("YES", "PRODUCT", "YES"))

    def test_role_slip_rejects_conflicts_duplicate_decisions_unknown_labels_or_missing_fields(self):
        invalid_slips = {
            "contradictory": [*self.slip[:-1], "SUITABILITY NO"],
            "uncertain": [*self.slip[:-1], "SUITABILITY UNSURE"],
            "repeated": [*self.slip, "SUITABILITY YES"],
            "unknown after basis": [*self.slip[:6], "CONFIDENCE HIGH", *self.slip[6:]],
            "unknown with delimiter": [*self.slip[:6], "verdict: approve", *self.slip[6:]],
            "unknown decisive lowercase": [*self.slip[:6], "recommendation no", *self.slip[6:]],
            "decision with missing value": [*self.slip[:6], "match", *self.slip[6:]],
            "decisive instruction": [*self.slip[:6], "reject this item", *self.slip[6:]],
            "unknown at end": [*self.slip, "CONFIDENCE HIGH"],
            "missing support": [*self.slip[:4], *self.slip[5:]],
            "missing object": [*self.slip[:3], *self.slip[4:]],
            "missing match": [*self.slip[:2], *self.slip[3:]],
            "wrong code": ["REF 466073", *self.slip[1:]],
        }
        for case, lines in invalid_slips.items():
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.parse(lines)

    def test_suitability_is_unexpected_for_non_role_checks(self):
        with self.assertRaises(ValueError):
            self.parse(self.slip, role=False)


class SourceReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.anchor = self.root / "anchor.png"
        self.source = self.root / "source.png"
        Image.new("RGB", (160, 100), "red").save(self.anchor)
        Image.new("RGB", (160, 100), "blue").save(self.source)
        self.requests = []
        self.lines = ["MATCH YES", "OBJECT PRODUCT", "SUPPORT YES", "BASIS Same round metal hinge"]
        patches = [
            patch("pipeline.source_review.pair_codes", return_value=("764290", "243761")),
            patch("pipeline.source_review.generate_image", side_effect=self.generate),
            patch("pipeline.source_review.read_report", side_effect=self.read),
            patch.dict(os.environ, {"IMAGE_BASE_URL": "https://images.example.com/v1",
                                    "IMAGE_MODEL": "test-review-model"}),
        ]
        for mocked in patches:
            mocked.start()
            self.addCleanup(mocked.stop)

    def generate(self, prompt, first, target, operation, *, model, additional_references):
        self.assertEqual(len(additional_references), 1)
        first, second = (first, *additional_references)
        with Image.open(first) as first_im, Image.open(second) as second_im:
            self.assertNotEqual(first.read_bytes(), second.read_bytes())
            self.assertIn(first_im.getpixel((first_im.width // 2, first_im.height - 1)),
                          {(255, 0, 0), (0, 0, 255)})
            self.assertEqual(second_im.getpixel((second_im.width // 2, second_im.height - 1)),
                             (0, 0, 255))
        self.assertNotIn("764290", prompt)
        self.assertNotIn("243761", prompt)
        self.requests.append((prompt, target, operation, model))
        target.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (16, 16), "white").save(target)
        return {"output_sha256": hashlib.sha256(target.read_bytes()).hexdigest()}

    def read(self, target, **kwargs):
        self.assertEqual(target.read_bytes(), self.requests[-1][1].read_bytes())
        self.reader_options = kwargs
        return "apple_vision", ["REF 764290", "SOURCE: 243761", *self.lines]

    def verify(self, **changes):
        from pipeline.source_review import verify_source

        args = dict(root=self.root, sku={"id": "A42", "name": "Green device"}, anchor_id="base",
                    asset_id="gallery", purpose="visual", statement="Round metal hinge")
        args.update(changes)
        return verify_source(self.anchor, self.source, **args)

    def test_binds_the_two_photos_and_persists_the_report(self):
        result = self.verify()
        self.assertEqual((result["matched"], result["product"], result["supported"]), (True, True, True))
        self.assertEqual(result["basis"], "Same round metal hinge")
        self.assertEqual(result["model"], "test-review-model")
        prompt, target, operation, model = self.requests[-1]
        self.assertEqual(model, result["model"])
        self.assertIn("Round metal hinge", prompt)
        self.assertEqual(target.parent, self.root / "source-visual-evidence")
        self.assertEqual(operation, self.root / ".state" / "source-review-operations" / target.stem)
        self.assertEqual(result["report_file"], target.relative_to(self.root).as_posix())
        self.assertEqual(result["report_sha256"], hashlib.sha256(target.read_bytes()).hexdigest())

    def test_role_verification_uses_role_slip_fields(self):
        self.lines.extend(["and rounded corners are visible.", "SUITABILITY YES"])
        result = self.verify(purpose="role:product")
        self.assertTrue(result["supported"])
        self.assertIn("rounded corners", result["basis"])

    def test_ocr_prompt_omits_the_proposed_text_and_compares_the_verbatim_readback(self):
        self.lines.append("CLAUSE 尺寸  45厘米")
        details = dict(purpose="ocr", statement="Ширина 45 см", region="top label 尺寸 45 厘米",
                       transcription="尺寸 45 厘米")
        verified = self.verify(**details)
        prompt = self.requests[-1][0]
        for proposed in ("45", "尺寸", "Ширина", "A42", "Green device"):
            self.assertNotIn(proposed, prompt)
        self.assertEqual(self.reader_options, {"languages": ("zh-Hans", "en")})
        self.assertTrue(verified["supported"])
        self.assertEqual(verified["transcription"], "尺寸 45厘米")
        self.lines[-1] = "CLAUSE 包装 尺寸 45 厘米"
        self.assertFalse(self.verify(**details)["supported"])
        self.lines[-1] = "CLAUSE 尺寸 54 厘米"
        self.assertFalse(self.verify(**details)["supported"])
        self.lines[-1] = "CLAUSE 尺寸 4 5 厘米"
        self.assertFalse(self.verify(**details)["supported"])
        self.lines[-1] = "CLAUSE UNKNOWN"
        self.assertFalse(self.verify(purpose="ocr", transcription="UNKNOWN")["supported"])

    def test_without_anchor_requires_textually_exact_selected_sku_label(self):
        self.lines.append("LABEL A42")
        confirmed = self.verify(anchor_id=None, sku_label="A42")
        self.assertTrue(confirmed["matched"])
        self.assertNotIn("A42", self.requests[-1][0])
        self.lines[-1] = "LABEL A4Z"
        self.assertFalse(self.verify(anchor_id=None, sku_label="A42")["matched"])
        self.assertFalse(self.verify(anchor_id=None, sku_label="A4Z")["matched"])

    @unittest.skipUnless(platform.system() == "Darwin" and shutil.which("swift"), "Apple Vision unavailable")
    def test_apple_vision_reads_chinese_and_russian_review_slips(self):
        cases = [
            ("尺寸 45 厘米", "/System/Library/Fonts/Hiragino Sans GB.ttc"),
            ("Ширина 45 см", "/System/Library/Fonts/Supplemental/Arial.ttf"),
        ]
        swift = shutil.which("swift")
        from pipeline.source_review import _languages, _parse_slip, normalize_transcription

        for clause, font_file in cases:
            with self.subTest(clause=clause):
                image = Image.new("RGB", (1000, 660), "white")
                draw = ImageDraw.Draw(image)
                font = ImageFont.truetype(font_file, 53)
                slip = ["REF 764290", "SOURCE 243761", *self.lines, "CLAUSE " + clause]
                for row, line in enumerate(slip):
                    draw.text((50, 16 + row * 88), line, fill="black", font=font)
                raster = self.root / "local-slip.png"
                image.save(raster)
                with patch("pipeline.report_ocr.shutil.which", side_effect={"swift": swift}.get):
                    engine, lines = read_report(raster, languages=_languages(clause))
                self.assertEqual(engine, "apple_vision")
                values = _parse_slip(lines, ("764290", "243761"), anchored=True, ocr=True)
                self.assertEqual(normalize_transcription(values["CLAUSE"]), normalize_transcription(clause))

    def test_no_approval_for_packaging_wrong_codes_or_a_missing_basis(self):
        original_lines = self.lines.copy()
        for bad_lines in (["MATCH YES", "OBJECT PACKAGE", "SUPPORT YES", "BASIS Same round metal hinge"],
                          original_lines[:-1], original_lines + ["SOURCE 123456"],
                          original_lines[:-1] + ["BASIS UNKNOWN"],
                          original_lines + ["MATCH NO"]):
            with self.subTest(lines=bad_lines):
                self.lines = bad_lines
                result = self.verify()
                self.assertFalse(result["supported"])
                self.assertNotEqual(result["report_file"], "")

    def test_reused_operation_changes_when_meaningful_inputs_change(self):
        self.verify()
        state_path = self.requests[-1][2]
        self.verify()
        self.assertEqual(self.requests[-1][2], state_path)
        self.verify(statement="Different feature")
        self.assertNotEqual(self.requests[-1][2], state_path)
        with patch.dict(os.environ, {"IMAGE_BASE_URL": "https://alternate.example.com/v1"}):
            self.verify()
        self.assertNotEqual(self.requests[-1][2], state_path)
        Image.new("RGB", (160, 101), "blue").save(self.source)
        self.verify()
        self.assertNotEqual(self.requests[-1][2], state_path)

    def test_unavailable_ocr_and_undelivered_reports_remain_retryable(self):
        from pipeline.image_review import ReviewUnavailable

        with patch("pipeline.source_review.read_report", side_effect=OSError("No local OCR")):
            with self.assertRaisesRegex(ReviewUnavailable, "OCR"):
                self.verify()
        pending_target = self.requests[-1][1]
        self.assertTrue(pending_target.is_file())
        self.assertTrue(self.verify()["supported"])
        self.assertEqual(self.requests[-1][1], pending_target)
        with patch("pipeline.source_review.generate_image", side_effect=RuntimeError("provider token: x")):
            with self.assertRaisesRegex(ReviewUnavailable, "恢复") as caught:
                self.verify()
        self.assertNotIn("token", str(caught.exception))

    def test_delivered_slip_with_no_recognizable_text_is_inconclusive(self):
        from pipeline.report_ocr import BlankReviewSlip

        with patch("pipeline.source_review.read_report", side_effect=BlankReviewSlip):
            result = self.verify()
        self.assertFalse(result["supported"])
        self.assertTrue(result["report_sha256"])
