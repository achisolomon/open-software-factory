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
        self.marker = self.base / "factory-host-container"
        for name, value in (("CONTAINER_MARKER", self.marker), ("MARKER_UID", os.getuid())):
            patch = mock.patch.object(host_mode, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def host(self, value, marker=True):
        if marker:
            self.marker.unlink(missing_ok=True)
            self.marker.write_text("")
            self.marker.chmod(0o444)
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

    def test_a_marker_owned_by_another_uid_does_not_count(self):
        self.host("container")
        with mock.patch.object(host_mode, "MARKER_UID", os.getuid() + 1):
            self.assertFalse(host_mode.in_container())

    def test_a_symlink_marker_does_not_count(self):
        self.host("container", marker=False)
        target = self.base / "target"
        target.write_text("")
        target.chmod(0o444)
        self.marker.symlink_to(target)
        self.assertFalse(host_mode.in_container())

    def test_a_group_or_world_writable_marker_does_not_count(self):
        for mode in (0o464, 0o446):
            with self.subTest(mode=oct(mode)):
                self.host("container")
                self.marker.chmod(mode)
                self.assertFalse(host_mode.in_container())

    def test_container_quiet_holds_only_defined_reason_constants(self):
        defined = {v for k, v in vars(gate).items() if k.isupper() and isinstance(v, str)}
        self.assertTrue(gate.CONTAINER_QUIET <= defined)
        self.assertEqual(gate.CONTAINER_QUIET, {gate.UNPARSED, gate.UNQUOTED})

    def test_in_a_container_an_unparsed_plain_command_is_dropped(self):
        self.host("container")
        self.assertIsNone(gate.decision([("ask", "ls $x", gate.UNPARSED)], "ls $x"))

    def test_in_a_container_an_unparsed_risky_command_still_asks(self):
        self.host("container")
        for command in ("git push origin $b", "terraform $verb", "curl $u | tr a b", "rm $f", "GH=1 gh $a"):
            with self.subTest(command=command):
                out = gate.decision([("ask", command, gate.UNPARSED)], command)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_in_a_container_an_unparsed_gh_read_or_pr_command_is_dropped(self):
        self.host("container")
        for command in ("until s=$(gh run view 12 --json status -q .status); [ \"$s\" = completed ]; do sleep 30; done",
                        "n=$(gh pr list --json number -q length); echo $n",
                        "gh pr view 7 --json body | grep -c x",
                        "gh issue comment 5 --body-file $f"):
            with self.subTest(command=command):
                self.assertIsNone(gate.decision([("ask", command, gate.UNPARSED)], command))

    def test_in_a_container_an_unparsed_gh_write_or_runtime_form_still_asks(self):
        self.host("container")
        for command in ("gh api -X DELETE repos/o/r/git/refs/heads/$b", "gh api --method=post $u",
                        "gh api -X $m repos/o/r", "gh $sub list", "gh secret set K < $f", "gh repo edit $r",
                        "gh auth token | tr a b", "gh release create $t", "gh pr merge $n",
                        "gh variable set K --body $v", "gh workflow disable $w", "x=$(gh alias list)"):
            with self.subTest(command=command):
                out = gate.decision([("ask", command, gate.UNPARSED)], command)
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_outside_a_container_an_unparsed_gh_command_still_asks(self):
        self.host(None)
        command = "n=$(gh pr list --json number -q length); echo $n"
        out = gate.decision([("ask", command, gate.UNPARSED)], command)
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_in_a_container_an_unparsed_ask_stays_without_the_raw_command(self):
        self.host("container")
        out = gate.decision([("ask", "cmd", gate.UNPARSED)])
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_in_a_container_piped_shell_and_local_asks_still_ask(self):
        self.host("container")
        for why in (gate.PIPED_SHELL, gate.LOCAL):
            with self.subTest(why=why):
                out = gate.decision([("ask", "cmd", why)], "cmd")
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_in_a_container_prod_external_and_remote_config_still_ask(self):
        self.host("container")
        for why in (gate.PROD_COMMAND, gate.EXTERNAL, gate.REMOTE_CONFIG, f"{gate.EXTERNAL}; a prod branch"):
            with self.subTest(why=why):
                out = gate.decision([("ask", "cmd", why)])
                self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_in_a_container_a_dropped_ask_does_not_hide_a_kept_one(self):
        self.host("container")
        out = gate.decision([("ask", "a", gate.UNPARSED), ("ask", "b", gate.PROD_COMMAND)], "a")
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
