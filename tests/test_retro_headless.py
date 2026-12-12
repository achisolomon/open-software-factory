"""RF-14: every headless retro call starts in a fresh private folder, and a planted settings, memory or MCP file in that
folder or a parent stops the start (or the use of the result). The process calls are patched: nothing here starts a model."""

import contextlib
import importlib.util
from importlib.machinery import SourceFileLoader
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "plugin"
PLUGIN = Path("/opt/plugin")
PLANTS = ((".claude", "dir"), ("CLAUDE.md", "file"), ("CLAUDE.local.md", "file"), (".mcp.json", "file"),
          (".git", "file"), (".git", "dir"), ("HEAD", "file"))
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


def assert_paths_absolute(test, argv):
    """Every path-bearing rule in argv is absolute: Read/Edit rules start with `//`, and every path in a Bash rule starts
    with `/`. A relative path in a rule would be read against the working folder, which is the private one."""
    rules = [a for a in argv if re.match(r"(Read|Edit|Bash)\(", a)]
    test.assertTrue(rules)
    for rule in rules:
        name, inner = rule.split("(", 1)
        inner = inner[:-1]
        if name == "Bash":
            for token in (t.strip("\"'") for t in inner.split() if "/" in t):
                test.assertTrue(token.startswith("/"), rule)
        else:
            test.assertTrue(inner.startswith("//"), rule)


def assert_prompt_paths_absolute(test, prompt, given):
    """Every token with a slash starts with one of the paths the builder was given, and each given path is named."""
    given = [str(p) for p in given]
    for token in (t.strip("\"'[]{},.;:") for t in prompt.split() if "/" in t):
        test.assertTrue(any(token.startswith(p) for p in given), token)
    for path in given:
        test.assertIn(path, prompt)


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
                      mock.patch.object(self.daily, "week_row", return_value=None),  # RF-09: no scan is made here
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
        if cmd[0] != "claude":  # RF-02: the launcher's retro-check runs print JSON
            return subprocess.CompletedProcess(cmd, 0, "[]" if cmd[1].endswith("retro-check") else "", "")
        cwd = Path(kw["cwd"])
        self.calls.append({"cwd": cwd, "mode": os.stat(cwd).st_mode & 0o777, "argv": cmd, "env": kw.get("env")})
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

    def test_every_path_rule_in_every_argv_is_absolute(self):
        for kind in KINDS:
            with self.subTest(kind=kind):
                self.calls.clear()
                self.start(kind)
                assert_paths_absolute(self, self.calls[0]["argv"])

    def test_the_path_check_fails_on_a_relative_root(self):
        argv = self.daily.agent_command(Path("plugin"), self.state, self.run_dir, {"project": "/w/alpha", "report_only": False},
                                        "alpha", "p")
        with self.assertRaises(AssertionError):
            assert_paths_absolute(self, argv)

    def test_the_prompts_name_every_file_and_folder_by_absolute_path(self):
        scan = self.base / "scan.json"
        row = {"project": "/w/alpha", "report_only": True}
        agent_paths = (PLUGIN, self.state, self.run_dir, "/w/alpha")
        prompts = ((self.daily.prompt_for(PLUGIN, self.state, self.run_dir, row, "alpha"), agent_paths),
                   (self.daily.prompt_for(PLUGIN, self.state, self.run_dir, {"project": "/w/alpha"}, "alpha"), agent_paths),
                   (self.daily.lead_prompt(PLUGIN, self.meeting), (PLUGIN, self.meeting)),
                   (self.daily.report_only_prompt(PLUGIN, self.meeting, [scan]), (PLUGIN, self.meeting, scan)))
        for prompt, given in prompts:
            assert_prompt_paths_absolute(self, prompt, given)

    def test_the_prompt_check_fails_on_a_relative_path_or_a_bare_folder_token(self):
        given = (PLUGIN, self.meeting)
        for bad in ("runs/day.jsonl", "plugin/", f"{PLUGIN}/x.jsonl runs/day.jsonl"):
            with self.subTest(bad=bad), self.assertRaises(AssertionError):
                assert_prompt_paths_absolute(self, f"Plugin root: {PLUGIN}. Folder: {self.meeting}/. Also {bad}", given)
        with self.assertRaises(AssertionError):  # a given path the prompt never names
            assert_prompt_paths_absolute(self, f"Plugin root: {PLUGIN}.", given)

    def test_every_call_limits_git_to_the_private_folder_and_refuses_bare_repos_by_default(self):
        stray = {"GIT_CONFIG_COUNT": "3", "GIT_CONFIG_KEY_2": "core.sshCommand", "GIT_DIR": "/x", "GIT_WORK_TREE": "/y"}
        with mock.patch.dict(os.environ, stray):
            for kind in KINDS:
                with self.subTest(kind=kind):
                    self.calls.clear()
                    self.start(kind)
                    env = self.calls[0]["env"]
                    self.assertEqual(env["GIT_CEILING_DIRECTORIES"], str(self.parent))
                    self.assertEqual((env["GIT_CONFIG_COUNT"], env["GIT_CONFIG_KEY_0"], env["GIT_CONFIG_VALUE_0"]),
                                     ("1", "safe.bareRepository", "explicit"))
                    self.assertFalse({"GIT_CONFIG_KEY_2", "GIT_DIR", "GIT_WORK_TREE"} & set(env))


