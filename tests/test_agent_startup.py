import contextlib
import errno
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from pipeline import run


class StartupCLITests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.stack = Path(self.tmp) / "langfuse"
        self.enterContext(patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "1",
                                                   "LANGFUSE_COMPOSE_DIR": str(self.stack)}, clear=True))
        self.errors = self.enterContext(contextlib.redirect_stderr(io.StringIO()))

    def test_disabled_or_cloud_trace_does_not_touch_docker_or_the_local_service(self):
        from pipeline import langfuse_startup
        with patch.object(langfuse_startup, "_ready", side_effect=AssertionError("probed a server")), \
                patch("pipeline.run.review_archive") as review:
            for settings in ({}, {"LANGFUSE_TRACING_ENABLED": "off", "LANGFUSE_BASE_URL": "http://localhost:3000"},
                             {"LANGFUSE_TRACING_ENABLED": "true", "LANGFUSE_BASE_URL": "https://cloud.langfuse.com",
                              "LANGFUSE_PUBLIC_KEY": "public", "LANGFUSE_SECRET_KEY": "secret"}):
                with self.subTest(settings=settings), patch.dict(os.environ, settings):
                    self.assertEqual(run.main(["review", "--out", self.tmp]), 0)
            self.assertEqual(review.call_count, 3)
        self.assertFalse(self.stack.exists())

    def test_remote_tracing_reports_missing_keys_for_an_explicit_environment_flag(self):
        os.environ.update(LANGFUSE_TRACING_ENABLED="true", LANGFUSE_BASE_URL="https://cloud.langfuse.com")
        with patch("pipeline.run.review_archive") as business:
            self.assertEqual(run.main(["review", "--out", self.tmp]), 1)
            business.assert_not_called()
        self.assertIn("LANGFUSE_PUBLIC_KEY", self.errors.getvalue())
        self.assertFalse(self.stack.exists())

    def test_example_configuration_accepts_explicit_trace_as_a_local_cold_start(self):
        from dotenv import dotenv_values
        from pipeline import langfuse_startup
        sample = Path(run.__file__).resolve().parents[1] / ".env.example"
        template = {k: v for k, v in dotenv_values(sample).items() if k.startswith("LANGFUSE_") and v}
        with patch.dict(os.environ, template), patch.object(langfuse_startup, "_ready", side_effect=[False, False, True]), \
                patch.object(langfuse_startup, "_start_compose") as compose, patch("pipeline.run.review_archive"):
            self.assertEqual(run.main(["--trace", "review", "--out", self.tmp]), 0)
            compose.assert_called_once()

    def test_windows_cold_start_contender_waits_for_the_first_launch(self):
        from pipeline import storage
        acquire = Mock(side_effect=[PermissionError(errno.EACCES, "busy"), None, None])
        win = SimpleNamespace(locking=acquire, LK_NBLCK=2, LK_UNLCK=0)
        with patch.object(storage, "os", SimpleNamespace(name="nt")), patch.dict("sys.modules", msvcrt=win), \
                patch("time.sleep", wraps=lambda _: None):
            with storage.locked(Path(self.tmp) / "test.lock", wait=True):
                pass
        self.assertEqual([c.args[1] for c in acquire.call_args_list], [win.LK_NBLCK, win.LK_NBLCK, win.LK_UNLCK])

    def test_no_trace_flag_overrides_dotenv_for_both_run_and_review(self):
        os.environ.update(LANGFUSE_TRACING_ENABLED="true", LANGFUSE_BASE_URL="http://localhost:3000")
        seen = []
        def business(*args, **kwargs):
            seen.append(os.environ["LANGFUSE_TRACING_ENABLED"])
        with patch("pipeline.run.execute", side_effect=business), patch("pipeline.run.review_archive", side_effect=business):
            self.assertEqual(run.main(["run", "--no-trace", "--input", "a", "--sku", "1", "--out", self.tmp]), 0)
            self.assertEqual(run.main(["--no-trace", "review", "--out", self.tmp]), 0)
        self.assertEqual(seen, ["false", "false"])
        self.assertEqual(os.environ["LANGFUSE_TRACING_ENABLED"], "true")
        self.assertFalse(self.stack.exists())

    def test_cold_start_waits_and_uses_the_new_project_before_the_first_agent_call(self):
        from pipeline import langfuse_startup
        seen = []
        def business(*args, **kwargs):
            seen.append((os.environ["LANGFUSE_BASE_URL"], os.environ["LANGFUSE_PUBLIC_KEY"],
                         os.environ["LANGFUSE_SECRET_KEY"]))
        with patch.object(langfuse_startup, "_ready", side_effect=[False, False, True, True]), \
                patch.object(langfuse_startup, "_start_compose") as compose, \
                patch("pipeline.run.review_archive", side_effect=business):
            for _ in range(2):
                self.assertEqual(run.main(["review", "--out", self.tmp, "--trace"]), 0)
        compose.assert_called_once()
        self.assertTrue((self.stack / "compose.yaml").is_file())
        self.assertEqual(seen[0], seen[1])
        self.assertEqual(seen[0][0], "http://127.0.0.1:3000")
        self.assertTrue(seen[0][1].startswith("pk-lf-"))
        self.assertTrue(seen[0][2].startswith("sk-lf-"))
        self.assertNotIn(seen[0][2], self.errors.getvalue())
        self.assertNotIn("LANGFUSE_SECRET_KEY", os.environ)

    def test_failed_start_is_actionable_and_blocks_only_the_traced_invocation(self):
        from pipeline import langfuse_startup
        with patch.object(langfuse_startup, "_ready", return_value=False), \
                patch.object(langfuse_startup, "_start_compose", side_effect=RuntimeError("Docker unavailable")), \
                patch("pipeline.run.review_archive") as review:
            self.assertEqual(run.main(["review", "--out", self.tmp, "--trace"]), 1)
            review.assert_not_called()
            self.assertIn("Docker unavailable", self.errors.getvalue())
            self.assertEqual(run.main(["review", "--out", self.tmp, "--no-trace"]), 0)
            review.assert_called_once()

    def test_an_existing_healthy_instance_works_without_filesystem_or_docker(self):
        from pipeline import langfuse_startup
        os.environ.update(LANGFUSE_PUBLIC_KEY="pk-existing", LANGFUSE_SECRET_KEY="sk-existing",
                          LANGFUSE_BASE_URL="http://localhost:3000")
        with patch.object(langfuse_startup, "_ready", return_value=True), \
                patch.object(langfuse_startup, "_start_compose", side_effect=AssertionError("restarted")), \
                patch("pipeline.run.review_archive") as review:
            self.assertEqual(run.main(["review", "--out", self.tmp]), 0)
            review.assert_called_once()
        self.assertFalse(self.stack.exists())

    def test_local_readiness_requires_a_langfuse_version(self):
        from pipeline import langfuse_startup
        with patch("httpx.Client") as client:
            response = client.return_value.__enter__.return_value.get.return_value
            response.status_code = 200
            response.json.return_value = {"status": "OK"}
            self.assertFalse(langfuse_startup._ready("http://localhost:3000"))
            response.json.return_value["version"] = "4.88.0"
            self.assertTrue(langfuse_startup._ready("http://localhost:3000"))

    def test_compose_restores_the_selected_colima_profile_and_uses_the_stacks_environment(self):
        from pipeline import langfuse_startup
        os.environ.update(DOCKER_CONTEXT="colima-ozon", POSTGRES_PASSWORD="unrelated",
                          LANGFUSE_SECRET_KEY="not-for-compose", COMPOSE_FILE="another-stack.yml")
        responses = [
            (0, "colima-ozon"), (0, "unix:///local/docker.sock"), (1, ""), (0, ""), (0, ""),
        ]
        with patch("sys.platform", "darwin"), patch("subprocess.run", side_effect=[
                subprocess.CompletedProcess([], code, out, "") for code, out in responses
        ]) as launch:
            langfuse_startup._start_compose(self.stack)
        self.assertIn(("colima", "start", "--profile", "ozon"), [c.args[0] for c in launch.call_args_list])
        call = launch.call_args
        self.assertEqual(call.args[0], ("docker", "compose", "up", "-d"))
        self.assertEqual(call.kwargs["cwd"], self.stack)
        self.assertEqual(call.kwargs["env"]["DOCKER_CONTEXT"], "colima-ozon")
        for name in ("POSTGRES_PASSWORD", "LANGFUSE_SECRET_KEY", "COMPOSE_FILE"):
            self.assertNotIn(name, call.kwargs["env"])

    def test_remote_docker_context_cannot_start_a_stack_for_a_local_url(self):
        from pipeline import langfuse_startup
        os.environ["DOCKER_HOST"] = "ssh://remote-docker.example"
        with patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "default", "")) as launch:
            with self.assertRaisesRegex(RuntimeError, "本机 Docker context"):
                langfuse_startup._start_compose(self.stack)
        self.assertEqual([c.args[0] for c in launch.call_args_list], [("docker", "context", "show")])
