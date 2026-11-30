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


class GraphTraceRecorder:
    """In-memory exporter for the explicit observations, including their nesting."""

    def __init__(self):
        from contextvars import ContextVar
        self.current = ContextVar("current_test_observation")
        self.events = []

    @contextlib.contextmanager
    def observation(self, name, **fields):
        parent = self.current.get(None)
        event = dict(name=name, parent=parent["name"] if parent else None, **fields)
        self.events.append(event)
        token = self.current.set(event)
        try:
            yield
        except Exception as exc:
            event["error"] = type(exc).__name__
            raise
        finally:
            self.current.reset(token)

    def trace_run(self, command, root, **fields):
        return self.observation(command, **fields)

    def annotate(self, **fields):
        self.current.get().update(fields)


class GraphObservationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name) / "run"
        self.argv = ["run", "--input", str(SAMPLE / "input/collector.json"), "--sku", "5101809700294",
                     "--evidence", str(SAMPLE / "input/evidence.json"), "--analysis", "evidence",
                     "--renderer", "local", "--out", str(self.out)]
        self.recorder = GraphTraceRecorder()
        self.enterContext(patch.object(run, "tracing", self.recorder, create=True))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(patch("pipeline.quality.review_card", side_effect=AssertionError("paid submission")))

    def test_local_generation_and_archive_retry_have_distinct_rooted_traces(self):
        with patch("dotenv.load_dotenv") as load_env:
            self.assertEqual(run.main(self.argv), 0)
        load_env.assert_called_once()
        events = self.recorder.events
        self.assertEqual([e["name"] for e in events if e["parent"] == "run"],
                         ["load_product", "plan_cards", "select_photos", *["render_card"] * 6, "quality_check", "finish"])
        self.assertEqual(events[0]["metadata"]["sku_id"], "5101809700294")
        self.assertEqual(events[0]["metadata"]["offer_id"], "739997259706")
        self.assertEqual(events[0]["output"]["qa_status"], "passed")
        self.assertEqual(events[0]["output"]["visual_review_status"], "pending")
        self.assertEqual([e["metadata"]["kind"] for e in events if e["name"] == "render_card"],
                         ["hero", "detail", "benefit", "function", "dimensions", "scene"])
        events.clear()
        private = "private receipt text"
        row = dict(kind="hero", decision="review", model_decision="review", readable=False,
                   receipt_issue="malformed_receipt", checks={"copy": "flag", "layout": private, private: "flag"},
                   number_check={"status": "review", "reason": private}, reasons=[private], fingerprint="abc")
        final = dict(kind="hero", decision="pass", model_decision="pass", readable=True, checks={"copy": "pass"},
                     number_check={"status": "pass", "reason": private}, reasons=[private])
        with patch.object(run, "review_images", side_effect=[
                dict(status="review", cards=[row]), dict(status="pass", cards=[final])]):
            run.review_archive(self.out)
        self.assertEqual([e["name"] for e in events if e["parent"] == "review"],
                         ["load_archive", "visual_review", "retry_review", "quality_check", "visual_review", "finish"])
        self.assertEqual(events[0]["output"]["retry_count"], 1)
        self.assertEqual(events[0]["output"]["visual_review_status"], "pass")
        outputs = [e["output"] for e in events if e["name"] == "visual_review"]
        self.assertEqual(outputs[0]["cards"], [dict(kind="hero", decision="review", model_decision="review",
                                                   checks={"copy": "flag"}, number_check={"status": "review"},
                                                   receipt_issue="malformed_receipt")])
        self.assertEqual(outputs[0]["retry_plan"], [dict(kind="hero", action="new_receipt", automatic=True,
                                                        attempts_used=0)])
        self.assertEqual(outputs[1]["cards"][0]["decision"], "pass")
        self.assertNotIn(private, repr(events))
        self.assertNotIn(str(self.out), repr(events))
        self.assertNotIn("WPT", repr(events))

    def test_validation_failure_occurs_inside_command_root(self):
        with self.assertRaises(ValueError):
            run.review_archive(self.out)
        self.assertEqual([(e["name"], e.get("error")) for e in self.recorder.events], [("review", "ValueError")])