class MainEndToEndTests(HeadlessBase):
    """main() with a planted parent: the word run_agent or the meeting returns reaches retro-failed."""

    def setUp(self):
        super().setUp()
        self.project = self.home / "alpha"
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("x")
        for patch in (mock.patch.object(sys, "argv", ["retro-daily"]),
                      mock.patch.object(self.daily, "scan_due", return_value=([{"project": str(self.project)}], None)),
                      mock.patch.object(self.daily, "scan_project", side_effect=self.write_scan),
                      mock.patch.object(self.daily, "store_kpis"), mock.patch.object(self.daily, "run_digest", return_value=None),
                      mock.patch.object(self.daily.subprocess, "run", side_effect=self.fake_run)):
            patch.start()
            self.addCleanup(patch.stop)

    def write_scan(self, root, run_dir, project, slug):
        (run_dir / f"{slug}.json").write_text(json.dumps({"project": project["project"], "dispatches": {"software-developer": {"n": 1}}}))

    def failed(self):
        return (self.state / "retro-failed").read_text()

    def test_the_launcher_derives_one_resolved_absolute_plugin_root_for_every_path(self):
        root = self.daily.plugin_root()
        self.assertEqual(root, ROOT.resolve())
        with mock.patch.object(self.daily, "run_meeting", return_value=None):
            self.assertEqual(self.daily.main(), 0)
        (call,) = self.calls
        self.assertEqual(call["argv"][call["argv"].index("--plugin-dir") + 1], str(root))
        assert_paths_absolute(self, call["argv"])

    def test_a_planted_parent_marks_the_agent_run_failed_in_retro_failed(self):
        plant(self.parent, ".mcp.json")
        self.assertEqual(self.daily.main(), 1)
        self.assertEqual(self.calls, [])
        self.assertIn("cwd-planted alpha\n", self.failed())

    def test_a_file_planted_during_the_agent_call_marks_the_run_failed_in_retro_failed(self):
        self.during = lambda cwd: plant(cwd.parent, "CLAUDE.md")
        self.assertEqual(self.daily.main(), 1)
        self.assertIn("cwd-planted-after alpha\n", self.failed())

    def test_a_planted_parent_marks_the_meeting_failed_in_retro_failed(self):
        run_meeting = self.daily.run_meeting

        def plant_then_meet(*args):
            plant(self.parent, ".mcp.json")
            return run_meeting(*args)

        with mock.patch.object(self.daily, "run_meeting", side_effect=plant_then_meet):
            self.assertEqual(self.daily.main(), 1)
        self.assertEqual(self.failed(), "meeting-failed lead-failed\n")


