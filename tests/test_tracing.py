import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch


class TracingTests(unittest.TestCase):
    def setUp(self):
        from pipeline import tracing
        self.tracing = tracing
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.out = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.root = Path("/private/merchant-sentinel/run")

    def configure(self):
        os.environ.update(LANGFUSE_PUBLIC_KEY="test-public", LANGFUSE_SECRET_KEY="test-secret")

    def test_disabled_partial_credentials_and_missing_sdk_never_initialize_a_client(self):
        for settings in ({}, {"LANGFUSE_PUBLIC_KEY": "test-public"},
                         {"LANGFUSE_PUBLIC_KEY": "a", "LANGFUSE_SECRET_KEY": "b",
                          "LANGFUSE_TRACING_ENABLED": "false"}):
            with self.subTest(keys=list(settings)), patch.dict(os.environ, settings, clear=True), \
                    patch("langfuse.Langfuse", side_effect=AssertionError("SDK initialized")):
                with self.tracing.trace_run("run", self.root) as trace_id:
                    self.assertIsNone(trace_id)
                    with self.tracing.observation("render_card"):
                        self.tracing.annotate(output={"method": "source_photo"})
        self.configure()
        with patch.dict("sys.modules", {"langfuse": None}):
            with self.tracing.trace_run("run", self.root) as trace_id:
                self.assertIsNone(trace_id)
        self.assertNotIn("test-secret", self.out.getvalue())

    def test_client_or_exporter_failure_cannot_replace_graph_result_or_error(self):
        self.configure()
        with patch("langfuse.Langfuse", side_effect=ValueError("private-init-error")):
            with self.tracing.trace_run("run", self.root) as trace_id:
                self.assertIsNone(trace_id)
        client = MagicMock()
        span = client.start_observation.return_value
        span.trace_id = "a" * 32
        span.start_observation.side_effect = RuntimeError("private-span-error")
        span.end.side_effect = client.flush.side_effect = IOError("private-export-error")
        with patch("langfuse.Langfuse", return_value=client):
            with self.assertRaisesRegex(ValueError, "business-error"):
                with self.tracing.trace_run("review", self.root) as trace_id:
                    self.assertEqual(trace_id, "a" * 32)
                    with self.tracing.observation("load_archive"):
                        self.tracing.annotate(output={"status": "pending"})
                        raise ValueError("business-error")
        self.assertNotIn("business-error", str(span.update.call_args_list))
        self.assertNotIn("private-", self.out.getvalue())
        client.flush.assert_called_once()

    def test_sdk_exports_nested_spans_with_duration_archive_key_and_sanitized_exception(self):
        from langfuse import Langfuse
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        from uuid import uuid4

        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        # This test exercises the actual SDK and its attribute serialization without a service.
        client = Langfuse(public_key="pk-test-" + uuid4().hex, secret_key="sk-test",
                          base_url="http://127.0.0.1", span_exporter=exporter, tracer_provider=provider)
        self.addCleanup(client.shutdown)
        self.configure()
        host = provider.get_tracer("embedding-application")
        with patch("langfuse.Langfuse", return_value=client), host.start_as_current_span("host"):
            with self.assertRaisesRegex(RuntimeError, "secret-prompt-sentinel"):
                with self.tracing.trace_run("run", self.root, metadata={"analysis": "model"}) as first:
                    with self.tracing.observation("plan_cards"):
                        with self.tracing.observation("astra.responses", as_type="generation", model="gpt-6.2-astra"):
                            self.tracing.annotate(usage_details={"input": 7, "output": 3})
                        raise RuntimeError("secret-prompt-sentinel")
            with self.tracing.trace_run("review", self.root) as second:
                self.tracing.annotate(output={"status": "pass"})
        self.assertNotEqual(first, second)
        spans = {s.name: s for s in exporter.get_finished_spans()}
        self.assertEqual(set(spans), {"ozon.run", "ozon.review", "plan_cards", "astra.responses"})
        root, review, node, model = (spans[n] for n in ("ozon.run", "ozon.review", "plan_cards", "astra.responses"))
        self.assertIsNone(root.parent)
        self.assertEqual(first, f"{root.context.trace_id:032x}")
        self.assertEqual(node.parent.span_id, root.context.span_id)
        self.assertEqual(model.parent.span_id, node.context.span_id)
        self.assertEqual(model.context.trace_id, root.context.trace_id)
        archive = "langfuse.observation.metadata.archive_id"
        self.assertRegex(json.loads(root.attributes[archive]), r"^[a-f0-9]{32}$")
        self.assertEqual(root.attributes[archive], review.attributes[archive])
        self.assertEqual(node.status.description, "RuntimeError")
        self.assertEqual(json.loads(review.attributes["langfuse.observation.output"]), {"status": "pass"})
        self.assertNotIn("sentinel", repr([(dict(s.attributes), s.events, s.status.description) for s in spans.values()]))
        self.assertTrue(all(s.start_time <= s.end_time for s in spans.values()))

    def test_local_timing_records_hierarchy_without_langfuse_or_sensitive_payload(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "nested" / "timing.jsonl"
            with self.assertRaisesRegex(ValueError, "private-business-error"):
                with self.tracing.trace_run(
                        "run", self.root, timing_path=path,
                        timing_metadata={"sample_id": "wpt-local", "cache_state": "cold", "secret": "discard-me"}):
                    with self.tracing.observation("render_card", metadata={"kind": "hero", "card_number": 1}):
                        with self.tracing.timing_span("nervgate.poll", operation_key="render:hero", attempt=2):
                            self.tracing.annotate(metadata={"http_status": 202, "prompt": "private-prompt"})
                            raise ValueError("private-business-error")
            raw = path.read_text(encoding="utf-8")
            records = [json.loads(line) for line in raw.splitlines()]
            by_name = {record["name"]: record for record in records}
            root = by_name["ozon.run"]
            render = by_name["render_card"]
            poll = by_name["nervgate.poll"]
            self.assertEqual(render["parent_span_id"], root["span_id"])
            self.assertEqual(poll["parent_span_id"], render["span_id"])
            self.assertEqual({record["run_id"] for record in records}, {root["run_id"]})
            self.assertEqual(root["metadata"]["sample_id"], "wpt-local")
            self.assertEqual(root["metadata"]["cache_state"], "cold")
            self.assertNotIn("secret", root["metadata"])
            self.assertEqual(root["error_type"], "ValueError")
            self.assertEqual(poll["attributes"]["http_status"], 202)
            self.assertEqual(poll["attributes"]["operation_key"], "render:hero")
            self.assertNotIn("private-", raw)
            self.assertNotIn("discard-me", raw)
            self.assertTrue(all(record["duration_ms"] >= 0 for record in records))

    def test_local_timing_writer_failure_does_not_replace_business_result(self):
        with tempfile.TemporaryDirectory() as directory:
            # A directory cannot be opened as the JSONL file; timing must degrade to a warning only.
            with self.tracing.trace_run("review", self.root, timing_path=Path(directory)):
                with self.tracing.observation("load_archive"):
                    result = {"status": "pass"}
            self.assertEqual(result, {"status": "pass"})
            self.assertIn("Timing write: IsADirectoryError", self.out.getvalue())
