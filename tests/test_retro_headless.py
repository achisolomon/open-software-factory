"""RF-14: every headless retro call starts in a fresh private folder, and a planted settings, memory or MCP file in that
folder or a parent stops the start (or the use of the result). The process calls are patched: nothing here starts a model."""

import contextlib
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "plugin"
PLUGIN = Path("/opt/plugin")
PLANTS = ((".claude", "dir"), ("CLAUDE.md", "file"), ("CLAUDE.local.md", "file"), (".mcp.json", "file"))
KINDS = ("agent", "report-only-agent", "role", "lead", "report-only-meeting")


def load(name):
    spec = importlib.util.spec_from_loader(name, SourceFileLoader(name, str(ROOT / "scripts" / name)))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def plant(folder, name, kind="file"):
    target = Path(folder) / name
    if kind == "dir":
        target.mkdir()
    else:
        target.write_text("x")


def remove(target):
    if target.is_dir():
        target.rmdir()
    else:
        target.unlink()


class HeadlessBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="retro-headless-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.state, self.home, self.parent = self.base / "state", self.base / "home", self.base / "parent"
        self.run_dir, self.meeting, self.log = self.base / "run", self.base / "meeting", self.base / "log"
        for folder in (self.state, self.home, self.parent, self.run_dir, self.meeting):
            folder.mkdir()
        self.daily = load("retro-daily")
        self.overlay = self.daily.safe_overlay()
        for patch in (mock.patch.dict(os.environ, {"HOME": str(self.home), "SOFTWARE_FACTORY_HOME": str(self.state)}),
                      mock.patch.object(self.overlay, "HEADLESS_PARENT", str(self.parent)),
                      mock.patch.object(self.daily, "scan_project", return_value=None),
                      mock.patch("shutil.rmtree", side_effect=AssertionError("rmtree must never run"))):
            patch.start()
            self.addCleanup(patch.stop)
        self.calls, self.during, self.raises, self.stdout = [], None, None, io.StringIO()
        stack = contextlib.ExitStack()
        stack.enter_context(contextlib.redirect_stdout(self.stdout))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))  # fail() prints its one line to stderr
        self.addCleanup(self.assert_stdout_empty)  # runs after the redirect is undone
        self.addCleanup(stack.close)

    def assert_stdout_empty(self):
        self.assertEqual(self.stdout.getvalue(), "")

    def fake_run(self, cmd, **kw):
        if cmd[0] != "claude":
            return subprocess.CompletedProcess(cmd, 0, "", "")
        cwd = Path(kw["cwd"])
        self.calls.append({"cwd": cwd, "mode": os.stat(cwd).st_mode & 0o777, "argv": cmd})
        if self.during:
            self.during(cwd)
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(cmd, 0, "SECRET model text", "")

    def start(self, kind):
        """Run one headless call of the given kind. Returns the launcher's own result (a failure word or a tuple)."""
        settings = dict(self.daily.MEETING_DEFAULTS)
        scan = self.base / "scan.json"
        with mock.patch.object(self.daily.subprocess, "run", side_effect=self.fake_run):
            if kind in ("agent", "report-only-agent"):
                row = {"project": "/w/alpha", "report_only": kind == "report-only-agent"}
                return self.daily.run_agent(PLUGIN, self.state, self.run_dir, row, "alpha", self.log)
            argv = {
                "role": lambda: self.daily.meeting_agent_command(PLUGIN, self.meeting, "role", "p", settings, role="architect"),
                "lead": lambda: self.daily.meeting_agent_command(PLUGIN, self.meeting, "lead", "p", settings),
                "report-only-meeting": lambda: self.daily.meeting_agent_command(
                    PLUGIN, self.meeting, "report-only", "p", settings, scans=[scan]),
            }[kind]()
            return self.daily.call_model(argv, 60, 1000, self.log)

    def log_text(self):
        return self.log.read_text() if self.log.exists() else ""