class HoldMeetingRefusedFolderTests(HeadlessBase):
    def test_a_refused_folder_in_a_role_call_rejects_the_role_and_fails_the_meeting(self):
        mod = mock.MagicMock()
        mod.MEETING_DIR = "meeting"
        mod.prepare.return_value = {"heard": ["architect"]}
        meeting = self.state / "retros" / "2026-12-06" / "meeting"
        (meeting / "inputs").mkdir(parents=True)
        (meeting / "inputs" / "architect.json").write_text("{}")
        plant(self.parent, ".mcp.json")
        settings = dict(self.daily.MEETING_DEFAULTS)
        with mock.patch.object(self.daily.subprocess, "run", side_effect=self.fake_run):
            result = self.daily.hold_meeting(PLUGIN, self.state, "2026-12-06", [], settings, self.log, mod)
        self.assertEqual(self.calls, [])
        mod.reject.assert_called_once_with(meeting, "architect", "error")
        mod.write_status.assert_called_with(meeting, "failed", "lead-failed")
        self.assertEqual(result, ("failed", "lead-failed"))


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

    def test_a_refused_start_returns_the_failure_word(self):
        plant(self.parent, ".mcp.json")
        self.assertEqual(self.start("agent"), "cwd-planted")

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


class OwnMemoryChainTests(HeadlessBase):
    """Claude Code makes an empty .claude/agent-memory/software-factory-<role>/ chain for an agent with `memory: project`."""

    def role_call(self, role="architect"):
        settings = dict(self.daily.MEETING_DEFAULTS)
        argv = self.daily.meeting_agent_command(PLUGIN, self.meeting, "role", "p", settings, role=role)
        with mock.patch.object(self.daily.subprocess, "run", side_effect=self.fake_run):
            return self.daily.call_model(argv, 60, 1000, self.log, role)

    def make_chain(self, cwd, role="architect"):
        chain = cwd / ".claude" / "agent-memory" / f"software-factory-{role}"
        chain.mkdir(parents=True)
        return chain

    def test_the_called_roles_empty_chain_is_removed_and_the_reply_is_kept(self):  # D2: fails before the fix
        self.during = self.make_chain
        self.assertEqual(self.role_call(), (0, "SECRET model text"))
        self.assertEqual(self.log_text(), "")
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_a_file_in_the_memory_folder_still_fails_the_call(self):  # D3
        self.during = lambda cwd: (self.make_chain(cwd) / "notes.md").write_text("x")
        self.assertEqual(self.role_call(), (None, "error"))
        self.assertIn("headless run failed: cwd-planted-after\n", self.log_text())
        self.assertIn("headless planted names: .claude\n", self.log_text())

    def test_a_link_in_place_of_agent_memory_still_fails_the_call(self):  # D3
        def link(cwd):
            (cwd / ".claude").mkdir()
            (self.base / "elsewhere").mkdir(exist_ok=True)
            os.symlink(self.base / "elsewhere", cwd / ".claude" / "agent-memory")
        self.during = link
        self.assertEqual(self.role_call(), (None, "error"))
        self.assertIn("cwd-planted-after", self.log_text())

    def test_a_settings_file_next_to_the_chain_still_fails_the_call(self):  # D3
        def chain_and_settings(cwd):
            self.make_chain(cwd)
            (cwd / ".claude" / "settings.json").write_text("{}")
        self.during = chain_and_settings
        self.assertEqual(self.role_call(), (None, "error"))
        self.assertIn("cwd-planted-after", self.log_text())

    def test_another_roles_chain_still_fails_the_call(self):  # D3
        self.during = lambda cwd: self.make_chain(cwd, "security-engineer")
        self.assertEqual(self.role_call(), (None, "error"))
        self.assertIn("cwd-planted-after", self.log_text())

    def test_the_chain_of_a_call_with_no_role_still_fails_the_call(self):  # D3: the lead call
        self.during = self.make_chain
        self.assertEqual(self.start("lead"), (None, "error"))
        self.assertIn("cwd-planted-after", self.log_text())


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

    def test_a_settings_file_planted_in_the_folder_itself_fails_the_run_as_cwd_not_empty(self):
        self.during = lambda cwd: plant(cwd, ".mcp.json")
        self.assertEqual(self.start("agent"), "cwd-not-empty")  # the leftover wins over cwd-planted-after
        self.assertIn("retro: headless run failed: cwd-not-empty\n", self.log_text())
        (left,) = self.parent.iterdir()
        self.assertEqual([p.name for p in left.iterdir()], [".mcp.json"])

    def test_a_parent_that_is_a_link_is_refused(self):
        real = self.base / "real"
        real.mkdir()
        link = self.base / "link"
        link.symlink_to(real)
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", str(link)):
            self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual(self.calls, [])

    def test_a_parent_that_is_not_an_absolute_existing_folder_of_this_user_is_refused_with_one_stderr_line(self):  # R3-02
        regular_file = self.base / "a-file"
        regular_file.write_text("x")
        refused = {"relative": "parent", "missing": str(self.base / "missing"), "file": str(regular_file)}
        for name, parent in refused.items():
            with self.subTest(parent=name):
                self.calls.clear()
                err = io.StringIO()
                with mock.patch.object(self.overlay, "HEADLESS_PARENT", parent), contextlib.redirect_stderr(err):
                    self.assertEqual(self.start("agent"), "agent-not-started")
                self.assertEqual((self.calls, err.getvalue().count("\n")), ([], 1))
        self.assertFalse((self.base / "missing").exists())  # a refused parent is not made

    def test_a_parent_owned_by_another_user_is_refused(self):  # R3-02
        with mock.patch.object(self.overlay.os, "getuid", return_value=os.getuid() + 1):
            self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual(self.calls, [])

    def test_a_tmpdir_inside_the_state_folder_is_refused_when_no_parent_is_set(self):  # M-1
        inside = self.state / "tmp"
        inside.mkdir()
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", None), mock.patch.dict(os.environ, {"TMPDIR": str(inside)}), \
                mock.patch.object(self.overlay.tempfile, "tempdir", None), mock.patch.object(self.overlay, "darwin_temp", return_value=None):
            self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual((self.calls, list(inside.iterdir())), ([], []))

    def test_a_tmpdir_link_into_the_state_folder_is_refused_when_no_parent_is_set(self):  # M-1
        inside = self.state / "tmp"
        inside.mkdir()
        link = self.base / "tmp-link"
        link.symlink_to(inside)
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", None), mock.patch.dict(os.environ, {"TMPDIR": str(link)}), \
                mock.patch.object(self.overlay.tempfile, "tempdir", None), mock.patch.object(self.overlay, "darwin_temp", return_value=None):
            self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual((self.calls, list(inside.iterdir())), ([], []))

    def test_a_tmpdir_link_or_other_owner_outside_the_state_folder_is_used(self):  # macOS /tmp is a link, Linux /tmp is root's
        link = self.base / "tmp-link"
        link.symlink_to(self.parent)
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", None), mock.patch.dict(os.environ, {"TMPDIR": str(link)}), \
                mock.patch.object(self.overlay.tempfile, "tempdir", None), mock.patch.object(self.overlay, "darwin_temp", return_value=None), \
                mock.patch.object(self.overlay.os, "getuid", return_value=os.getuid() + 1):
            self.start("agent")
        self.assertEqual([c["cwd"].parent for c in self.calls], [self.parent.resolve()])

    def test_a_clean_tmpdir_is_used_when_no_parent_is_set(self):  # M-1
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", None), mock.patch.dict(os.environ, {"TMPDIR": str(self.parent)}), \
                mock.patch.object(self.overlay.tempfile, "tempdir", None), mock.patch.object(self.overlay, "darwin_temp", return_value=None):
            self.start("agent")
        self.assertEqual([c["cwd"].parent for c in self.calls], [self.parent])

    def test_the_macos_user_temp_folder_wins_over_the_session_tmpdir(self):  # release gate S-1: TMPDIR is sandbox-writable
        session_tmp = self.base / "session-tmp"
        session_tmp.mkdir()
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", None), mock.patch.dict(os.environ, {"TMPDIR": str(session_tmp)}), \
                mock.patch.object(self.overlay.tempfile, "tempdir", None), \
                mock.patch.object(self.overlay, "darwin_temp", return_value=str(self.parent)):
            self.start("agent")
        self.assertEqual(([c["cwd"].parent for c in self.calls], list(session_tmp.iterdir())), ([self.parent], []))

    def test_the_real_user_temp_folder_is_a_folder_of_this_user_on_macos_and_none_elsewhere(self):  # release gate R-1
        temp = self.overlay.darwin_temp()  # unmocked: a dead platform call must fail here
        if sys.platform != "darwin":
            self.assertIsNone(temp)
            return
        info = os.lstat(temp.rstrip("/"))
        self.assertEqual((stat.S_ISDIR(info.st_mode), info.st_uid), (True, os.getuid()))
        self.assertNotEqual(os.path.realpath(temp), os.path.realpath(str(self.base)))

    def test_macos_without_a_user_temp_folder_refuses_instead_of_using_tmpdir(self):  # release gate R-1
        with mock.patch.object(self.overlay.sys, "platform", "darwin"), \
                mock.patch.object(self.overlay.os, "confstr", side_effect=ValueError("unknown"), create=True), \
                mock.patch.object(self.overlay, "HEADLESS_PARENT", None), mock.patch.dict(os.environ, {"TMPDIR": str(self.parent)}):
            self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual((self.calls, list(self.parent.iterdir())), ([], []))

    def test_a_macos_user_temp_folder_inside_the_state_folder_is_refused(self):  # release gate S-1
        inside = self.state / "tmp"
        inside.mkdir()
        with mock.patch.object(self.overlay, "HEADLESS_PARENT", None), \
                mock.patch.object(self.overlay, "darwin_temp", return_value=str(inside)):
            self.assertEqual(self.start("agent"), "agent-not-started")
        self.assertEqual((self.calls, list(inside.iterdir())), ([], []))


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

    def test_a_name_that_cannot_be_looked_up_is_reported_fail_closed(self):
        real_lstat = os.lstat

        def deny_memory_file(path, *args, **kw):
            if Path(path).name == "CLAUDE.md":
                raise PermissionError(13, "denied", str(path))
            return real_lstat(path, *args, **kw)

        with mock.patch.object(os, "lstat", side_effect=deny_memory_file):
            self.assertEqual(self.found(), ["CLAUDE.md"])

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


