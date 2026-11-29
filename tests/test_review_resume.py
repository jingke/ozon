import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from openai import RateLimitError
from PIL import Image, ImageDraw

from pipeline import run


class ReviewResumeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "output"
        self.enterContext(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}))
        offer = "https://detail.1688.com/offer/123.html"
        raw = {"offerId":"123","sourceUrl":offer,"productName":"红色桌","skuList":[{"name":"红色","_skuId":"1"}]}
        asset_ids = ["base","alt","corner","other-corner"]
        assets = []
        for i, (name, role) in enumerate(zip(asset_ids, ["sku","product","detail","detail"])):
            photo = Image.new("RGB", (100, 120), "white")
            ImageDraw.Draw(photo).rectangle((i*4,15,60,55), fill="red")
            photo.save(self.root / (name + ".png"))
            assets.append({"id":name,"role":role,"file":name+".png","source_url":"https://a.alicdn.com/"+name+".png"})
        raw["images"] = [a["source_url"] for a in assets]
        raw["skuList"][0]["_skuImage"] = assets[0]["source_url"]
        evidence = {"offer_id":"123","sku":"1","assets":assets,"observations":[
            {"id":"name","kind":"text","fact_kind":"identity","text":"桌","ru":"Стол"},
            {"id":"detail","kind":"image","fact_kind":"detail","asset_id":"corner","text":"圆角","ru":"Скруглённые углы"},
            {"id":"fold","kind":"text","fact_kind":"function","text":"桌腿可折叠","ru":"Ножки складываются"}]}
        for name, contents in [("collector",raw),("evidence",evidence)]:
            (self.root / (name + ".json")).write_text(json.dumps(contents))
        self.args = ["run","--input",str(self.root/"collector.json"),"--sku","1","--evidence",str(self.root/"evidence.json"),
                     "--out",str(self.out),"--analysis","evidence","--renderer","nervgate"]
        def cloud(prompt, reference, target, state):
            with Image.open(reference) as im:
                im.save(target)
            return {"status":"delivered"}
        self.enterContext(patch("pipeline.run.generate_image", cloud))

    def execute(self, *extra):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            manifest = run.execute(run.parser().parse_args(self.args + list(extra)))
        return manifest, stdout.getvalue()

    def data(self, name):
        return json.loads((self.out / name).read_text())

    def test_quota_preserves_qa_and_checkpoints_completed_reviews_then_resumes(self):
        self.execute()
        originals = {p.name:p.read_bytes() for p in (self.out/"originals").iterdir()}
        good = '{"decision":"review","reasons":["Нужно проверить цвет"]}'
        response = httpx.Response(429,request=httpx.Request("POST","https://example.invalid/"))
        failure = RateLimitError("secret-token-keep-private", response=response, body=None)
        with patch("pipeline.llm.chat", side_effect=[good,failure]):
            manifest, log = self.execute("--visual-review")
        self.assertEqual(manifest["status"],"complete")
        self.assertEqual(manifest["visual_review_status"],"unavailable")
        self.assertTrue(self.data("qa.json")["passed"])
        self.assertIn("429", log)
        self.assertNotIn("secret-token",log + (self.out/"visual-review.json").read_text())
        partial = self.data("visual-review.json")
        self.assertEqual([r["kind"] for r in partial["cards"]],["hero"])
        self.assertEqual(partial["pending"],["detail","function"])
        with patch("pipeline.llm.chat", return_value=good) as service:
            done, _ = self.execute("--visual-review")
            self.assertEqual(service.call_count, 2)
            preserved, _ = self.execute()
            self.assertEqual(service.call_count, 2)
        self.assertEqual((done["visual_review_status"],preserved["visual_review_status"]),("review","review"))
        self.assertEqual(originals,{p.name:p.read_bytes() for p in (self.out/"originals").iterdir()})

    def test_photo_override_keeps_original_plan_raw_and_valid_peer_reviews(self):
        with patch("pipeline.llm.chat",return_value='{"decision":"pass","reasons":["外观一致"]}'):
            first, _ = self.execute("--visual-review")
        function = next(c for c in self.data("effective-plan.json")["cards"] if c["kind"]=="function")
        self.assertEqual(function["title"],"Как это работает")
        original_raw = (self.out/"originals/function.png").read_bytes()
        initial = (self.out/"plan.json").read_bytes()
        base_id = next(r["asset_id"] for r in first["rendered"] if r["kind"]=="function")
        new_id = "base" if base_id=="alt" else "alt"
        corrected, _ = self.execute("--photo-for","function="+new_id)
        self.assertEqual(corrected["visual_review_status"],"pending")
        self.assertEqual(self.data("visual-review.json")["pending"],["function"])
        fn = next(r for r in corrected["rendered"] if r["kind"]=="function")
        self.assertEqual((fn["planned_asset_id"],fn["asset_id"],fn["method"]), (base_id,new_id,"source_photo"))
        self.assertEqual(next(c["asset_id"] for c in self.data("effective-plan.json")["cards"] if c["kind"]=="function"),new_id)
        self.assertEqual((self.out/"plan.json").read_bytes(),initial)
        self.assertEqual((self.out/"originals/function.png").read_bytes(),original_raw)
        with patch("pipeline.llm.chat",return_value='{"decision":"pass","reasons":["俄文清晰"]}') as service:
            self.execute("--photo-for","function="+new_id,"--visual-review")
            self.assertEqual(service.call_count,1)
        self.assertTrue(self.data("qa.json")["passed"])

    def test_purpose_heading_matches_rendered_copy_on_cached_plan(self):
        path = self.root/"evidence.json"
        evidence = json.loads(path.read_text())
        evidence["observations"][2].update(ru="Для пикника",text="用于野餐")
        path.write_text(json.dumps(evidence))
        self.execute()
        immutable = (self.out/"plan.json").read_bytes()
        with patch("pipeline.run.make_plan",side_effect=AssertionError("unnecessary replan")):
            self.execute("--photo-for","function=base")
        effective = next(c for c in self.data("effective-plan.json")["cards"] if c["kind"] == "function")
        self.assertEqual(effective["title"],"Назначение")
        self.assertEqual(next(c["title"] for c in self.data("copy.json") if c["kind"] == "function"),"Назначение")
        self.assertEqual((self.out/"plan.json").read_bytes(),immutable)
        self.assertTrue(self.data("qa.json")["passed"])

    def test_reference_corrections_reject_unsupported_role_and_image_specific_fact(self):
        self.execute()
        for spec in ("hero=corner","detail=other-corner","function=missing"):
            with self.subTest(spec=spec), self.assertRaises(ValueError):
                self.execute("--photo-for",spec)
