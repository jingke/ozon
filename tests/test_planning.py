import hashlib
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from pipeline.planning import make_plan


def source(id_, fact_kind, text, ru, **extra):
    return dict(id=id_, kind="text", text=text, fact_kind=fact_kind, ru=ru) | extra


class PlanningTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"IMAGE_MODEL": "test-review-model"}))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        assets = []
        for role in ("sku", "detail", "scene", "gallery"):
            filename = role + ".png"
            Image.new("RGB", (12, 15), "black").save(self.root / filename)
            assets.append(dict(id=role, path=filename, role=role, source=filename))
        self.product = dict(
            offer_id="12", source_url="https://detail.1688.com/offer/12.html",
            title="折叠桌", sku={"id": "34", "name": "黑色桌"}, selection_reason="有细节实拍",
            assets=assets,
            sources=[
                source("name", "identity", "折叠桌", "Складной стол"),
                source("finish", "detail", "圆角边缘", "Скруглённые углы", asset_id="detail"),
                source("compact", "benefit", "折叠收纳", "Компактное хранение"),
                source("fold", "function", "桌腿可折叠", "Ножки складываются"),
                source("wide", "dimensions", "桌面宽 45 厘米", "Ширина столешницы 45 см", key="width"),
                source("picnic", "scene", "在草坪野餐", "Для пикника", asset_id="scene"),
            ],
        )

    def plan(self):
        return make_plan(self.product, self.root, mode="evidence")

    def model_plan(self, *responses):
        first = True
        def fake_chat(prompt, *, images, **kwargs):
            self.assertIn("黑色桌", prompt)
            self.assertIn("finish", prompt)
            nonlocal first
            if first:
                self.assertEqual([p.name for p in images], [a["path"] for a in self.product["assets"]])
                first = False
            else:
                self.assertEqual(images, [], "Translation verification must use text-only inputs")
            for path in images:
                with Image.open(path) as im:
                    im.verify()
            return json.dumps(next(outputs), ensure_ascii=False)
        outputs = iter(responses)
        with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}), patch("pipeline.llm.chat", fake_chat):
            return make_plan(self.product, self.root)

    def source_result(self, anchor, source, *, root, sku, anchor_id, asset_id, purpose, statement,
                      region="", transcription="", sku_label=None):
        self.assertEqual(source.resolve(), (root / next(a["path"] for a in self.product["assets"] if a["id"] == asset_id)).resolve())
        self.assertEqual(anchor.resolve(), (root / next(a["path"] for a in self.product["assets"] if a["id"] == (anchor_id or asset_id))).resolve())
        with Image.open(source) as photo:
            photo.verify()
        from pipeline.image_review import review_endpoint
        from pipeline.source_review import PROTOCOL
        def sha(path):
            return hashlib.sha256(path.read_bytes()).hexdigest()
        binding = dict(endpoint=review_endpoint(), model="test-review-model", protocol=PROTOCOL, sku=sku,
                       anchor_id=anchor_id, asset_id=asset_id, purpose=purpose, statement=statement,
                       region=region, transcription=transcription, sku_label=sku_label, anchor=sha(anchor), source=sha(source))
        key = hashlib.sha256(json.dumps(binding, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        path = root / "source-visual-evidence" / (key + ".png")
        path.parent.mkdir(exist_ok=True)
        Image.new("RGB", (100,150), "white").save(path)
        return dict(matched=True, product=True, supported=True, basis="Verified matching table surface",
                    transcription=transcription, sku_label=None if anchor_id else sku_label,
                    model="test-review-model", protocol=PROTOCOL, reader="tesseract", readable=True,
                    binding=binding, report_file=path.relative_to(root).as_posix(), report_sha256=sha(path))

    def test_all_card_copy_traces_to_exact_evidence_and_matching_photo(self):
        plan = self.plan()
        cards = {c["kind"]: c for c in plan["cards"]}
        self.assertEqual(list(cards), ["hero", "detail", "benefit", "function", "dimensions", "scene"])
        self.assertEqual(cards["hero"]["title"], "Складной стол")
        self.assertEqual(cards["scene"]["asset_id"], "scene")
        self.assertEqual(cards["detail"]["asset_id"], "detail")
        self.assertIn("Ширина столешницы 45 см", cards["dimensions"]["lines"])
        facts = {f["id"]: f for f in plan["facts"]}
        sources = {s["id"]: s for s in self.product["sources"]}
        for card in cards.values():
            approved = [facts[i]["ru"] for i in card["fact_ids"]]
            for line in card["lines"]:
                self.assertIn(line, approved)
            for i in card["fact_ids"]:
                self.assertIn(facts[i]["ru"], [sources[s]["ru"] for s in facts[i]["source_ids"]])

    def test_packaging_mass_and_unchecked_units_cannot_supply_dimensions(self):
        for alternative in [
            source("box", "dimensions", "包装宽度 55 厘米", "Ширина 55 см", kind="packaging"),
            source("hidden-box", "dimensions", "包装宽度 55 厘米", "Ширина 55 см"),
            source("net", "dimensions", "净重 2 千克", "Вес 2 кг"),
            source("unit", "dimensions", "桌面宽 45 毫米", "Ширина 45 см"),
            source("added", "dimensions", "桌面宽 45 厘米", "Ширина 450 см"),
        ]:
            with self.subTest(id=alternative["id"]):
                self.product["sources"][4] = alternative
                plan = self.plan()
                self.assertNotIn("dimensions", [c["kind"] for c in plan["cards"]])
                self.assertIn("dimensions", [c["kind"] for c in plan["omissions"]])

    def test_conflicting_dimension_sources_are_both_excluded(self):
        self.product["sources"].append(source("other", "dimensions", "桌宽 46 厘米", "Ширина 46 см", key="width"))
        plan = self.plan()
        self.assertNotIn("dimensions", [f["kind"] for f in plan["facts"]])
        self.assertTrue(any("wide" in x["reason"] and "other" in x["reason"] for x in plan["omissions"]))

    def test_missing_scene_or_detail_asset_never_uses_generic_gallery(self):
        self.product["assets"] = [a for a in self.product["assets"] if a["role"] in {"sku", "gallery"}]
        plan = self.plan()
        self.assertEqual({c["kind"] for c in plan["cards"]}, {"hero", "benefit", "function", "dimensions"})
        self.product["assets"].pop(0)
        with self.assertRaises(ValueError):
            self.plan()

    def test_model_selects_eligible_card_fact_without_rewriting_curated_copy(self):
        self.product["sources"].append(source("smooth", "detail", "平滑边缘", "Гладкие края", asset_id="detail"))
        plan = self.model_plan({
            "facts": [{"source_id": "smooth", "quote": "平滑边缘", "kind": "detail", "ru": "Лучшие края"}],
            "cards": [{"kind": "detail", "asset_id": "detail", "source_ids": ["smooth"]}],
        })
        detail = next(c for c in plan["cards"] if c["kind"] == "detail")
        self.assertEqual(detail["lines"], ["Гладкие края"])

    def test_raw_collector_uses_audited_translations_and_literal_excerpts(self):
        self.product["sources"] = [
            {"id": "name", "kind": "sku", "text": "黑色折叠桌"},
            {"id": "finish", "kind": "text", "text": "桌面宽 45 厘米，圆角边缘"},
        ]
        plan = self.model_plan(
            {"facts": [
                {"source_id": "name", "quote": "折叠桌", "kind": "identity", "ru": "Складной стол"},
                {"source_id": "finish", "quote": "圆角边缘", "kind": "detail", "ru": "Стальные углы"},
                {"source_id": "finish", "quote": "桌面宽 45 厘米", "kind": "dimensions", "ru": "Ширина 45 см"},
                {"source_id": "finish", "quote": "桌面宽 45 厘米", "kind": "dimensions", "ru": "Ширина 450 см"},
                {"source_id": "finish", "quote": "100% 钢", "kind": "material", "ru": "Сталь"},
            ], "cards": []},
            {"approved": ["f1", "f3"]},
        )
        self.assertEqual({f["ru"] for f in plan["facts"]}, {"Складной стол", "Ширина 45 см"})
        self.assertEqual(next(f["source_ids"] for f in plan["facts"] if f["kind"] == "dimensions"), ["finish"])

    def test_reviewed_observations_are_the_copy_source_for_mixed_exports(self):
        self.product["sources"].append({"id": "raw-title", "kind": "text", "text": "黑色折叠桌"})
        plan = self.model_plan({"facts": [
            {"source_id": "raw-title", "quote": "折叠桌", "kind": "identity", "ru": "Стол складной"},
        ], "cards": []})
        self.assertEqual([f["ru"] for f in plan["facts"] if f["kind"] == "identity"], ["Складной стол"])

    def test_dimension_axis_and_value_must_stay_together(self):
        self.product["sources"][4] = source("wide", "dimensions", "长 20 厘米，宽 45 厘米", "Ширина 20 см")
        self.assertNotIn("dimensions", [c["kind"] for c in self.plan()["cards"]])
        self.product["sources"][4]["ru"] = "Ширина 45 см"
        self.assertIn("dimensions", [c["kind"] for c in self.plan()["cards"]])

    def test_appearance_must_match_explicit_sku_color(self):
        self.product["sources"].append(source("color", "appearance", "红色", "Красный цвет"))
        plan = self.plan()
        self.assertNotIn("appearance", [f["kind"] for f in plan["facts"]])
        self.assertTrue(any("color" in x["reason"] for x in plan["omissions"]))

    def test_curated_numeric_specs_do_not_use_an_unbound_unit_from_elsewhere(self):
        self.product["sources"].append(source("load", "benefit", "承重 5 千克，板厚 2 毫米", "Нагрузка 2 кг"))
        self.assertNotIn("Нагрузка 2 кг", [f["ru"] for f in self.plan()["facts"]])

    def test_unavailable_or_external_product_image_fails_before_model(self):
        self.product["assets"][0]["path"] = str(Path(__file__).resolve())
        with self.assertRaises(ValueError):
            self.model_plan({"facts": [], "cards": []})

    def test_partial_review_adds_an_independent_raw_identity(self):
        self.product["sources"] = [self.product["sources"][4], {"id":"finish","kind":"text","text":"黑色折叠桌"}]
        plan = self.model_plan(
            {"cards": [], "facts": [{"source_id":"finish","kind":"identity","ru":"Складной стол","quote":"折叠桌"}]},
            {"approved":["f2"]})
        self.assertEqual({f["kind"] for f in plan["facts"]}, {"identity","dimensions"})

    def test_dimensions_use_enclosing_clause_and_reject_package_excerpt(self):
        self.product["sources"] = [self.product["sources"][0], {"id":"finish","kind":"text",
            "text":"本体长度 45 厘米；包装长度 51 厘米"}]
        plan = self.model_plan({"cards": [], "facts": [
            {"source_id":"finish","kind":"dimensions","ru":"Длина 45 см","quote":"长度 45 厘米"},
            {"source_id":"finish","kind":"dimensions","ru":"Длина 51 см","quote":"长度 51 厘米"},
        ]}, {"approved":["f2"]})
        size = next(f for f in plan["facts"] if f["kind"] == "dimensions")
        self.assertEqual(size["evidence"][0]["clause"], "本体长度 45 厘米")
        self.assertEqual(size["evidence"][0]["quote"], "长度 45 厘米")
        self.assertTrue(any("packaging" in o["reason"] for o in plan["omissions"]))

    def test_gallery_role_and_printed_product_specification_need_independent_image_confirmation(self):
        # The OCR label is rasterized into the evidence photo and absent from source.text.
        photo = Image.new("RGB", (320, 170), "white")
        draw = ImageDraw.Draw(photo)
        draw.rounded_rectangle((45, 60, 285, 95), radius=7, fill="black")
        draw.rectangle((65, 88, 72, 145), fill="black")
        draw.rectangle((255, 88, 262, 145), fill="black")
        photo.save(self.root / "sku.png")
        draw.text((45, 20), "Table width 45 cm", fill="black")
        photo.save(self.root / "detail.png")
        self.product["assets"][1]["role"] = "evidence"
        self.product["assets"][2]["role"] = "gallery"
        self.product["sources"] = [self.product["sources"][0],
            {"id":"finish","kind":"image","text":"evidence image URL","asset_id":"detail"},
            {"id":"lawn","kind":"image","text":"gallery image URL","asset_id":"scene"}]
        roles = [{"asset_id": a, "role": a, "basis": "Matches the selected black table and joints"} for a in ("detail","scene")]
        out = {"asset_roles":roles, "cards":[], "facts":[
            {"source_id":"finish","kind":"dimensions","ru":"Ширина 45 см","mode":"ocr","quote":"Table width 45 cm","region":"top label"},
            {"source_id":"finish","kind":"detail","ru":"Скруглённые углы","mode":"visual","quote":"Rounded corners","region":"front edge"},
            {"source_id":"lawn","kind":"scene","ru":"Для пикника","mode":"visual","quote":"Picnic on lawn","region":"whole setting"}]}
        with patch("pipeline.planning.verify_source", side_effect=self.source_result) as image25:
            plan = self.model_plan(out, {"approved": ["f2"]})
            self.assertCountEqual([call.kwargs["purpose"] for call in image25.call_args_list],
                                  ["role:detail", "role:scene", "ocr", "visual", "visual"])
        self.assertEqual({c["kind"] for c in plan["cards"]}, {"hero","detail","scene","dimensions"})
        self.assertEqual(plan["asset_roles"]["scene"]["anchor_id"], "sku")
        self.assertEqual(plan["asset_roles"]["scene"]["model"], "test-review-model")
        dim = next(f for f in plan["facts"] if f["kind"] == "dimensions")
        self.assertEqual(dim["evidence"][0]["verification"]["model"], "test-review-model")
        self.assertEqual(dim["evidence"][0]["quote"], "Table width 45 cm")
        def mismatch(*args, **kwargs):
            return dict(self.source_result(*args, **kwargs), transcription="Table width 54 cm")
        with patch("pipeline.planning.verify_source", side_effect=mismatch):
            self.assertNotIn("dimensions", [c["kind"] for c in self.model_plan(out)["cards"]])
        with patch("pipeline.planning.verify_source", return_value={"matched":True, "product":False}):
            self.assertEqual([c["kind"] for c in self.model_plan(out)["cards"]], ["hero"])

    def test_raw_cannot_override_reviewed_measurement_with_a_synonymous_key(self):
        self.product["sources"] = [self.product["sources"][0], self.product["sources"][4],
            {"id":"finish","kind":"text","text":"右侧桌宽 48 厘米"}]
        plan = self.model_plan({"cards":[], "facts":[
            {"source_id":"finish","kind":"dimensions","key":"table-width","ru":"Ширина 48 см","quote":"桌宽 48 厘米"}]})
        self.assertEqual([f["ru"] for f in plan["facts"] if f["kind"] == "dimensions"], ["Ширина столешницы 45 см"])

    def test_verified_ocr_sheet_supports_dimensions_without_becoming_a_display_asset(self):
        from pipeline.quality import check_set
        from pipeline.render import render_card

        self.product["assets"][1]["role"] = "evidence"
        self.product["sources"] = [self.product["sources"][0],
            {"id":"finish","kind":"image","text":"supplier sheet","asset_id":"detail"}]
        quote = "尺寸 88×63mm"
        observation = {"source_id":"finish","kind":"dimensions","ru":"Размер — 88 × 63 мм",
                       "mode":"ocr","quote":quote,"region":"body dimensions row",
                       "sku_label":"34","anchor_id":"sku"}
        extract = {"facts":[observation],"asset_roles":[],"cards":[]}
        with patch("pipeline.planning.verify_source", side_effect=self.source_result):
            plan = self.model_plan(extract, {"approved": ["f2"]})
        self.assertEqual([(c["kind"],c["asset_id"]) for c in plan["cards"]], [("hero","sku"),("dimensions","sku")])
        self.assertNotIn("detail", plan["asset_roles"])
        rendered = []
        for card in plan["cards"]:
            path = card["kind"] + "-final.png"
            metrics = render_card(card, self.root/"sku.png", self.root/path)
            rendered.append(dict(path=path, metrics=metrics, kind=card["kind"], asset_id="sku"))
        self.assertTrue(check_set(self.product,plan,self.root,rendered)["passed"])
        verification = plan["facts"][1]["evidence"][0]["verification"]
        self.assertIsNone(verification["sku_label"], "An anchored report did not independently read a variant label")
        report = self.root / verification["report_file"]
        saved = report.read_bytes()
        report.write_bytes(b"changed proof")
        self.assertFalse(check_set(self.product,plan,self.root,rendered)["passed"])
        report.write_bytes(saved)
        source = self.root / "detail.png"
        saved = source.read_bytes()
        Image.new("RGB",(12,15),"red").save(source)
        self.assertFalse(check_set(self.product,plan,self.root,rendered)["passed"])
        source.write_bytes(saved)
        verification["model"] = "kimi"
        self.assertFalse(check_set(self.product,plan,self.root,rendered)["passed"])
        verification["model"] = "test-review-model"
        verification.update(anchor_id="unknown",sku_label="other variant")
        self.assertFalse(check_set(self.product,plan,self.root,rendered)["passed"])
        for change in ({"matched":False}, {"product":False}, {"supported":False}, {"basis":""}, {"model":"k3"}):
            with self.subTest(change=change), patch("pipeline.planning.verify_source",
                    side_effect=lambda *a, **k: dict(self.source_result(*a, **k), **change)):
                self.assertEqual([c["kind"] for c in self.model_plan(extract)["cards"]], ["hero"])

    def test_literal_ocr_comparison_normalizes_only_whitespace_around_han(self):
        from pipeline.quality import check_set
        from pipeline.render import render_card
        self.product["sources"] = [self.product["sources"][0],
            {"id":"finish", "kind":"image", "text":"supplier photo", "asset_id":"detail"}]
        extract = {"cards":[], "facts":[{"source_id":"finish", "kind":"dimensions",
                   "mode":"ocr", "region":"label", "quote":"尺寸 45 厘米", "ru":"Размер 45 см"}]}
        def verify(*args, **kwargs):
            return dict(self.source_result(*args, **kwargs), transcription="尺寸45厘米")
        with patch("pipeline.planning.verify_source", side_effect=verify):
            plan = self.model_plan(extract, {"approved":["f2"]})
        self.assertIn("dimensions", [c["kind"] for c in plan["cards"]])
        rendered = []
        for card in plan["cards"]:
            target = card["kind"] + "-final.png"
            metrics = render_card(card, self.root/"sku.png", self.root/target)
            rendered.append(dict(path=target, metrics=metrics, kind=card["kind"], asset_id=card["asset_id"]))
        self.assertTrue(check_set(self.product, plan, self.root, rendered)["passed"])

    def test_undelivered_source_report_propagates_to_the_caller_for_resume(self):
        from pipeline.image_review import ReviewUnavailable
        self.product["sources"] = [self.product["sources"][0],
            {"id":"finish", "kind":"image", "text":"supplier photo", "asset_id":"detail"}]
        out = {"facts":[], "cards":[], "asset_roles":[{"asset_id":"gallery","role":"detail","basis":"Corner"}]}
        with patch("pipeline.planning.verify_source", side_effect=ReviewUnavailable("retry current operation")):
            with self.assertRaises(ReviewUnavailable):
                self.model_plan(out)

    def test_correct_ocr_omitted_if_text_only_audit_rejects_russian_translation(self):
        self.product["sources"] = [self.product["sources"][0],
            {"id":"finish", "kind":"image", "text":"supplier photo", "asset_id":"detail"}]
        extracted = {"cards":[], "facts":[{"source_id":"finish", "kind":"dimensions",
                     "mode":"ocr", "region":"caption", "quote":"Depth 45 cm", "ru":"Ширина 45 см"}]}
        with patch("pipeline.planning.verify_source", side_effect=self.source_result):
            plan = self.model_plan(extracted, {"approved":[]})
        self.assertEqual([c["kind"] for c in plan["cards"]], ["hero"])

    def test_unanchored_gallery_uses_an_exact_label_and_reuses_identical_role_check(self):
        self.product["assets"] = [self.product["assets"][-1]]
        self.product["sources"] = [self.product["sources"][0],
            {"id":"finish", "kind":"image", "text":"supplier photo", "asset_id":"gallery"}]
        role = {"asset_id":"gallery", "role":"product", "basis":"Entire table", "sku_label":"34"}
        extract = {"cards":[], "facts":[], "asset_roles":[role, role]}
        with patch("pipeline.planning.verify_source", side_effect=self.source_result) as service:
            plan = self.model_plan(extract)
            service.assert_called_once()
            self.assertIsNone(service.call_args.kwargs["anchor_id"])
            self.assertEqual(service.call_args.kwargs["sku_label"], "34")
        self.assertEqual(plan["asset_roles"]["gallery"]["sku_label"], "34")
        role["sku_label"] = "another variant"
        with patch("pipeline.planning.verify_source", side_effect=AssertionError("out-of-scope photo")):
            with self.assertRaisesRegex(ValueError, "Hero requires"):
                self.model_plan(extract)

    def test_supplier_verification_uses_full_original_while_extraction_uses_thumbnail(self):
        original = self.root / "gallery.png"
        Image.new("RGB", (2400, 80), "white").save(original)
        extract = {"facts":[], "cards":[], "asset_roles":[
            {"asset_id":"gallery", "role":"detail", "basis":"Table corner"}]}
        def extract_json(instruction, context, images):
            self.assertNotEqual(images[-1], original)
            with Image.open(images[-1]) as im:
                self.assertEqual(im.width, 1920)
            return extract
        with patch("pipeline.planning._model_json", side_effect=extract_json) as extractor, \
                patch("pipeline.planning.verify_source", side_effect=self.source_result) as service:
            make_plan(self.product, self.root)
            extractor.assert_called_once()
            self.assertEqual(service.call_args.args[1].resolve(), original.resolve())

    def test_many_raw_assets_are_batched_with_anchor_and_oversized_image_is_downsampled(self):
        self.product["assets"] = self.product["assets"][:1]
        for i in range(13):
            name = f"raw-{i}.png"
            Image.new("RGB", (2100, 30), "blue").save(self.root / name)
            self.product["assets"].append(dict(id=f"raw-{i}",role="gallery",path=name,source=name))
        attached = []
        def fake_chat(prompt, *, images, **kw):
            self.assertLessEqual(len(images), 6)
            self.assertEqual(images[0].name, "sku.png")
            for path in images:
                with Image.open(path) as img:
                    self.assertLessEqual(max(img.size), 1920)
            attached.extend(re.findall(r'"id": "(raw-\d+)"', prompt))
            return '{"facts":[],"cards":[]}'
        with patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED":"1"}), patch("pipeline.llm.chat", fake_chat):
            make_plan(self.product, self.root)
        self.assertEqual(set(attached), {f"raw-{i}" for i in range(13)})

    def test_unknown_model_source_is_skipped_but_malformed_plans_are_errors(self):
        # A weaker model can cite an id it invented; the row is dropped and recorded as an omission.
        plan = self.model_plan({"facts": [{"source_id": "unknown"}], "cards": []})
        self.assertTrue(any("unknown source" in o["reason"] for o in plan["omissions"]))
        for response in [{}, {"facts": [], "cards": 2}]:
            with self.subTest(response=response), self.assertRaises(ValueError):
                self.model_plan(response)


if __name__ == "__main__":
    unittest.main()
