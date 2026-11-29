import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from langchain_core.callbacks import BaseCallbackHandler
from langgraph.graph import START

from pipeline import run


SAMPLE = Path(__file__).resolve().parents[1] / "samples/wpt-red"


class NodeTrace(BaseCallbackHandler):
    def __init__(self):
        self.nodes = []

    def on_chain_start(self, serialized, inputs, *, name=None, metadata=None, **kwargs):
        if name and (metadata or {}).get("langgraph_node") == name:
            self.nodes.append(name)


class AgentGraphTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name) / "run"
        self.args = run.parser().parse_args([
            "run", "--input", str(SAMPLE / "input/collector.json"), "--sku", "5101809700294",
            "--evidence", str(SAMPLE / "input/evidence.json"), "--analysis", "evidence",
            "--renderer", "local", "--out", str(self.out),
        ])
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1"}))
        self.enterContext(patch("pipeline.quality.review_card", side_effect=AssertionError("paid submission")))

    def capture_nodes(self):
        trace = NodeTrace()
        self.enterContext(patch.object(run, "AGENT", run.AGENT.with_config(callbacks=[trace])))
        return trace.nodes

    def test_generation_executes_one_graph_step_per_card_and_skips_unrequested_review(self):
        trace = self.capture_nodes()
        manifest = run.execute(self.args)
        self.assertEqual(len(manifest["rendered"]), 6)
        self.assertEqual(trace, [START, "load_product", "plan_cards", "select_photos",
                                 *(["render_card"] * 6), "quality_check", "finish"])
        self.assertEqual(manifest["visual_review_status"], "pending")
        self.assertFalse((self.out / "visual-review.json").exists())

    def test_archive_review_starts_at_archive_and_executes_no_generation_nodes(self):
        run.execute(self.args)
        trace = self.capture_nodes()
        with patch("pipeline.run.review_images", return_value={"status": "review", "pending": []}) as review:
            manifest = run.review_archive(self.out)
        self.assertEqual(trace, [START, "load_archive", "visual_review", "finish"])
        self.assertTrue(review.call_args.kwargs["request"])
        self.assertEqual(manifest["visual_review_status"], "review")

    def test_failure_on_fourth_card_preserves_first_three_and_reuses_plan(self):
        # Capture durable progress at a graph node boundary, after three published renders.
        original = run.render_card
        def interrupt(card, *args, **kwargs):
            if card["kind"] == "function":
                raise RuntimeError("lost renderer")
            return original(card, *args, **kwargs)

        with patch("pipeline.run.render_card", side_effect=interrupt):
            with self.assertRaisesRegex(RuntimeError, "lost renderer"):
                run.execute(self.args)
        saved = json.loads((self.out / "manifest.json").read_text())
        self.assertEqual(saved["status"], "failed")
        self.assertEqual([item["kind"] for item in saved["rendered"]], ["hero", "detail", "benefit"])
        with patch("pipeline.run.make_plan", side_effect=AssertionError("planned twice")):
            manifest = run.execute(self.args)
        self.assertEqual((len(manifest["rendered"]), manifest["qa_status"]), (6, "passed"))
