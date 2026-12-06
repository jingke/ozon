import hashlib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from PIL import Image, ImageDraw

from pipeline import localize


def make_reference(path: Path) -> None:
    image = Image.new("RGB", (400, 300), (250, 250, 250))
    brush = ImageDraw.Draw(image)
    brush.rectangle((40, 30, 160, 75), fill=(180, 30, 30))
    image.save(path)


BOX = [0.1, 0.1, 0.3, 0.15]


class RegionTests(unittest.TestCase):
    def test_chinese_and_marketplace_marks_are_targeted(self):
        self.assertTrue(localize.is_chinese("出口案例展示"))
        self.assertTrue(localize._target_text("MADE IN CHINA"))
        self.assertTrue(localize._target_text("厂家直销 1688"))
        self.assertFalse(localize._target_text("Yitai"))

    def test_region_boxes_keep_box_and_text(self):
        boxes = [{"text": "红色", "box": BOX}, {"text": "Yitai", "box": [0.5, 0.5, 0.1, 0.1]}]
        regions = localize._region_boxes(boxes)
        self.assertEqual(len(regions), 1)
        self.assertEqual(regions[0]["zh"], "红色")
        self.assertEqual(regions[0]["action"], "remove")

    def test_read_boxes_parses_tsv(self):
        output = "0.10000\t0.20000\t0.30000\t0.05000\t红色促销\n"
        completed = mock.Mock(stdout=output)
        with mock.patch.object(localize.platform, "system", return_value="Darwin"), \
                mock.patch.object(localize.shutil, "which", return_value="/usr/bin/swift"), \
                mock.patch.object(localize.subprocess, "run", return_value=completed):
            boxes = localize.read_boxes(Path("photo.png"))
        self.assertEqual(boxes, [{"text": "红色促销", "box": [0.1, 0.2, 0.3, 0.05]}])


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.reference = self.root / "reference.png"
        make_reference(self.reference)

    def tearDown(self):
        self.tmp.cleanup()

    def test_remove_covers_region_with_border_fill(self):
        target = self.root / "target.png"
        plan = {"regions": [{"box": BOX, "action": "remove", "ru": ""}]}
        counts = localize.apply_plan(self.reference, plan, target)
        self.assertEqual(counts, {"covered": 1, "translated": 0})
        pixel = Image.open(target).getpixel((100, 50))
        self.assertNotEqual(pixel, (180, 30, 30))

    def test_translate_draws_cyrillic_text(self):
        target = self.root / "target.png"
        plan = {"regions": [{"box": BOX, "action": "translate", "ru": "КРАСНЫЙ ЦВЕТ"}]}
        counts = localize.apply_plan(self.reference, plan, target)
        self.assertEqual(counts, {"covered": 1, "translated": 1})
        region = Image.open(target).crop((40, 30, 161, 76))
        self.assertGreater(len(region.getcolors(maxcolors=10000)), 2)


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.reference = self.root / "reference.png"
        make_reference(self.reference)

    def tearDown(self):
        self.tmp.cleanup()

    def test_language_neutral_photo_is_returned_unchanged(self):
        with mock.patch.object(localize, "read_boxes", return_value=[]):
            target = localize.localize_image(self.reference, root=self.root, kind="hero")
        self.assertEqual(target, self.reference)

    def test_offline_fallback_covers_chinese(self):
        boxes = [{"text": "红色", "box": BOX}]
        with mock.patch.object(localize, "read_boxes", side_effect=[boxes, []]), \
                mock.patch.object(localize, "plan_localization", return_value=None):
            target = localize.localize_image(self.reference, root=self.root, kind="hero", stage="reference")
        self.assertNotEqual(target, self.reference)
        self.assertNotEqual(Image.open(target).getpixel((100, 50)), (180, 30, 30))

    def test_vision_plan_is_applied_and_cached(self):
        boxes = [{"text": "红色促销", "box": BOX}]
        plan = {"regions": [{"box": BOX, "action": "translate", "ru": "КРАСНЫЙ ЦВЕТ"}]}
        with mock.patch.dict(localize.os.environ, {"LOCALIZE_TRANSLATE": "1"}), \
                mock.patch.object(localize, "read_boxes", side_effect=[boxes, []]), \
                mock.patch.object(localize, "plan_localization", return_value=plan) as planner:
            target = localize.localize_image(self.reference, root=self.root, kind="hero", stage="reference")
            self.assertTrue(target.is_file())
            again = localize.localize_image(self.reference, root=self.root, kind="hero", stage="reference")
        self.assertEqual(target, again)
        self.assertEqual(planner.call_count, 1)

    def test_rendered_stage_never_translates(self):
        boxes = [{"text": "红色", "box": BOX}]
        with mock.patch.object(localize, "read_boxes", side_effect=[boxes, []]), \
                mock.patch.object(localize, "plan_localization") as planner:
            localize.localize_image(self.reference, root=self.root, kind="hero", stage="rendered")
        planner.assert_not_called()

    def test_residual_chinese_is_covered_after_plan(self):
        source_boxes = [{"text": "红色促销", "box": BOX}]
        residual = [{"text": "残留", "box": [0.6, 0.6, 0.2, 0.1]}]
        with mock.patch.object(localize, "read_boxes", side_effect=[source_boxes, residual]), \
                mock.patch.object(localize, "plan_localization", return_value=None):
            target = localize.localize_image(self.reference, root=self.root, kind="hero", stage="reference")
        pixel = Image.open(target).getpixel((280, 195))
        self.assertEqual(pixel, (250, 250, 250))


if __name__ == "__main__":
    unittest.main()
