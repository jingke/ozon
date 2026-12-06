import hashlib
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from pipeline.image_review import pair_codes
from pipeline.quality import check_set, review_images
from pipeline.source_review import _fingerprint


ARCHIVED_MODEL = "GPT-Image-2.5-Flare"

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "samples" / "wpt-red" / "run"
SOURCE_RESULT = ROOT / "samples" / "wpt-red" / "source-check" / "result.json"

# Complete values transcribed from the existing visual-review.json records.
# Do not regenerate these expectations with the production fingerprint algorithm.
VISUAL_FINGERPRINTS = {
    "hero": "f4f68d3cc237abca0bd011d46e7b402551154f44978f19947907a8e4b6ff582f",
    "detail": "dd66390e5e8564e910a46333f1f992f0381c1af7aeae3773fdaecb81ec185bb4",
    "benefit": "1a68f1791d1c9c19716feb5921ef858baf91f4032afeaa35addb23b417e0d45a",
    "function": "98a1a4a7bd447b7c0ce92590a2bd5e4ecd736fe4b074e34c02605836cbb2f888",
    "dimensions": "e551fbcafbb078356b7f19c855b0538572e14f8c4bd3c55d86718e43d15cc23e",
    "scene": "9d81e0a166743f99e57047de3a2ef80e3cf76fd0ca613faea58471298da68d95",
}
SOURCE_FINGERPRINT = "e8c056781f4fef4c3c2cb02c440dc3f56f5859dd5b3f7ffbf56b4c5b2f52a269"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def normalized_verdict(review):
    return {
        "status": review["status"],
        "pending": review["pending"],
        "cards": [
            {
                "kind": card["kind"],
                "fingerprint": card["fingerprint"],
                "decision": card["decision"],
                "model_decision": card["model_decision"],
                "number_check.status": card["number_check"]["status"],
                "checks": card["checks"],
            }
            for card in review["cards"]
        ],
    }


class ArchiveGoldenTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"IMAGE_MODEL": ARCHIVED_MODEL}))

    @classmethod
    def setUpClass(cls):
        cls.product = load_json(RUN / "product.json")
        cls.plan = load_json(RUN / "effective-plan.json")
        cls.manifest = load_json(RUN / "manifest.json")
        cls.qa = load_json(RUN / "qa.json")
        cls.visual_review = load_json(RUN / "visual-review.json")
        cls.source_result = load_json(SOURCE_RESULT)

    def test_source_fingerprint_and_pair_codes_match_archived_values(self):
        self.assertEqual(self.source_result["fingerprint"], SOURCE_FINGERPRINT)
        self.assertEqual(_fingerprint(self.source_result["binding"]), SOURCE_FINGERPRINT)
        self.assertEqual(pair_codes(SOURCE_FINGERPRINT), ("466072", "663615"))
        self.assertEqual(
            self.source_result["photo_codes"],
            {"reference": "466072", "source": "663615"},
        )

    def test_check_set_matches_the_complete_archived_qa(self):
        actual = check_set(self.product, self.plan, RUN, self.manifest["rendered"])
        self.assertEqual(actual, self.qa)

    def test_archived_visual_review_replays_known_fingerprints_and_verdicts(self):
        archived_cards = {card["kind"]: card for card in self.visual_review["cards"]}
        numeric_regions = [
            region
            for card in self.visual_review["cards"]
            for region in card["number_check"]["regions"]
        ]

        def read_visual_slip(path):
            kind, fingerprint = Path(path).stem.split("-", 1)
            self.assertEqual(fingerprint, VISUAL_FINGERPRINTS[kind])
            archived = archived_cards[kind]
            reference, final = pair_codes(fingerprint)
            checks = archived["checks"]
            return archived["reader"], [
                f"REF {reference}",
                f"FINAL {final}",
                f"PRODUCT {checks['product'].upper()}",
                f"COPY {checks['copy'].upper()}",
                f"LAYOUT {checks['layout'].upper()}",
                f"LEFT {archived['reasons'][0].removeprefix('Reference: ')}",
                f"RIGHT {archived['reasons'][1].removeprefix('Final: ')}",
            ]

        def read_numeric_region(path, *, languages):
            self.assertEqual(languages, ("ru", "en"))
            self.assertTrue(numeric_regions, "unexpected numeric OCR call")
            region = numeric_regions.pop(0)
            return region["reader"], region["observed"]

        with patch.dict(os.environ, {"IMAGE_BASE_URL": "https://www.nervgate.com/v1"}), \
                patch("pipeline.quality.review_card", side_effect=AssertionError("provider called")), \
                patch("pipeline.image_review.read_report", side_effect=read_visual_slip), \
                patch("pipeline.caption_ocr.read_report", side_effect=read_numeric_region) as numeric_ocr:
            actual = review_images(
                self.product,
                self.plan,
                RUN,
                self.manifest["rendered"],
                cache_path=None,
                request=False,
            )

        self.assertEqual(numeric_regions, [])
        self.assertEqual(numeric_ocr.call_count, 4)
        self.assertEqual(
            {card["kind"]: card["fingerprint"] for card in actual["cards"]},
            VISUAL_FINGERPRINTS,
        )
        self.assertEqual(normalized_verdict(actual), normalized_verdict(self.visual_review))
        self.assertEqual(actual["status"], "review")
        self.assertEqual(actual["pending"], [])
        decisions = {card["kind"]: card["decision"] for card in actual["cards"]}
        self.assertEqual(decisions["detail"], "review")
        self.assertEqual(
            {kind: decision for kind, decision in decisions.items() if kind != "detail"},
            {kind: "pass" for kind in VISUAL_FINGERPRINTS if kind != "detail"},
        )

    def test_manifest_png_hashes_and_metrics_match_existing_files(self):
        rendered = self.manifest["rendered"]
        self.assertEqual([item["kind"] for item in rendered], list(VISUAL_FINGERPRINTS))
        for item in rendered:
            with self.subTest(kind=item["kind"]):
                path = RUN / item["path"]
                self.assertTrue(path.is_file())
                self.assertRegex(item["sha256"], r"\A[0-9a-f]{64}\Z")
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), item["sha256"])
                self.assertIsInstance(item["metrics"], dict)
                self.assertTrue(item["metrics"])


if __name__ == "__main__":
    unittest.main()