class DigestMailCallTests(unittest.TestCase):
    """RF-14b: the digest's mail call starts in the same private folder, with the same checks and the same switches."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="retro-digest-headless-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.state, self.home, self.parent = self.base / "state", self.base / "home", self.base / "parent"
        for folder in (self.home, self.parent):
            folder.mkdir()
        self.state.mkdir(mode=0o700)
        (self.state / "approvals").mkdir(mode=0o700)
        self.digest = load("retro-digest")
        self.calls, self.during, self.raises, self.stdout = [], None, None, io.StringIO()
        for patch in (mock.patch.dict(os.environ, {"HOME": str(self.home), "SOFTWARE_FACTORY_HOME": str(self.state)}),
                      mock.patch.object(self.digest.overlay, "HEADLESS_PARENT", str(self.parent)),
                      mock.patch.object(self.digest.subprocess, "run", side_effect=self.fake_run),
                      mock.patch("shutil.rmtree", side_effect=AssertionError("rmtree must never run")),
                      mock.patch("sys.stdout", self.stdout)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(lambda: self.assertEqual(self.stdout.getvalue(), ""))

    def fake_run(self, argv, **kw):
        cwd = Path(kw["cwd"])
        self.calls.append({"cwd": cwd, "mode": os.stat(cwd).st_mode & 0o777, "argv": argv})
        if self.during:
            self.during(cwd)
        if self.raises:
            raise self.raises
        run_id = kw["env"]["RETRO_DIGEST_SEND"]
        (self.state / "approvals" / f"digest-send-{run_id}.verdict").write_text("allowed\nsent\n")
        return mock.Mock(returncode=0, stdout="{}")

    def deliver(self):
        return self.digest.deliver("Retro digest", ["one@acme-notes.invalid"], "plain", "<p>page</p>")

    def word(self):
        with self.assertRaises(self.digest.DigestError) as caught:
            self.deliver()
        return str(caught.exception)

    def test_the_call_starts_in_a_private_sf_retro_folder_under_the_parent_that_is_gone_after(self):
        self.deliver()
        (call,) = self.calls
        self.assertTrue(call["cwd"].name.startswith("sf-retro-"))
        self.assertEqual(call["cwd"].parent, self.parent)
        self.assertEqual(call["mode"], 0o700)
        self.assertNotIn(self.state, call["cwd"].parents)
        self.assertFalse(call["cwd"].exists())

    def test_a_planted_file_in_the_parent_stops_the_send_before_the_call(self):
        for name, kind in PLANTS[:4]:
            with self.subTest(name=name):
                plant(self.parent, name, kind)
                self.assertEqual(self.word(), "cwd-planted")
                remove(self.parent / name)
        self.assertEqual(self.calls, [])

    def test_a_file_planted_in_the_parent_during_the_call_fails_the_send(self):
        self.during = lambda cwd: plant(self.parent, ".mcp.json")
        self.assertEqual(self.word(), "cwd-planted-after")
        self.assertEqual(len(self.calls), 1)

    def test_a_timeout_keeps_its_word_and_removes_the_folder(self):
        self.raises = subprocess.TimeoutExpired("claude", 1)
        self.assertEqual(self.word(), "timeout")
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_a_file_left_in_the_folder_keeps_the_folder_and_fails_as_cwd_not_empty(self):
        self.during = lambda cwd: (cwd / "left.txt").write_text("x")
        self.assertEqual(self.word(), "cwd-not-empty")
        (left,) = self.parent.iterdir()
        self.assertEqual([p.name for p in left.iterdir()], ["left.txt"])

    def test_a_folder_that_cannot_be_made_is_not_reported_as_a_missing_claude(self):
        link = self.base / "link"
        link.symlink_to(self.parent)
        with mock.patch.object(self.digest.overlay, "HEADLESS_PARENT", str(link)):
            with self.assertRaises(OSError) as caught:
                self.deliver()
        self.assertNotIsInstance(caught.exception, self.digest.DigestError)
        self.assertEqual(self.calls, [])

    def test_a_file_planted_during_a_call_that_sent_is_flagged_not_failed(self):
        self.during = lambda cwd: plant(self.parent, ".mcp.json")
        with self.assertRaises(self.digest.SentThenFlagged) as caught:
            self.deliver()
        self.assertEqual(str(caught.exception), "cwd-planted-after")

    def test_a_file_left_in_the_folder_after_a_call_that_sent_is_flagged_as_cwd_not_empty(self):
        self.during = lambda cwd: (cwd / "left.txt").write_text("x")
        with self.assertRaises(self.digest.SentThenFlagged) as caught:
            self.deliver()
        self.assertEqual(str(caught.exception), "cwd-not-empty")

    def test_the_settings_switch_is_the_one_the_meeting_calls_use_and_mcp_stays_open(self):
        self.deliver()
        argv = self.calls[0]["argv"]
        daily = load("retro-daily")
        meeting = daily.meeting_agent_command(PLUGIN, Path("/m"), "lead", "p", dict(daily.MEETING_DEFAULTS))
        self.assertEqual(argv[argv.index("--setting-sources") + 1], meeting[meeting.index("--setting-sources") + 1])
        self.assertNotIn("--strict-mcp-config", argv)


if __name__ == "__main__":
    unittest.main()
