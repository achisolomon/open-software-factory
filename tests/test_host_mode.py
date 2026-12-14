"""Container host mode: hooks/host_mode.py and its effect on gate.py, shell_shape.py and retro_session.py."""

import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "plugin"
sys.path.insert(0, str(ROOT / "hooks"))
import gate  # noqa: E402
import host_mode  # noqa: E402
import retro_session  # noqa: E402
import shell_shape  # noqa: E402

DEV = "software-factory:software-developer"


class ContainerModeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="host-mode-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.marker = self.base / "dockerenv"
        marker = mock.patch.object(host_mode, "CONTAINER_MARKER", self.marker)
        marker.start()
        self.addCleanup(marker.stop)

    def host(self, value, marker=True):
        if marker:
            self.marker.write_text("")
        env = {host_mode.HOST_ENV: value} if value is not None else {}
        patched = mock.patch.dict(os.environ, env)
        patched.start()
        self.addCleanup(patched.stop)
        if value is None:
            os.environ.pop(host_mode.HOST_ENV, None)

    def test_container_needs_both_the_env_value_and_the_marker_file(self):
        self.host("container")
        self.assertTrue(host_mode.in_container())

    def test_the_env_value_alone_does_not_count(self):
        self.host("container", marker=False)
        self.assertFalse(host_mode.in_container())

    def test_the_marker_file_alone_does_not_count(self):
        self.host(None)
        self.assertFalse(host_mode.in_container())

    def test_another_env_value_does_not_count(self):
        self.host("laptop")
        self.assertFalse(host_mode.in_container())

    def test_outside_a_container_every_ask_stays(self):
        self.host(None)
        for why in (gate.UNPARSED, gate.PIPED_SHELL, gate.LOCAL, gate.PROD_COMMAND, gate.EXTERNAL, gate.REMOTE_CONFIG):
            with self.subTest(why=why):
                out = gate.decision([("ask", "cmd", why)])
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_in_a_container_unparsed_piped_and_local_asks_are_dropped(self):
        self.host("container")
        for why in (gate.UNPARSED, gate.PIPED_SHELL, gate.LOCAL):
            with self.subTest(why=why):
                self.assertIsNone(gate.decision([("ask", "cmd", why)]))

    def test_in_a_container_prod_external_and_remote_config_still_ask(self):
        self.host("container")
        for why in (gate.PROD_COMMAND, gate.EXTERNAL, gate.REMOTE_CONFIG, f"{gate.EXTERNAL}; a prod branch"):
            with self.subTest(why=why):
                out = gate.decision([("ask", "cmd", why)])
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_in_a_container_a_dropped_ask_does_not_hide_a_kept_one(self):
        self.host("container")
        out = gate.decision([("ask", "a", gate.UNPARSED), ("ask", "b", gate.PROD_COMMAND)])
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("`b`", reason)
        self.assertNotIn("`a`", reason)

    def test_in_a_container_a_deny_is_unchanged(self):
        self.host("container")
        out = gate.decision([("deny", "cat > f", ""), ("ask", "x", gate.UNPARSED)])
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")

    def shape(self, command):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "agent_type": DEV, "agent_id": "a1"}
        with mock.patch.object(shell_shape.sys, "stdin", io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(shell_shape.main(), 0)
        return out.getvalue()

    def test_shell_shape_denies_a_cd_chain_outside_a_container(self):
        self.host(None)
        self.assertIn("deny", self.shape("cd /w/app && git status"))

    def test_shell_shape_is_silent_in_a_container(self):
        self.host("container")
        self.assertEqual(self.shape("cd /w/app && git status"), "")

    def test_the_daily_retro_starts_on_linux_paths_with_a_fake_home(self):
        home = self.base / "home" / "node"
        repo = home / "repos" / "app"
        repo.mkdir(parents=True)
        state = home / ".software-factory"
        state.mkdir()
        (state / "retro-auto").write_text("on\n")
        env = {"HOME": str(home), "SOFTWARE_FACTORY_HOME": str(state)}
        os.environ.pop("RETRO_HEADLESS", None)
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(retro_session.subprocess, "Popen") as popen, \
                mock.patch.object(retro_session.sys, "stdin", io.StringIO(json.dumps({"cwd": str(repo)}))):
            self.assertEqual(retro_session.main(datetime.datetime(2026, 12, 14, 9, 0)), 0)
        self.assertEqual(popen.call_args.args[0][2:], ["--under", str(repo)])


if __name__ == "__main__":
    unittest.main()
