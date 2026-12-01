import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from dotenv import dotenv_values


class LangfuseStackTests(unittest.TestCase):
    def setUp(self):
        from pipeline import langfuse_stack

        self.stack = langfuse_stack
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory())) / "stack"
        self.url = "http://localhost:3300"

    def prepare(self):
        return self.stack.prepare_stack(self.directory, self.url)

    def test_new_stack_has_private_persistent_keys_and_dashboard_login(self):
        keys = self.prepare()
        env = self.directory / ".env"
        config = dotenv_values(env)
        self.assertEqual(stat.S_IMODE(env.stat().st_mode), 0o600)
        self.assertEqual(keys["LANGFUSE_PUBLIC_KEY"], config["LANGFUSE_INIT_PROJECT_PUBLIC_KEY"])
        self.assertEqual(keys["LANGFUSE_SECRET_KEY"], config["LANGFUSE_INIT_PROJECT_SECRET_KEY"])
        self.assertIn("@", config["LANGFUSE_INIT_USER_EMAIL"])
        self.assertGreaterEqual(len(config["LANGFUSE_INIT_USER_PASSWORD"]), 16)
        self.assertEqual(config["NEXTAUTH_URL"], self.url)
        original = {p.name: p.read_bytes() for p in self.directory.iterdir()}
        self.assertIn("compose.yaml", original)
        self.assertEqual(self.prepare(), keys)
        self.assertEqual(original, {p.name: p.read_bytes() for p in self.directory.iterdir()})

    def test_same_basename_stacks_receive_distinct_persistent_compose_project_names(self):
        names = []
        for parent in ("first", "second"):
            stack = self.directory / parent / "langfuse"
            stack.mkdir(parents=True)
            (stack / ".agent-langfuse.lock").touch()
            self.stack.prepare_stack(stack, self.url)
            name = dotenv_values(stack / ".env").get("COMPOSE_PROJECT_NAME")
            self.assertTrue(name)
            self.assertRegex(name, r"^[a-z0-9][a-z0-9_-]*$")
            (stack / "compose.yaml").unlink()
            self.stack.prepare_stack(stack, self.url)
            self.assertEqual(dotenv_values(stack / ".env")["COMPOSE_PROJECT_NAME"], name)
            names.append(name)
        self.assertNotEqual(*names)

    def test_provisioning_can_resume_after_only_env_has_been_installed(self):
        keys = self.prepare()
        (self.directory / "compose.yaml").unlink()
        content = (self.directory / ".env").read_bytes()
        self.assertEqual(self.prepare(), keys)
        self.assertEqual((self.directory / ".env").read_bytes(), content)
        self.assertTrue((self.directory / "compose.yaml").is_file())

    def test_reuses_complete_sdk_pair_and_replaces_incomplete_pair(self):
        os.environ["LANGFUSE_PUBLIC_KEY"] = "pk-lf-supplied"
        self.assertNotEqual(self.prepare()["LANGFUSE_PUBLIC_KEY"], "pk-lf-supplied")
        self.directory = self.directory.with_name("second")
        os.environ["LANGFUSE_SECRET_KEY"] = "sk-lf-supplied"
        self.assertEqual(self.prepare(), dict(os.environ))

    def test_existing_project_and_overrides_are_preserved_even_without_keys(self):
        self.directory.mkdir()
        files = {"compose.yml": "services: {}\n", "compose.override.yml": "# custom\n"}
        for name, value in files.items():
            (self.directory / name).write_text(value)
        self.assertEqual(self.prepare(), {})
        files[".env"] = "LANGFUSE_INIT_PROJECT_PUBLIC_KEY='pk-test'\n"
        (self.directory / ".env").write_text(files[".env"])
        self.assertEqual(self.prepare(), {})
        files[".env"] += 'LANGFUSE_INIT_PROJECT_SECRET_KEY="sk-test"\n'
        (self.directory / ".env").write_text(files[".env"])
        self.assertEqual(self.prepare(), {"LANGFUSE_PUBLIC_KEY": "pk-test", "LANGFUSE_SECRET_KEY": "sk-test"})
        self.assertEqual(files, {p.name: p.read_text() for p in self.directory.iterdir()})

    def test_unrecognized_env_is_preserved_and_missing_config_is_read_only(self):
        self.assertEqual(self.stack.project_keys(self.directory), {})
        self.assertFalse(self.directory.exists())
        self.directory.mkdir()
        (self.directory / ".env").write_text("CUSTOM=value\n")
        with self.assertRaisesRegex(ValueError, r"\.env"):
            self.prepare()
        self.assertEqual([p.name for p in self.directory.iterdir()], [".env"])
        self.assertEqual((self.directory / ".env").read_text(), "CUSTOM=value\n")

    def test_preserves_orphaned_compose_override(self):
        self.directory.mkdir()
        override = self.directory / "compose.override.yaml"
        override.write_text("services: {}")
        with self.assertRaisesRegex(ValueError, "Compose"):
            self.prepare()
        self.assertEqual(list(self.directory.iterdir()), [override])

    def test_invalid_local_provisioning_urls_create_no_configuration(self):
        for url in ("https://localhost:3000", "http://example.com", "http://user@localhost",
                    "http://localhost:0", "http://localhost/prefix", "http://localhost/?a=1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.stack.prepare_stack(self.directory, url)
        self.assertFalse(self.directory.exists())