class PrivateFolderTests(HeadlessBase):
    def test_every_kind_of_headless_call_starts_in_a_private_folder_that_is_gone_after(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.calls.clear()
                self.start(kind)
                (call,) = self.calls
                self.assertTrue(call["cwd"].name.startswith("sf-retro-"))
                self.assertEqual(call["cwd"].parent, self.parent)
                self.assertEqual(call["mode"], 0o700)
                self.assertNotIn(self.state, (call["cwd"], *call["cwd"].parents))
                self.assertFalse(call["cwd"].exists())

    def test_a_headless_call_never_starts_in_the_run_or_meeting_folder(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.calls.clear()
                self.start(kind)
                self.assertNotIn(self.calls[0]["cwd"], (self.run_dir, self.meeting))

    def test_every_argv_loads_no_settings_file_and_names_the_plugin_by_absolute_path(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.calls.clear()
                self.start(kind)
                argv = self.calls[0]["argv"]
                self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
                self.assertNotIn("project", argv)
                self.assertTrue(os.path.isabs(argv[argv.index("--plugin-dir") + 1]))

    def test_the_prompts_name_every_file_and_folder_by_absolute_path(self):
        scan = self.base / "scan.json"
        row = {"project": "/w/alpha", "report_only": True}
        prompts = (self.daily.prompt_for(PLUGIN, self.state, self.run_dir, row, "alpha"),
                   self.daily.prompt_for(PLUGIN, self.state, self.run_dir, {"project": "/w/alpha"}, "alpha"),
                   self.daily.lead_prompt(PLUGIN, self.meeting),
                   self.daily.report_only_prompt(PLUGIN, self.meeting, [scan]))
        for prompt in prompts:
            for token in re.findall(r"\S+", prompt):
                if re.search(r"/$|\.(?:json|md)[.,;]?$", token):
                    self.assertTrue(token.startswith("/"), token)


class PlantedStartTests(HeadlessBase):
    def test_a_planted_file_in_the_parent_refuses_the_start_for_every_kind(self):
        for name, kind_of_entry in PLANTS:
            for kind in KINDS:
                with self.subTest(name=name, kind=kind):
                    self.calls.clear()
                    plant(self.parent, name, kind_of_entry)
                    result = self.start(kind)
                    self.assertEqual(self.calls, [])
                    self.assertIn("retro: headless start refused: cwd-planted\n", self.log_text())
                    self.assertIn(result, ("cwd-planted", (None, "error")))
                    remove(self.parent / name)

    def test_a_refused_start_is_a_failure_word_the_launcher_writes_to_retro_failed(self):
        plant(self.parent, ".mcp.json")
        self.assertEqual(self.start("agent"), "cwd-planted")
        self.assertEqual(self.daily.fail(self.state, ["cwd-planted alpha"]), 1)
        self.assertEqual((self.state / "retro-failed").read_text(), "cwd-planted alpha\n")

    def test_a_file_planted_during_the_call_fails_the_run_and_the_output_is_not_used(self):
        self.during = lambda cwd: plant(cwd.parent, ".mcp.json")
        self.assertEqual(self.start("agent"), "cwd-planted-after")
        self.assertIn("retro: headless run failed: cwd-planted-after\n", self.log_text())
        (self.parent / ".mcp.json").unlink()
        self.assertEqual(self.start("lead"), (None, "error"))
        self.assertEqual(self.log_text().count("cwd-planted-after"), 2)

    def test_a_report_only_agent_planted_during_the_call_is_not_scrubbed_or_accepted(self):
        self.during = lambda cwd: plant(cwd.parent, "CLAUDE.md")
        with mock.patch.object(self.daily, "scrub_report") as scrub:
            self.assertEqual(self.start("report-only-agent"), "cwd-planted-after")
        scrub.assert_not_called()

    def test_a_clean_call_returns_its_exit_code_and_text(self):
        self.assertEqual(self.start("lead"), (0, "SECRET model text"))
        self.assertEqual(self.start("agent"), None)
        self.assertEqual(self.log_text(), "")


class CleanupTests(HeadlessBase):
    def test_the_folder_is_gone_after_success(self):
        self.start("agent")
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_a_timeout_removes_the_folder_and_keeps_the_timeout_word(self):
        self.raises = subprocess.TimeoutExpired("claude", 1)
        self.assertEqual(self.start("agent"), "agent-timeout")
        self.assertEqual(self.start("lead"), (None, "timeout"))
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_an_oserror_removes_the_folder_and_keeps_its_word(self):
        self.raises = OSError("boom")
        self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual(self.start("lead"), (None, "error"))
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_a_file_left_in_the_folder_keeps_the_folder_logs_cwd_not_empty_and_fails_the_run(self):
        self.during = lambda cwd: (cwd / "left.txt").write_text("x")
        self.assertEqual(self.start("agent"), "cwd-not-empty")
        self.assertIn("retro: headless run failed: cwd-not-empty\n", self.log_text())
        (left,) = self.parent.iterdir()
        self.assertEqual([p.name for p in left.iterdir()], ["left.txt"])
        self.assertEqual(self.start("role"), (None, "error"))

    def test_a_parent_that_is_a_link_is_refused(self):
        real = self.base / "real"
        real.mkdir()
        link = self.base / "link"
        link.symlink_to(real)
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", str(link)):
            self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual(self.calls, [])


class PlantedFolderTests(unittest.TestCase):
    """overlay.planted(): which names count, which two entries are skipped, and that a link is not followed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="retro-planted-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.home = self.base / "home"
        self.work = self.home / "acme-notes"
        self.work.mkdir(parents=True)
        self.overlay = load("retro-daily").safe_overlay()
        patch = mock.patch.object(self.overlay, "HEADLESS_PARENT", None)
        patch.start()
        self.addCleanup(patch.stop)

    def found(self, folder=None):
        return self.overlay.planted(folder or self.work, self.home)

    def test_a_clean_chain_has_nothing_planted(self):
        self.assertEqual(self.found(), [])

    def test_each_name_is_reported_from_the_folder_and_from_a_parent(self):
        for name, kind in PLANTS:
            for where in (self.work, self.base):
                with self.subTest(name=name, where=where.name):
                    plant(where, name, kind)
                    self.assertEqual(self.found(), [name])
                    remove(where / name)

    def test_the_home_claude_folder_is_ignored(self):
        (self.home / ".claude").mkdir()
        self.assertEqual(self.found(), [])

    def test_home_memory_and_mcp_files_are_still_reported(self):
        for name in ("CLAUDE.md", "CLAUDE.local.md", ".mcp.json"):
            with self.subTest(name=name):
                plant(self.home, name)
                self.assertEqual(self.found(), [name])
                (self.home / name).unlink()

    def test_a_link_named_claude_in_another_ancestor_is_reported_and_not_followed(self):
        (self.base / ".claude").symlink_to(self.base / "nowhere")  # dangling: following it would find nothing
        self.assertEqual(self.found(), [".claude"])

    def test_inside_the_user_claude_folder_only_the_memory_file_is_ignored(self):
        user_dir = self.home / ".claude"
        parent = user_dir / "plugins" / "data" / "headless"
        parent.mkdir(parents=True)
        plant(user_dir, "CLAUDE.md")
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", str(parent)):
            self.assertEqual(self.found(parent), [])
            plant(user_dir, "CLAUDE.local.md")
            self.assertEqual(self.found(parent), ["CLAUDE.local.md"])

    def test_the_user_memory_file_counts_when_the_headless_parent_is_elsewhere(self):
        user_dir = self.home / ".claude"
        (user_dir / "sub").mkdir(parents=True)
        plant(user_dir, "CLAUDE.md")
        self.assertEqual(self.found(user_dir / "sub"), ["CLAUDE.md"])


if __name__ == "__main__":
    unittest.main()
