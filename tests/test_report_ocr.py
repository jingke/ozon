import os
import platform
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from pipeline.render import _font_path
from pipeline.report_ocr import read_report


SLIP = ["CASE 723514", "PRODUCT PASS", "COPY FLAG", "LAYOUT UNSURE",
        "NOTE Product stays red", "END 723514"]


class ReportOCRTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "review slip.png"
        self.path.touch()

    def test_tesseract_returns_nonblank_lines_and_omits_credentials(self):
        def local_tool(args, **kwargs):
            self.assertEqual(args, ["/local/tesseract", str(self.path.resolve()), "stdout",
                                    "-l", "eng", "--psm", "6"])
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            self.assertGreater(kwargs["timeout"], 0)
            self.assertNotIn("NERVGATE_API_KEY", kwargs["env"])
            return subprocess.CompletedProcess(args, 0, "\n  CASE 723514  \n\nEND 723514\n")

        with patch.dict(os.environ, {"NERVGATE_API_KEY": "secret"}), \
                patch("pipeline.report_ocr.shutil.which", return_value="/local/tesseract"), \
                patch("pipeline.report_ocr.subprocess.run", side_effect=local_tool):
            self.assertEqual(read_report(self.path), ("tesseract", ["CASE 723514", "END 723514"]))

    def test_tesseract_timeout_falls_back_to_apple_vision(self):
        def local_tool(args, **kwargs):
            if args[0] == "/local/tesseract":
                raise subprocess.TimeoutExpired(args, kwargs["timeout"])
            self.assertEqual(args[0], "/local/swift")
            self.assertTrue(Path(args[1]).is_file())
            self.assertEqual(args[2], str(self.path.resolve()))
            return subprocess.CompletedProcess(args, 0, "COPY FLAG\nEND 723514\n")

        paths = {"tesseract": "/local/tesseract", "swift": "/local/swift"}
        with patch("pipeline.report_ocr.platform.system", return_value="Darwin"), \
                patch("pipeline.report_ocr.shutil.which", side_effect=paths.get), \
                patch("pipeline.report_ocr.subprocess.run", side_effect=local_tool):
            self.assertEqual(read_report(self.path), ("apple_vision", ["COPY FLAG", "END 723514"]))

    def test_multilingual_tesseract_requests_language_packs(self):
        def local_tool(args, **kwargs):
            if args[1:] == ["--list-langs"]:
                return subprocess.CompletedProcess(args, 0, "List of available languages (3):\neng\nchi_sim\nrus\n")
            self.assertEqual(args[args.index("-l") + 1], "eng+chi_sim+rus")
            return subprocess.CompletedProcess(args, 0, "TEXT 尺寸 ширина\n")

        with patch("pipeline.report_ocr.shutil.which", return_value="/local/tesseract"), \
                patch("pipeline.report_ocr.subprocess.run", side_effect=local_tool):
            self.assertEqual(read_report(self.path, languages=("en", "zh-Hans", "ru")),
                             ("tesseract", ["TEXT 尺寸 ширина"]))

    def test_missing_tesseract_language_uses_apple_vision(self):
        def local_tool(args, **kwargs):
            if args[1:] == ["--list-langs"]:
                return subprocess.CompletedProcess(args, 0, "List of available languages (1):\neng\n")
            if args[0] == "/local/tesseract":
                return subprocess.CompletedProcess(args, 0, "garbled from English-only OCR\n")
            return subprocess.CompletedProcess(args, 0, "CLAUSE 尺寸\n")

        paths = {"tesseract": "/local/tesseract", "swift": "/local/swift"}
        with patch("pipeline.report_ocr.platform.system", return_value="Darwin"), \
                patch("pipeline.report_ocr.shutil.which", side_effect=paths.get), \
                patch("pipeline.report_ocr.subprocess.run", side_effect=local_tool):
            self.assertEqual(read_report(self.path, languages=("zh-Hans", "en")),
                             ("apple_vision", ["CLAUSE 尺寸"]))

    def test_unavailable_engines_include_an_install_hint(self):
        with patch("pipeline.report_ocr.platform.system", return_value="Linux"), \
                patch("pipeline.report_ocr.shutil.which", return_value=None):
            with self.assertRaisesRegex(OSError, r"(?i)install tesseract.*English"):
                read_report(self.path)

    def test_ocr_tool_failure_fails_closed(self):
        outcomes = [OSError("internal diagnostics"), subprocess.CalledProcessError(1, ["tesseract"])]
        for outcome in outcomes:
            with self.subTest(outcome=outcome), \
                    patch("pipeline.report_ocr.platform.system", return_value="Linux"), \
                    patch("pipeline.report_ocr.shutil.which", return_value="/local/tesseract"), \
                    patch("pipeline.report_ocr.subprocess.run", side_effect=[outcome]):
                with self.assertRaisesRegex(OSError, r"(?i)install tesseract.*English") as caught:
                    read_report(self.path)
                self.assertNotIn("internal diagnostics", str(caught.exception))

    def test_installed_engine_reads_printed_slip_in_top_to_bottom_order(self):
        if not shutil.which("tesseract"):
            if platform.system() != "Darwin" or not shutil.which("swift"):
                self.skipTest("no local OCR engine installed")
            if subprocess.run(["xcode-select", "-p"], capture_output=True).returncode:
                self.skipTest("Xcode command line tools are unavailable")
        image = Image.new("RGB", (650, 660), "white")
        draw = ImageDraw.Draw(image)
        font = ImageFont.truetype(_font_path("regular"), size=48)
        for row, line in enumerate(SLIP):
            draw.text((40, 40 + row * 94), line, fill="black", font=font)
        image.save(self.path)
        engine, lines = read_report(self.path)
        self.assertIn(engine, {"tesseract", "apple_vision"})
        self.assertEqual(lines, SLIP)
