import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from pipeline.planning import EXTRACT, TEXT_AUDIT, make_plan


class PlanningGoldenTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def product(self, asset_specs, sources):
        assets = []
        for asset_id, role in asset_specs:
            filename = asset_id + ".png"
            Image.new("RGB", (12, 15), "white").save(self.root / filename)
            assets.append({"id": asset_id, "role": role, "path": filename, "source": filename})
        return {
            "offer_id": "12",
            "source_url": "https://detail.1688.com/offer/12.html",
            "title": "黑色折叠桌",
            "sku": {"id": "34", "name": "黑色桌"},
            "selection_reason": "确定性规划测试",
            "assets": assets,
            "sources": sources,
        }

    def test_two_extract_batches_preserve_serial_candidate_and_reconcile_semantics(self):
        sources = [
            {"id": "name", "kind": "text", "text": "黑色折叠桌",
             "fact_kind": "identity", "ru": "Складной стол", "key": "product"},
            {"id": "bad-first", "kind": "text", "text": "一副 55 张"},
            {"id": "alpha", "kind": "text", "text": "折叠后便于收纳"},
            {"id": "reject", "kind": "text", "text": "圆角边缘"},
            {"id": "bad-second", "kind": "text", "text": "宽度 45 厘米"},
            {"id": "beta", "kind": "text", "text": "展开使用，折叠收纳"},
        ]
        product = self.product([
            ("sku", "sku"),
            ("alternate", "product"),
            ("detail-a", "detail"),
            ("detail-b", "detail"),
            ("raw-1", "gallery"),
            ("raw-2", "evidence"),
            ("raw-3", "gallery"),
        ], sources)
        first_extract = {
            "facts": [
                {"source_id": "bad-first", "kind": "quantity", "quote": "一副 55 张",
                 "ru": "56 карт"},
                {"source_id": "alpha", "kind": "benefit", "quote": "折叠后便于收纳",
                 "ru": "Компактное хранение", "key": "storage"},
                {"source_id": "reject", "kind": "detail", "quote": "圆角边缘",
                 "ru": "Острые углы", "key": "edge"},
            ],
            "cards": [
                {"kind": "hero", "asset_id": "sku", "source_ids": ["name"]},
                {"kind": "benefit", "asset_id": "detail-a", "source_ids": ["alpha"]},
            ],
        }
        second_extract = {
            "facts": [
                # Exactly the first-batch signature: global seen must skip it without consuming idx.
                {"source_id": "alpha", "kind": "benefit", "quote": "折叠后便于收纳",
                 "ru": "Компактное хранение", "key": "storage"},
                {"source_id": "bad-second", "kind": "dimensions", "quote": "宽度 45 厘米",
                 "ru": "Ширина 54 см"},
                {"source_id": "beta", "kind": "benefit", "quote": "折叠收纳",
                 "ru": "Компактное хранение", "key": "storage"},
            ],
            "cards": [
                {"kind": "hero", "asset_id": "alternate", "source_ids": ["beta"]},
                {"kind": "benefit", "asset_id": "detail-b", "source_ids": ["beta"]},
            ],
        }
        calls = [
            (EXTRACT, ["sku", "alternate", "detail-a", "detail-b", "raw-1", "raw-2"], None, first_extract),
            (TEXT_AUDIT, [], ["f3", "f4"], {"approved": ["f3"]}),
            (EXTRACT, ["sku", "raw-3"], None, second_extract),
            (TEXT_AUDIT, [], ["f6"], {"approved": ["f6"]}),
        ]

        def fake_model_json(instruction, context, images):
            self.assertTrue(calls, "unexpected planning model call")
            expected_instruction, expected_images, candidate_ids, response = calls.pop(0)
            self.assertEqual(instruction, expected_instruction)
            payload = json.loads(context)
            if instruction == EXTRACT:
                self.assertEqual([row["id"] for row in payload["images_in_order"]], expected_images)
                self.assertEqual([path.name for path in images], [asset_id + ".png" for asset_id in expected_images])
                self.assertEqual([row["id"] for row in payload["sources"]], [row["id"] for row in sources])
            else:
                self.assertEqual(images, [])
                self.assertEqual([row["id"] for row in payload["candidates"]], candidate_ids)
            return response

        with patch("pipeline.planning._model_json", side_effect=fake_model_json), \
                patch("pipeline.planning.verify_source", side_effect=AssertionError("unexpected source review")):
            actual = make_plan(product, self.root)

        self.assertEqual(calls, [])
        expected = {
            "facts": [
                {
                    "id": "f1",
                    "kind": "identity",
                    "ru": "Складной стол",
                    "source_ids": ["name"],
                    "evidence": [
                        {"source_id": "name", "mode": "text", "quote": "黑色折叠桌", "clause": "黑色折叠桌"}
                    ],
                },
                {
                    "id": "f3",
                    "kind": "benefit",
                    "ru": "Компактное хранение",
                    "source_ids": ["alpha", "beta"],
                    "evidence": [
                        {"source_id": "alpha", "mode": "text", "quote": "折叠后便于收纳",
                         "clause": "折叠后便于收纳"},
                        {"source_id": "beta", "mode": "text", "quote": "折叠收纳",
                         "clause": "展开使用，折叠收纳"},
                    ],
                },
            ],
            "cards": [
                {"kind": "hero", "title": "Складной стол", "lines": [],
                 "fact_ids": ["f1"], "asset_id": "alternate"},
                {"kind": "benefit", "title": "Преимущества", "lines": ["Компактное хранение"],
                 "fact_ids": ["f3"], "asset_id": "detail-b"},
            ],
            "omissions": [
                {"kind": "quantity", "reason": "bad-first: numerical claim absent from excerpt"},
                {"kind": "detail", "reason": "reject: failed translation review"},
                {"kind": "dimensions", "reason": "bad-second: numerical claim absent from excerpt"},
                {"kind": "detail", "reason": "Missing confirmed facts or matching selected-SKU photo"},
                {"kind": "function", "reason": "Missing confirmed facts or matching selected-SKU photo"},
                {"kind": "dimensions", "reason": "Missing confirmed facts or matching selected-SKU photo"},
                {"kind": "scene", "reason": "Missing confirmed facts or matching selected-SKU photo"},
            ],
            "asset_roles": {},
        }
        self.assertEqual(actual, expected)

    def test_role_assignment_is_visible_to_the_following_visual_fact(self):
        product = self.product(
            [("sku", "sku"), ("gallery", "gallery")],
            [
                {"id": "name", "kind": "text", "text": "黑色折叠桌",
                 "fact_kind": "identity", "ru": "Складной стол"},
                {"id": "raw", "kind": "image", "text": "local source image", "asset_id": "gallery"},
            ],
        )
        extract = {
            "asset_roles": [
                {"asset_id": "gallery", "role": "detail", "basis": "Matching corner shape"}
            ],
            "facts": [
                {"source_id": "raw", "kind": "detail", "mode": "visual", "quote": "Rounded corners",
                 "ru": "Скруглённые углы", "region": "front edge", "anchor_id": "sku"}
            ],
            "cards": [],
        }
        check = {
            "anchor_id": "sku",
            "sku_label": None,
            "basis": "Fake verified matching corners",
            "matched": True,
            "product": True,
            "supported": True,
        }
        purposes = []

        def fake_source_audit(*args, **kwargs):
            purposes.append(args[6])
            return dict(check)

        with patch("pipeline.planning._model_json", return_value=extract) as model, \
                patch("pipeline.planning._audit_source", side_effect=fake_source_audit):
            plan = make_plan(product, self.root)

        model.assert_called_once()
        self.assertEqual(purposes, ["role:detail", "visual"])
        self.assertEqual(plan["asset_roles"], {
            "gallery": dict(check, role="detail", verified=True, proposed_basis="Matching corner shape")
        })
        self.assertEqual(plan["facts"][1], {
            "id": "f2",
            "kind": "detail",
            "ru": "Скруглённые углы",
            "source_ids": ["raw"],
            "evidence": [{
                "source_id": "raw",
                "mode": "visual",
                "quote": "Rounded corners",
                "asset_id": "gallery",
                "region": "front edge",
                "anchor_id": "sku",
                "sku_label": None,
                "clause": "Rounded corners",
                "verification": check,
            }],
        })
        self.assertEqual(plan["cards"], [
            {"kind": "hero", "title": "Складной стол", "lines": [], "fact_ids": ["f1"], "asset_id": "sku"},
            {"kind": "detail", "title": "Детали конструкции", "lines": ["Скруглённые углы"],
             "fact_ids": ["f2"], "asset_id": "gallery"},
        ])


if __name__ == "__main__":
    unittest.main()
