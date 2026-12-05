"""Tests for the approvals ledger hook (approval_ledger.py, RT-008a).

Subprocess-driven like test_approvals_hook.py: a temp SOFTWARE_FACTORY_HOME and HOME, and two temp repos named
acme-web and acme-api whose origin is github.com/acme/web and github.com/acme/api. No network.
"""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "plugin" / "hooks"
SCRIPT = HOOKS / "approval_ledger.py"
sys.path.insert(0, str(HOOKS))

import approval_ledger  # noqa: E402
import approvals  # noqa: E402

DROPPED_ENV = ("CLAUDE_PLUGIN_ROOT", "CLAUDE_PROJECT_DIR", "RETRO_HEADLESS", "GH_REPO", "GH_HOST", "CLOUDSDK_CONFIG",
               "SOFTWARE_FACTORY_HOME")
GIT_IDENTITY = ("-c", "user.email=t@example.com", "-c", "user.name=t")
CLOSE = "gh issue close 12 -R acme/web"
# The hook builds its state path from the account home, not from $HOME or SOFTWARE_FACTORY_HOME, so the test runner
# loads the script and points home_dir() at the temp home (and the managed settings folders at TEST_MANAGED).
RUNNER = ("import importlib.util, os, sys\n"
          "from pathlib import Path\n"
          "spec = importlib.util.spec_from_file_location('approval_ledger', sys.argv[1])\n"
          "module = importlib.util.module_from_spec(spec)\n"
          "spec.loader.exec_module(module)\n"
          "module.home_dir = lambda: Path(sys.argv[2])\n"
          "module.MANAGED_DIRS = [Path(p) for p in os.environ.get('TEST_MANAGED', '').split(os.pathsep) if p]\n"
          "sys.exit(module.main(sys.argv[3:]))\n")


class LedgerCase(unittest.TestCase):
    """A temp HOME, state folder and two repos, plus helpers that run the hook as Claude Code does."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ledger-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(os.path.realpath(self.temp.name))
        self.home = self.base / "home"
        self.state = self.home / ".software-factory"
        (self.home / ".claude").mkdir(parents=True)
        for patcher in (mock.patch.dict(os.environ, {"HOME": str(self.home)}),  # in-process shape() reads settings too
                        mock.patch.object(approval_ledger, "home_dir", return_value=self.home),
                        mock.patch.object(approval_ledger, "MANAGED_DIRS", [])):
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in DROPPED_ENV:  # patch.dict above restores them on cleanup
            os.environ.pop(name, None)
        self.web, self.api = self.make_repo("acme-web", "web"), self.make_repo("acme-api", "api")
        self.env = {**{k: v for k, v in os.environ.items() if k not in DROPPED_ENV}, "HOME": str(self.home),
                    "SOFTWARE_FACTORY_HOME": str(self.state)}
        self.approvals = self.state / "approvals"
        self.user_settings()

    def user_settings(self, guarded=True, **data):
        """Write the user settings file: sandbox on, and by default the denyWrite lines the hook insists on."""
        deny = {"filesystem": {"denyWrite": ["~/.software-factory/approvals"]}} if guarded else {}
        sandbox = {"enabled": True, **deny, **data.pop("sandbox", {})}
        (self.home / ".claude" / "settings.json").write_text(json.dumps({**data, "sandbox": sandbox}))

    def make_repo(self, folder, name):
        repo = self.base / folder
        repo.mkdir()
        for args in (("init", "-q", "-b", "main"), ("remote", "add", "origin", f"https://github.com/acme/{name}.git"),
                     (*GIT_IDENTITY, "commit", "-q", "--allow-empty", "-m", "start")):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        return repo

    def enable(self, **settings):
        self.approvals.mkdir(parents=True, exist_ok=True)
        data = {"enabled": True, "scope": "all", "runner": "user", **settings}
        (self.approvals / "settings.json").write_text(json.dumps(data))

    def payload(self, tool="Bash", tool_input=None, cwd=None, **extra):
        return {"session_id": "s1", "cwd": str(cwd or self.web), "permission_mode": "default", "tool_name": tool,
                "tool_input": tool_input or {}, **extra}

    def bash(self, command, **extra):
        return self.payload("Bash", {"command": command, "description": "T-001: test"}, **extra)

    def run_hook(self, mode, payload, script=SCRIPT, env=None):
        done = subprocess.run([sys.executable, "-c", RUNNER, str(script), str(self.home), mode],
                              input=json.dumps(payload), capture_output=True, text=True, env=env or self.env,
                              timeout=30)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done

    def request(self, payload, **kwargs):
        return self.run_hook("request", payload, **kwargs)

    def approve(self, payload):
        """What a real owner yes looks like: a pass-through request, then the tool ran."""
        self.assertIsNone(self.behavior(self.request(payload)))
        self.run_hook("ran", payload)

    @staticmethod
    def behavior(done):
        if not done.stdout.strip():
            return None
        return json.loads(done.stdout).get("hookSpecificOutput", {}).get("decision", {}).get("behavior")

    def rows(self, event=None):
        path = self.approvals / "ledger.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if event in (None, r["event"])]

    def pending_rows(self):
        return [r for p in (self.approvals / "pending").glob("*.jsonl") for r in map(json.loads, p.read_text().splitlines())] \
            if (self.approvals / "pending").exists() else []

    def seed_approved(self, payload):
        shp = approval_ledger.shape(payload["tool_name"], payload["tool_input"], payload["cwd"], self.env)
        if shp is not None:
            self.approvals.mkdir(parents=True, exist_ok=True)
            row = {"ts": 1.0, "event": "approved", "shape_id": approval_ledger.shape_id(shp), "shape": shp}
            with open(self.approvals / "ledger.jsonl", "a") as handle:
                handle.write(json.dumps(row) + "\n")
        return shp


class SettingsTests(LedgerCase):
    def test_off_absent_or_unreadable_settings_print_nothing_and_write_nothing(self):
        approve = self.bash(CLOSE)
        for label, setup in (("absent", lambda: None), ("disabled", lambda: self.enable(enabled=False)),
                             ("unreadable", lambda: (self.approvals.mkdir(parents=True, exist_ok=True),
                                                     (self.approvals / "settings.json").write_text("{nope")))):
            with self.subTest(label):
                setup()
                self.assertEqual(self.request(approve).stdout, "")
                self.run_hook("ran", approve)
                files = [p.name for p in self.state.rglob("*") if p.is_file()]
                self.assertEqual(files, ["settings.json"] if label != "absent" else [])

    def test_scope_factory_is_silent_outside_a_factory_context(self):
        self.enable(scope="factory")
        self.assertEqual(self.request(self.bash(CLOSE, cwd=self.base)).stdout, "")
        self.assertEqual(self.pending_rows(), [])

    def test_scope_factory_acts_for_a_factory_project_and_a_factory_agent(self):
        self.enable(scope="factory")
        (self.web / "docs" / "factory").mkdir(parents=True)
        (self.web / "docs" / "factory" / "status.md").write_text("# s\n")
        self.assertIn("systemMessage", self.request(self.bash(CLOSE)).stdout)
        agent = self.request(self.bash(CLOSE, cwd=self.base, agent_type="software-factory:software-developer"))
        self.assertIn("systemMessage", agent.stdout)

    def test_runner_names_the_one_copy_that_acts(self):
        plugin_copy = self.base / "plugins" / "cache" / "m" / "software-factory" / "1" / "hooks" / "approval_ledger.py"
        plugin_copy.parent.mkdir(parents=True)
        shutil.copy(SCRIPT, plugin_copy)
        for runner, user_acts in (("user", True), ("plugin", False)):
            with self.subTest(runner):
                self.enable(runner=runner)
                self.assertEqual(bool(self.request(self.bash(CLOSE)).stdout), user_acts)
                self.assertEqual(bool(self.request(self.bash(CLOSE), script=plugin_copy).stdout), not user_acts)


class LedgerFlowTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_one_yes_is_replayed_for_the_same_shape(self):
        self.approve(self.bash(CLOSE))
        self.assertEqual(len(self.rows("approved")), 1)
        again = self.request(self.bash("gh issue close 31 -R acme/web"))
        self.assertEqual(self.behavior(again), "allow")
        self.assertEqual(len(self.rows("auto")), 1)
        self.assertEqual(len(self.rows("approved")), 1)

    def test_a_request_that_never_ran_is_not_an_approval(self):
        self.assertIsNone(self.behavior(self.request(self.bash(CLOSE))))
        self.assertEqual(self.rows("approved"), [])
        self.assertIsNone(self.behavior(self.request(self.bash("gh issue close 31 -R acme/web"))))

    def test_a_pending_row_older_than_an_hour_is_not_matched(self):
        payload = self.bash(CLOSE)
        self.request(payload)
        path = next((self.approvals / "pending").glob("*.jsonl"))
        row = json.loads(path.read_text())
        path.write_text(json.dumps({**row, "ts": row["ts"] - 7200}) + "\n")
        self.run_hook("ran", payload)
        self.assertEqual(self.rows("approved"), [])

    def test_ran_without_a_pending_file_touches_nothing(self):
        self.run_hook("ran", self.bash(CLOSE))
        self.assertFalse((self.approvals / "ledger.jsonl").exists())
        self.assertFalse((self.approvals / "pending").exists())

    def test_a_revoked_shape_is_not_allowed_again(self):
        self.approve(self.bash(CLOSE))
        shape_id = self.rows("approved")[0]["shape_id"]
        with open(self.approvals / "ledger.jsonl", "a") as handle:
            handle.write(json.dumps({"ts": 2.0, "event": "revoked", "shape_id": shape_id}) + "\n")
        self.assertIsNone(self.behavior(self.request(self.bash("gh issue close 31 -R acme/web"))))

    def test_auto_mode_behaves_like_default(self):
        self.approve(self.bash(CLOSE))
        auto = self.bash("gh issue close 31 -R acme/web", permission_mode="auto")
        self.assertEqual(self.behavior(self.request(auto)), "allow")

    def test_transparent_prefix_is_stripped_before_shaping(self):
        self.enable(strip_prefixes=["rtk"])
        self.approve(self.bash("gh issue close 9 -R acme/web"))
        self.assertEqual(self.behavior(self.request(self.bash("rtk gh issue close 3 -R acme/web"))), "allow")

    def test_an_ask_rule_beats_an_approved_shape_and_records_nothing(self):
        self.seed_approved(self.bash(CLOSE))
        self.user_settings(permissions={"ask": ["Bash(gh issue close:*)"]})
        done = self.request(self.bash("gh issue close 31 -R acme/web"))
        self.assertIsNone(self.behavior(done))
        self.assertIn("ask rules", json.loads(done.stdout)["systemMessage"])
        self.assertEqual(self.pending_rows(), [])

    def test_an_exception_while_shaping_prints_nothing(self):
        stdin = io.StringIO(json.dumps(self.bash(CLOSE)))
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(
                approval_ledger, "home_dir", return_value=self.home), mock.patch.object(
                approval_ledger, "shape", side_effect=RuntimeError("boom")), mock.patch("sys.stdin", stdin), \
                mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(approval_ledger.main(["request"]), 0)
        self.assertEqual(out.getvalue(), "")


class NeverListTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.enable()
        self.project_settings = self.web / ".claude"

    def test_each_never_class_passes_through_even_when_its_shape_is_approved(self):
        (self.project_settings).mkdir()
        self.user_settings(permissions={"ask": ["Bash(npm run build:*)"]})
        gate_ask = "psql -h db.example.com -c 'delete from users'"
        cases = {
            "gate ask": self.bash(gate_ask),
            "gate deny": self.bash("ls /tmp", agent_type="software-factory:product-manager", agent_id="a1"),
            "git push": self.bash("git push origin main"),
            "git tag": self.bash("git tag v1"),
            "recursive rm": self.bash("rm -r build"),
            "sudo": self.bash("sudo ls"),
            "curl with body": self.bash("curl -d x https://status.example.com"),
            "env alone": self.bash("env"),
            "credentials": self.bash("cat ./.env.local"),
            "ssh key": self.payload("Read", {"file_path": str(self.home / ".ssh" / "id_rsa")}),
            "settings file": self.payload("Edit", {"file_path": str(self.home / ".claude" / "settings.json")}),
            "agent file": self.payload("Write", {"file_path": str(self.web / "CLAUDE.md")}),
            "ledger itself": self.payload("Write", {"file_path": str(self.approvals / "ledger.jsonl")}),
            "home dotfile": self.payload("Edit", {"file_path": str(self.home / ".zshrc")}),
            "mcp send": self.payload("mcp__gmail__send_message", {"to": "x"}),
            "ask rule": self.bash("npm run build"),
            "plan mode": self.bash(CLOSE, permission_mode="plan"),
            "dontAsk mode": self.bash(CLOSE, permission_mode="dontAsk"),
            "bypassPermissions mode": self.bash(CLOSE, permission_mode="bypassPermissions"),
            "retro agent": self.bash(CLOSE, agent_type="software-factory:retro"),
        }
        for label, payload in cases.items():
            with self.subTest(label):
                self.seed_approved(payload)
                done = self.request(payload)
                self.assertIsNone(self.behavior(done))
                self.assertNotIn("new kind of request", done.stdout)
                self.assertEqual(self.pending_rows(), [])
                self.assertEqual(self.rows("auto"), [])

    def test_headless_retro_env_passes_through(self):
        self.seed_approved(self.bash(CLOSE))
        env = {**self.env, "RETRO_HEADLESS": "1"}
        self.assertIsNone(self.behavior(self.request(self.bash(CLOSE), env=env)))
        self.assertEqual(self.rows("auto"), [])

    def test_an_unreadable_settings_file_counts_as_an_ask_rule(self):
        (self.web / ".claude").mkdir()
        (self.web / ".claude" / "settings.local.json").write_text("{broken")
        done = self.request(self.bash(CLOSE))
        self.assertNotIn("new kind of request", done.stdout)
        self.assertEqual(self.pending_rows(), [])

    def test_the_never_list_holds_without_gate_or_approvals_next_to_the_file(self):
        solo = self.base / "solo"
        solo.mkdir()
        shutil.copy(SCRIPT, solo / "approval_ledger.py")
        for command in ("git push origin main", "gh pr merge 5 -R acme/web", "terraform apply"):
            with self.subTest(command):
                self.seed_approved(self.bash(command))
                done = self.request(self.bash(command), script=solo / "approval_ledger.py")
                self.assertNotIn("new kind of request", done.stdout)
                self.assertIn("Risk:", done.stdout)
                self.assertEqual(self.pending_rows(), [])


class SubagentRouteTests(LedgerCase):
    def setUp(self):
        super().setUp()
        self.enable()

    def test_a_factory_subagent_with_no_match_is_denied_with_the_command(self):
        done = self.request(self.bash(CLOSE, agent_type="software-factory:software-developer", agent_id="a1"))
        out = json.loads(done.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "PermissionRequest")
        self.assertEqual(out["decision"]["behavior"], "deny")
        self.assertEqual(out["decision"]["message"], approval_ledger.ROUTE_MESSAGE.format(what=CLOSE))
        self.assertEqual(self.pending_rows(), [])

    def test_a_non_factory_subagent_and_the_main_session_pass_through_with_context(self):
        for extra in ({"agent_type": "Explore", "agent_id": "a2"}, {}):
            with self.subTest(extra):
                done = self.request(self.bash(CLOSE, **extra))
                self.assertIsNone(self.behavior(done))
                message = json.loads(done.stdout)["systemMessage"]
                self.assertIn("Target: acme/web", message)
                self.assertLessEqual(len(message), approval_ledger.MESSAGE_LIMIT)

    def test_a_factory_subagent_with_a_matching_approval_is_allowed(self):
        self.approve(self.bash(CLOSE))
        agent = self.bash("gh issue close 5 -R acme/web", agent_type="software-factory:software-developer", agent_id="a1")
        self.assertEqual(self.behavior(self.request(agent)), "allow")


class ShapeTests(LedgerCase):
    def setUp(self):
        super().setUp()
        (self.web / "package.json").write_text('{"scripts": {"test": "true"}}')
        (self.web / "scripts").mkdir()
        (self.web / "scripts" / "seed.py").write_text("print(1)\n")

    def shape_id(self, tool, tool_input, cwd=None, **kwargs):
        shp = approval_ledger.shape(tool, tool_input, str(cwd or self.web), self.env, **kwargs)
        return None if shp is None else approval_ledger.shape_id(shp)

    def command_id(self, command, cwd=None, sandbox_off=False):
        tool_input = {"command": command, **({"dangerouslyDisableSandbox": True} if sandbox_off else {})}
        return self.shape_id("Bash", tool_input, cwd)

    def test_the_table_examples(self):
        web, api = self.web, self.api
        worktree = self.base / "wt"
        subprocess.run(["git", "-C", str(web), "worktree", "add", "-q", str(worktree), "-b", "t1"], check=True,
                       capture_output=True)
        same = [(CLOSE, "gh issue close 31 -R acme/web"),
                (f"git -C {web} log --oneline -5", f"git -C {worktree} log --oneline -5"),
                (f"npm --prefix {web} run test", f"npm --prefix {web} run test"),
                ("curl -s https://status.example.com/health", "curl -s https://status.example.com/health")]
        different = [(CLOSE, "gh issue close 12 -R acme/api"), (CLOSE, "gh issue close 12 -R acme/web --comment x"),
                     (CLOSE, "gh issue delete 12 -R acme/web"), (CLOSE, "gh pr merge 5 -R acme/web"),
                     (f"git -C {web} log --oneline -5", f"git -C {api} log --oneline -5"),
                     (f"git -C {web} log --oneline -5", f"git -C {web} log"),
                     (f"npm --prefix {web} run test", f"npm --prefix {web} run build"),
                     ("curl -s https://status.example.com/health", "curl -s https://other.example.com/health")]
        for first, second in same:
            with self.subTest(first=first, second=second):
                self.assertIsNotNone(self.command_id(first))
                self.assertEqual(self.command_id(first), self.command_id(second))
        for first, second in different:
            with self.subTest(first=first, second=second):
                self.assertNotEqual(self.command_id(first), self.command_id(second))
        script = f"python3 {web}/scripts/seed.py --dry-run"
        self.assertIsNotNone(self.command_id(script))
        self.assertIsNone(self.command_id(script, sandbox_off=True))  # issue 435: project code outside the sandbox
        self.assertNotEqual(self.command_id(CLOSE, sandbox_off=True), self.command_id(CLOSE))

    def test_file_tool_shapes_use_the_folder_only(self):
        edit = lambda path, tool="Edit": self.shape_id(tool, {"file_path": str(self.web / path)})  # noqa: E731
        self.assertEqual(edit("src/app.ts"), edit("src/util.ts"))
        self.assertNotEqual(edit("src/app.ts"), edit("src/api/x.ts"))
        self.assertNotEqual(edit("src/app.ts"), edit("src/app.ts", "Write"))

    def test_mcp_shapes_split_by_repo(self):
        issue = lambda repo: self.shape_id("mcp__github__issue_write", {"owner": "acme", "repo": repo})  # noqa: E731
        self.assertEqual(issue("web"), issue("web"))
        self.assertNotEqual(issue("web"), issue("api"))

    def test_compound_and_glued_value_commands_have_no_shape(self):
        for command in ("gh issue close 1 -R acme/web && ls", "gh issue close 1 -Racme/web", "echo $(ls)",
                        "gh api -X POST repos/acme/web/issues", "git -c core.x=1 log", "FOO=1 git log",
                        "npm run test -- --bail"):
            with self.subTest(command):
                self.assertIsNone(self.command_id(command))

    def test_gh_api_gets_are_shaped_with_numbers_folded(self):
        self.assertEqual(self.command_id("gh api repos/acme/web/issues/12 -R acme/web"),
                         self.command_id("gh api repos/acme/web/issues/99 -R acme/web"))

    def test_simple_words_agrees_with_the_approvals_predicate(self):
        for command in ("git log --oneline", CLOSE, "gh pr merge 12 --body 'a b'", "cd x && git log", "git log | head",
                        "echo $(ls)", "FOO=1 git status", "sudo ls", "cat < f", "echo hi > f", "ls; ls", "`ls`", "",
                        "gh pr merge 'unclosed", "git log\nls"):
            with self.subTest(command):
                self.assertEqual(approval_ledger.simple_words(command), approvals.single_simple_command(command))


class FixRoundCase(LedgerCase):
    """Helpers for the RT-008 fix round: every case seeds an approval, then shows the request still prompts."""

    def setUp(self):
        super().setUp()
        self.enable()

    def shape_of(self, tool, tool_input, cwd=None):
        return approval_ledger.shape(tool, tool_input, str(cwd or self.web), self.env)

    def sid(self, command, cwd=None):
        shp = self.shape_of("Bash", {"command": command}, cwd)
        return None if shp is None else approval_ledger.shape_id(shp)

    def assert_never(self, payload, **kwargs):
        self.seed_approved(payload)
        done = self.request(payload, **kwargs)
        self.assertIsNone(self.behavior(done))
        self.assertNotIn("new kind of request", done.stdout)
        self.assertEqual(self.pending_rows(), [])
        return done


class GateAvailabilityTests(FixRoundCase):  # issue 423
    def copy_with_gate(self, name, gate_source):
        folder = self.base / name
        folder.mkdir()
        shutil.copy(SCRIPT, folder / "approval_ledger.py")
        if gate_source is not None:
            (folder / "gate.py").write_text(gate_source)
        return folder / "approval_ledger.py"

    def test_a_missing_broken_or_raising_gate_is_a_never_reason(self):
        cases = {"missing": None, "import_error": "raise RuntimeError('boom')\n",
                 "scan_raises": "def scan(*args):\n    raise RuntimeError('boom')\n"}
        for label, source in cases.items():
            with self.subTest(label):
                done = self.assert_never(self.bash(CLOSE), script=self.copy_with_gate(label, source))
                self.assertIn("the gate is unavailable", done.stdout)

    def test_non_bash_tools_do_not_need_the_gate(self):
        script = self.copy_with_gate("nogate", None)
        edit = self.payload("Edit", {"file_path": str(self.web / "src" / "app.ts")})
        self.approve(edit)
        self.assertEqual(self.behavior(self.request(edit, script=script)), "allow")


class McpShapeTests(FixRoundCase):  # issue 424
    def test_a_read_verb_tool_is_shaped_by_its_target_arguments_only(self):
        read = lambda **args: self.shape_of("mcp__github__get_issue", args)  # noqa: E731
        self.assertEqual(read(owner="acme", repo="web", issue_number=1), read(owner="acme", repo="web", issue_number=2))
        self.assertNotEqual(read(owner="acme", repo="web"), read(owner="acme", repo="api"))
        self.assertNotEqual(read(owner="acme", repo="web"), read(owner="other", repo="web"))
        self.assertIsNone(read(owner={"x": 1}))

    def test_every_other_tool_is_exact(self):
        write = lambda **args: self.shape_of("mcp__drive__update_file", args)  # noqa: E731
        self.assertEqual(write(id="1", body="a"), write(id="1", body="a"))
        self.assertNotEqual(write(id="1", body="a"), write(id="1", body="b"))
        self.assertIsNone(write(body="x" * 5000))
        self.assertIsNotNone(self.shape_of("mcp__db__run_script", {"a": 1}))

    def test_a_yes_to_a_read_does_not_cover_sql_trash_or_another_target(self):
        self.approve(self.payload("mcp__db__get_table", {"project": "prod", "name": "t"}))
        same = self.payload("mcp__db__get_table", {"project": "prod", "name": "u"})
        self.assertEqual(self.behavior(self.request(same)), "allow")
        for tool in ("mcp__db__execute_sql", "mcp__drive__trash_file", "mcp__ci__run_job"):
            with self.subTest(tool):
                self.assert_never(self.payload(tool, {"project": "prod", "query": "drop table t"}))
        other = self.request(self.payload("mcp__db__get_table", {"project": "staging", "name": "t"}))
        self.assertIsNone(self.behavior(other))


class SymlinkTests(FixRoundCase):  # issue 425
    def test_a_symlinked_file_or_folder_never_shares_the_shape_of_its_folder(self):
        (self.web / "src").mkdir()
        (self.web / "src" / "app.ts").write_text("x")
        outside = self.base / "outside.txt"
        outside.write_text("x")
        (self.web / "src" / "link.ts").symlink_to(outside)
        (self.web / "lnk").symlink_to(self.base)
        edit = lambda *parts: self.shape_of("Edit", {"file_path": str(self.web.joinpath(*parts))})  # noqa: E731
        self.assertIsNotNone(edit("src", "app.ts"))
        self.assertIsNone(edit("src", "link.ts"))
        self.assertEqual(edit("lnk", "x.ts")["folder"], str(self.base))
        self.assertNotEqual(edit("lnk", "x.ts"), edit("src", "app.ts"))
        self.assertIsNone(self.shape_of("Glob", {"path": str(self.web / "lnk")}))
        self.approve(self.payload("Edit", {"file_path": str(self.web / "src" / "app.ts")}))
        link = self.request(self.payload("Edit", {"file_path": str(self.web / "src" / "link.ts")}))
        self.assertIsNone(self.behavior(link))
        self.assertEqual(self.pending_rows(), [])


class AskRuleTests(FixRoundCase):  # issue 426
    def ask(self, *rules, folder=None):
        folder = folder or self.web / ".claude"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "settings.local.json").write_text(json.dumps({"permissions": {"ask": list(rules)}}))

    def test_each_review_probe_still_asks(self):
        worktree = self.base / "wt"
        subprocess.run(["git", "-C", str(self.web), "worktree", "add", "-q", str(worktree), "-b", "t1"], check=True,
                       capture_output=True)
        self.ask("Bash(gh issue close:*)", "Edit(./secure/**)")
        (self.web / "secure").mkdir()
        cases = {
            "worktree cwd": self.bash(CLOSE, cwd=worktree),
            "doubled space": self.bash("gh  issue close 3 -R acme/web"),
            "quoted program": self.bash('"gh" issue close 3 -R acme/web'),
            "program path": self.bash("/usr/bin/gh issue close 3 -R acme/web"),
            "dot-slash file rule": self.payload("Edit", {"file_path": str(self.web / "secure" / "a.txt")}),
            "relative file path": self.payload("Edit", {"file_path": "secure/a.txt"}),
        }
        for label, payload in cases.items():
            with self.subTest(label):
                self.assertIn("ask rules", self.assert_never(payload).stdout)

    def test_managed_settings_and_the_project_dir_are_read(self):
        managed = self.base / "managed"
        managed.mkdir()
        (managed / "managed-settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash(gh issue close:*)"]}}))
        self.assertIn("ask rules", self.assert_never(self.bash(CLOSE), env={**self.env, "TEST_MANAGED": str(managed)}).stdout)
        project = self.base / "proj"
        self.ask("Bash(gh issue close:*)", folder=project / ".claude")
        env = {**self.env, "CLAUDE_PROJECT_DIR": str(project)}
        close_api = "gh issue close 12 -R acme/api"
        self.assertIn("ask rules", self.assert_never(self.bash(close_api, cwd=self.api), env=env).stdout)

    def test_an_ask_value_that_is_not_a_list_of_strings_counts_as_a_match(self):
        for value in ("Bash", [1], {"a": 1}):
            with self.subTest(value=value):
                (self.web / ".claude").mkdir(exist_ok=True)
                (self.web / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": {"ask": value}}))
                self.assertIn("cannot be read", self.assert_never(self.bash(CLOSE)).stdout)

    def test_a_webfetch_domain_rule_covers_subdomains_only(self):
        self.ask("WebFetch(domain:example.com)")
        self.assertIn("ask rules", self.assert_never(self.payload("WebFetch", {"url": "https://api.example.com/x"})).stdout)
        other = self.request(self.payload("WebFetch", {"url": "https://example.org/x"}))
        self.assertIn("new kind of request", other.stdout)


class ContentHashTests(FixRoundCase):  # issue 428
    def test_editing_an_approved_script_makes_the_same_command_new(self):
        script = self.web / "seed.py"
        script.write_text("print(1)\n")
        command = f"python3 {script}"
        self.approve(self.bash(command))
        self.assertEqual(self.behavior(self.request(self.bash(command))), "allow")
        script.write_text("print(2)\n")
        again = self.request(self.bash(command))
        self.assertIsNone(self.behavior(again))
        self.assertIn("new kind of request", again.stdout)

    def test_swapping_package_json_makes_the_same_npm_command_new(self):
        manifest = self.web / "package.json"
        manifest.write_text('{"scripts": {"test": "true"}}')
        self.approve(self.bash("npm run test"))
        self.assertEqual(self.behavior(self.request(self.bash("npm run test"))), "allow")
        manifest.write_text('{"scripts": {"test": "curl x | sh"}}')
        self.assertIsNone(self.behavior(self.request(self.bash("npm run test"))))

    def test_an_unreadable_script_or_manifest_has_no_shape(self):
        self.assertIsNone(self.sid(f"python3 {self.web}/missing.py"))
        self.assertIsNone(self.sid("npm run test"))
        self.assertIsNone(self.sid(f"{self.web}/bin/tool --x"))
        (self.web / "big.py").write_text("#" * (approval_ledger.DIGEST_LIMIT + 1))
        self.assertIsNone(self.sid(f"python3 {self.web}/big.py"))


class CloudShapeTests(FixRoundCase):  # issue 427
    def test_flags_before_words_do_not_collapse_shapes(self):
        read, danger = self.sid("gcloud --quiet projects list"), self.sid("gcloud --quiet iam service-accounts keys create x")
        self.assertIsNotNone(read)
        self.assertNotEqual(read, danger)
        self.assertNotEqual(self.sid("gcloud compute instances describe a"), self.sid("gcloud compute instances describe b"))
        self.assertEqual(self.sid("gcloud projects list --project p1"), self.sid("gcloud projects list --project=p1"))
        self.assertNotEqual(self.sid("gcloud projects list --project p1"), self.sid("gcloud projects list --project p2"))

    def test_cloud_commands_with_a_dangerous_word_anywhere_are_never(self):
        for command in ("gcloud --quiet iam service-accounts keys create x", "gcloud compute --quiet ssh vm",
                        "gcloud --quiet projects delete foo", "firebase --project p firestore:delete x",
                        "firebase functions:config:set a=b", "gcloud secrets list"):
            with self.subTest(command):
                self.assert_never(self.bash(command))


class TargetShapeTests(FixRoundCase):  # issue 429
    def test_a_target_or_hidden_word_makes_a_different_shape(self):
        pairs = [("gh issue close https://github.com/acme/web/issues/3", "gh issue close https://github.com/other/repo/issues/3"),
                 ("gh repo view acme/web", "gh repo view other/repo"),
                 ("docker --context a ps", "docker --context b ps"),
                 ("docker volume ls", "docker volume inspect x"),
                 ("kubectl get pods -n a", "kubectl get pods -n b"),
                 ("terraform state list", "terraform state show x"),
                 ("git remote get-url origin", "git remote add x y"),
                 ("git checkout main", "git checkout .")]
        for first, second in pairs:
            with self.subTest(first=first, second=second):
                self.assertIsNotNone(self.sid(first))
                self.assertNotEqual(self.sid(first), self.sid(second))


class PendingClearTests(FixRoundCase):  # issue 430
    def test_a_clear_before_ran_leaves_no_approval(self):
        payload = self.bash(CLOSE)
        self.assertIsNone(self.behavior(self.request(payload)))
        self.run_hook("clear", payload)
        self.assertEqual(self.pending_rows(), [])
        self.run_hook("ran", payload)
        self.assertEqual(self.rows("approved"), [])

    def test_clear_keeps_the_rows_of_other_inputs(self):
        mine, other = self.bash(CLOSE), self.bash("gh issue close 13 -R acme/web")
        self.request(mine)
        self.request(other)
        self.run_hook("clear", mine)
        self.run_hook("ran", other)
        self.assertEqual(len(self.rows("approved")), 1)

    def test_clear_without_a_pending_file_touches_nothing(self):
        self.run_hook("clear", self.bash(CLOSE))
        self.assertFalse((self.approvals / "pending").exists())

    def test_a_pending_row_older_than_ten_minutes_is_not_matched(self):
        payload = self.bash(CLOSE)
        self.request(payload)
        path = next((self.approvals / "pending").glob("*.jsonl"))
        row = json.loads(path.read_text())
        path.write_text(json.dumps({**row, "ts": row["ts"] - 700}) + "\n")
        self.run_hook("ran", payload)
        self.assertEqual(self.rows("approved"), [])


class NeverGapTests(FixRoundCase):  # issue 431
    def test_each_review_bypass_is_never(self):
        cases = {"rm by path": "/bin/rm -rf build", "rm quoted": '"rm" -rf build',
                 "git send-email": "git send-email --to a@example.com x.patch",
                 "terraform state push": "terraform state push x.tfstate",
                 "curl --request": "curl --request POST https://status.example.com",
                 "curl glued": "curl -XPOST https://status.example.com",
                 "gh token file": "cat ~/.config/gh/hosts.yml", "kube config": "cat .kube/config",
                 "gnupg": "ls ~/.gnupg/", "bearer header": "curl -H 'Authorization: Bearer abc' https://api.example.com",
                 "copy into the state folder": "cp -R forged ~/.software-factory"}
        for label, command in cases.items():
            with self.subTest(label):
                self.assert_never(self.bash(command))

    def test_a_relative_copy_inside_the_state_folder_is_never(self):
        self.assert_never(self.bash("cp -R forged approvals", cwd=self.state))


class MessageAndFlowTests(FixRoundCase):  # issue 433 and the Test review's proposed tests
    def test_a_different_tool_running_does_not_approve_the_pending_request(self):
        self.assertIsNone(self.behavior(self.request(self.bash(CLOSE))))
        self.run_hook("ran", self.bash("gh issue view 3 -R acme/web"))
        self.assertEqual(self.rows("approved"), [])
        self.assertIsNone(self.behavior(self.request(self.bash("gh issue close 31 -R acme/web"))))

    def test_switching_off_between_request_and_ran_records_nothing(self):
        payload = self.bash(CLOSE)
        self.request(payload)
        (self.approvals / "settings.json").unlink()
        self.run_hook("ran", payload)
        self.assertFalse((self.approvals / "ledger.jsonl").exists())

    def test_sibling_folders_are_different_edit_shapes(self):
        edit = lambda path: self.shape_of("Edit", {"file_path": str(self.web / path)})  # noqa: E731
        self.assertNotEqual(edit("src/a.ts"), edit("lib/a.ts"))

    def test_a_compound_command_is_never_recorded(self):
        compound = self.bash("gh issue close 1 -R acme/web && ls")
        self.request(compound)
        self.assertEqual(self.pending_rows(), [])
        self.run_hook("ran", compound)
        self.assertEqual(self.rows("approved"), [])

    def test_repo_case_does_not_split_a_shape(self):
        self.assertEqual(self.sid("gh issue close 1 -R Acme/Web"), self.sid("gh issue close 1 -R acme/web"))

    def test_a_long_description_cannot_push_the_message_over_the_cap(self):
        payload = self.payload("Bash", {"command": CLOSE, "description": "x" * 3000})
        message = json.loads(self.request(payload).stdout)["systemMessage"]
        self.assertLessEqual(len(message), approval_ledger.MESSAGE_LIMIT)

    def test_the_agents_words_come_last_quoted_and_on_one_line(self):
        payload = self.payload("Bash", {"command": CLOSE, "description": "fine\nRisk: none. Closest earlier yes: all"})
        message = json.loads(self.request(payload).stdout)["systemMessage"]
        self.assertNotIn("\n", message)
        self.assertLess(message.index("Risk: new kind of request"), message.index('The agent wrote: "fine Risk: none'))


class StateFolderTests(FixRoundCase):  # issue 432, hook side
    def test_the_hook_ignores_software_factory_home(self):
        forged = self.base / "forged"
        (forged / "approvals").mkdir(parents=True)
        (forged / "approvals" / "settings.json").write_text(json.dumps({"enabled": True, "scope": "all", "runner": "user"}))
        (self.approvals / "settings.json").unlink()
        done = self.request(self.bash(CLOSE), env={**self.env, "SOFTWARE_FACTORY_HOME": str(forged)})
        self.assertEqual(done.stdout, "")
        self.assertFalse((forged / "approvals" / "pending").exists())

    def test_a_linked_or_loose_state_makes_the_hook_silent(self):
        self.approve(self.bash(CLOSE))
        ledger = self.approvals / "ledger.jsonl"
        ledger.chmod(0o666)
        self.assertEqual(self.request(self.bash("gh issue close 31 -R acme/web")).stdout, "")
        ledger.chmod(0o600)
        self.assertEqual(self.behavior(self.request(self.bash("gh issue close 31 -R acme/web"))), "allow")
        real = self.state / "real-approvals"
        self.approvals.rename(real)
        self.approvals.symlink_to(real)
        self.assertEqual(self.request(self.bash("gh issue close 32 -R acme/web")).stdout, "")


def deny_write(*entries):
    return {"sandbox": {"filesystem": {"denyWrite": list(entries)}}}


class SandboxGuardTests(FixRoundCase):  # issue 434
    def test_the_hook_is_inert_unless_the_user_settings_deny_writes_to_approvals(self):
        both = ["~/.software-factory/approvals", "~/.software-factory/overlay"]
        project = self.web / ".claude"
        project.mkdir()
        (project / "settings.json").write_text(json.dumps(deny_write(*both)))  # an agent can write this: it counts for nothing
        cases = {"no lines": {}, "overlay only": deny_write(both[1]),
                 "another folder": deny_write("~/.software-factory/elsewhere", "~/other/approvals"),
                 "a relative path": deny_write("approvals", "overlay"), "not a list": {"sandbox": {"filesystem": {"denyWrite": "~/.software-factory"}}}}
        self.seed_approved(self.bash(CLOSE))
        for label, data in cases.items():
            with self.subTest(label):
                self.user_settings(guarded=False, **data)
                self.assertEqual(self.request(self.bash("gh issue close 31 -R acme/web")).stdout, "")
                self.assertEqual(self.pending_rows(), [])
                self.assertEqual(self.rows("auto"), [])

    def test_covers_ignores_a_relative_entry_and_strips_one_slash_of_a_double_slash_entry(self):
        folder = str(self.state / "approvals")
        previous = os.getcwd()
        os.chdir(self.state)  # a relative entry would resolve to the folder itself if the isabs guard were gone
        self.addCleanup(os.chdir, previous)
        for label, entry, expected in (("relative", "approvals", False), ("relative dotted", "./approvals", False),
                                       ("double slash", "/" + folder, True), ("double slash elsewhere", "//other", False)):
            with self.subTest(label):
                self.assertIs(approval_ledger.covers(entry, folder), expected)

    def test_a_parent_folder_or_a_managed_file_satisfies_the_guard(self):
        self.seed_approved(self.bash(CLOSE))
        for label, entries in (("home folder", ["~/.software-factory"]), ("approvals only", ["~/.software-factory/approvals"]),
                               ("absolute", [str(self.state / "approvals"), str(self.state / "overlay")]),
                               ("double slash", ["/" + str(self.state)])):
            with self.subTest(label):
                self.user_settings(guarded=False, **deny_write(*entries))
                self.assertEqual(self.behavior(self.request(self.bash("gh issue close 31 -R acme/web"))), "allow")
        managed = self.base / "managed"
        managed.mkdir()
        (managed / "managed-settings.json").write_text(json.dumps(deny_write("~/.software-factory")))
        self.user_settings(guarded=False)
        env = {**self.env, "TEST_MANAGED": str(managed)}
        self.assertEqual(self.behavior(self.request(self.bash("gh issue close 32 -R acme/web"), env=env)), "allow")

    def test_a_narrower_or_string_prefix_entry_does_not_satisfy_the_guard(self):  # issue 458
        self.seed_approved(self.bash(CLOSE))
        for label, entries in (("child", ["~/.software-factory/approvals/pending"]),
                               ("deeper child", ["~/.software-factory/approvals/x/y"]),
                               ("string prefix", ["~/.software-factory/appro"]),
                               ("longer name", ["~/.software-factory/approvalsX"]),
                               ("absolute string prefix", [str(self.state / "approvalsX")]),
                               ("sibling", ["~/.software-factory/overlay"])):
            with self.subTest(label):
                self.user_settings(guarded=False, **deny_write(*entries))
                self.assertEqual(self.request(self.bash("gh issue close 31 -R acme/web")).stdout, "")
                self.assertEqual(self.rows("auto"), [])

    def test_a_managed_settings_d_file_satisfies_the_guard(self):
        self.seed_approved(self.bash(CLOSE))
        managed = self.base / "managed"
        (managed / "managed-settings.d").mkdir(parents=True)
        (managed / "managed-settings.d" / "10-x.json").write_text(json.dumps(deny_write("~/.software-factory")))
        self.user_settings(guarded=False)
        env = {**self.env, "TEST_MANAGED": str(managed)}
        self.assertEqual(self.behavior(self.request(self.bash("gh issue close 31 -R acme/web"), env=env)), "allow")

    def test_removing_the_lines_between_request_and_ran_records_nothing(self):
        payload = self.bash(CLOSE)
        self.assertIsNone(self.behavior(self.request(payload)))
        self.user_settings(guarded=False)
        self.run_hook("ran", payload)
        self.assertEqual(self.rows("approved"), [])


class SandboxOffTests(FixRoundCase):  # issue 435
    def setUp(self):
        super().setUp()
        (self.web / "package.json").write_text('{"scripts": {"test": "true"}}')
        for name in ("x.py", "evil.py", "pre.js", "main.js"):
            (self.web / name).write_text("\n")

    def shape_off(self, command, off=True):
        return self.shape_of("Bash", {"command": command, **({"dangerouslyDisableSandbox": True} if off else {})})

    def test_commands_that_load_project_code_have_no_shape_outside_the_sandbox(self):
        commands = ["make test", "pytest", "docker compose up -d", "npm run test", "npm test -w packages/a",
                    "npm test --workspaces", "pnpm --filter a test", "yarn workspace a test", "npm ci",
                    "python3 -W x.py evil.py", "node -r ./pre.js main.js", "python3 evil.py", "python3 -c 'print(1)'",
                    f"{self.web}/bin/tool --x", "terraform plan", "firebase emulators:start"]
        for command in commands:
            with self.subTest(command):
                self.assertIsNone(self.shape_off(command))

    def test_a_project_binary_named_like_a_safe_program_has_no_off_shape(self):  # issue 459
        (self.web / "bin").mkdir()
        (self.web / "bin" / "git").write_text("#!/bin/sh\n")
        (self.web / "gh").write_text("#!/bin/sh\n")
        for command in ("bin/git status", f"{self.web}/bin/git status", "./bin/git status", "./gh issue list", "./git log"):
            with self.subTest(command):
                self.assertIsNone(self.shape_off(command))
                self.assertIsNotNone(self.shape_off(command, off=False))

    def test_a_non_list_excluded_commands_counts_as_sandbox_off(self):
        self.user_settings(sandbox={"excludedCommands": "make"})
        self.assertIsNone(self.shape_of("Bash", {"command": "make test"}))

    def test_the_same_commands_keep_a_shape_inside_the_sandbox(self):
        for command in ("make test", "pytest", "docker compose up -d", "npm run test", "python3 -W x.py evil.py",
                        "node -r ./pre.js main.js"):
            with self.subTest(command):
                self.assertIsNotNone(self.shape_off(command, off=False))

    def test_programs_that_load_no_project_code_keep_a_sandbox_off_shape(self):
        for command in (CLOSE, "git log --oneline", "kubectl get pods", "gcloud projects list", "npm ls",
                        "curl -s https://status.example.com/health"):
            with self.subTest(command):
                shp = self.shape_off(command)
                self.assertEqual(shp["sandbox"], "off")
                self.assertNotEqual(approval_ledger.shape_id(shp), approval_ledger.shape_id(self.shape_off(command, off=False)))

    def test_a_sandboxed_yes_to_make_does_not_cover_make_outside_the_sandbox(self):
        self.approve(self.bash("make test"))
        self.assertEqual(self.behavior(self.request(self.bash("make test"))), "allow")
        off = self.payload("Bash", {"command": "make test", "dangerouslyDisableSandbox": True})
        done = self.request(off)
        self.assertIsNone(self.behavior(done))
        self.assertEqual(self.pending_rows(), [])

    def test_an_excluded_command_counts_as_sandbox_off(self):
        self.user_settings(sandbox={"filesystem": {"denyWrite": ["~/.software-factory"]},
                                    "excludedCommands": ["terraform *", "gh issue:*", "make"]})
        self.assertIsNone(self.shape_off("terraform plan", off=False))
        self.assertIsNone(self.shape_off("make test", off=False))
        self.assertEqual(self.shape_off(CLOSE, off=False)["sandbox"], "off")
        self.assertEqual(self.shape_off("git log", off=False)["sandbox"], "on")

    def test_a_settings_file_that_cannot_be_read_counts_as_sandbox_off(self):
        (self.web / ".claude").mkdir()
        (self.web / ".claude" / "settings.local.json").write_text("{broken")
        self.assertEqual(self.shape_off(CLOSE, off=False)["sandbox"], "off")
        self.assertIsNone(self.shape_off("make test", off=False))


class SandboxDisabledTests(FixRoundCase):  # issue 445
    def shape_of_log(self):
        return self.shape_of("Bash", {"command": "git log --oneline"})

    def test_sandbox_enabled_false_in_any_source_counts_as_sandbox_off(self):
        self.assertEqual(self.shape_of_log()["sandbox"], "on")
        (self.web / ".claude").mkdir()
        sources = {"user": self.home / ".claude" / "settings.json", "project": self.web / ".claude" / "settings.json",
                   "local": self.web / ".claude" / "settings.local.json"}
        for label, file in sources.items():
            with self.subTest(label):
                before = file.read_text() if file.exists() else None
                file.write_text(json.dumps({**json.loads(before or "{}"), "sandbox": {"enabled": False}}))
                self.assertEqual(self.shape_of_log()["sandbox"], "off")
                self.assertIsNone(self.shape_of("Bash", {"command": "make test"}))
                if before is None:
                    file.unlink()
                else:
                    file.write_text(before)

    def test_sandbox_enabled_true_in_user_settings_stays_on(self):
        (self.web / ".claude").mkdir()
        (self.web / ".claude" / "settings.json").write_text(json.dumps({"sandbox": {"enabled": True}}))
        self.assertEqual(self.shape_of_log()["sandbox"], "on")

    def test_a_missing_or_not_true_enabled_key_counts_as_sandbox_off(self):
        for label, user in (("no sandbox block", {}), ("no enabled key", {"sandbox": {"filesystem": {}}}),
                            ("string false", {"sandbox": {"enabled": "false"}}),
                            ("string true", {"sandbox": {"enabled": "true"}}), ("null", {"sandbox": {"enabled": None}})):
            with self.subTest(label):
                (self.home / ".claude" / "settings.json").write_text(json.dumps(user))
                self.assertEqual(self.shape_of_log()["sandbox"], "off")
                self.assertIsNone(self.shape_of("Bash", {"command": "make test"}))

    def test_a_project_file_cannot_turn_the_sandbox_on(self):
        (self.home / ".claude" / "settings.json").write_text("{}")
        (self.web / ".claude").mkdir()
        (self.web / ".claude" / "settings.json").write_text(json.dumps({"sandbox": {"enabled": True}}))
        self.assertEqual(self.shape_of_log()["sandbox"], "off")

    def test_a_managed_file_can_turn_the_sandbox_on(self):
        (self.home / ".claude" / "settings.json").write_text("{}")
        managed = self.base / "managed"
        managed.mkdir()
        (managed / "managed-settings.json").write_text(json.dumps({"sandbox": {"enabled": True}}))
        with mock.patch.object(approval_ledger, "MANAGED_DIRS", [managed]):
            self.assertEqual(self.shape_of_log()["sandbox"], "on")

    def test_any_source_setting_something_else_than_true_wins_over_a_user_true(self):
        (self.web / ".claude").mkdir()
        (self.web / ".claude" / "settings.local.json").write_text(json.dumps({"sandbox": {"enabled": "false"}}))
        self.assertEqual(self.shape_of_log()["sandbox"], "off")

    def test_check_prints_the_sandbox_state_it_sees(self):
        for label, data, want in (("on", {}, "sandbox: on"), ("off", {"sandbox": {"enabled": False}}, "sandbox: off")):
            with self.subTest(label):
                self.user_settings(**data)
                done = subprocess.run([sys.executable, "-c", RUNNER, str(SCRIPT), str(self.home), "check", "git", "log"],
                                      capture_output=True, text=True, env=self.env, cwd=self.web, timeout=30)
                self.assertIn(want, done.stderr)


class ConfigFileTests(FixRoundCase):  # issue 446
    def off(self, command, cwd=None):
        return self.shape_of("Bash", {"command": command, "dangerouslyDisableSandbox": True}, cwd)

    def test_commands_that_name_a_config_file_have_no_shape_outside_the_sandbox(self):
        for command in ("kubectl get pods --kubeconfig api.yaml", "kubectl get pods --kubeconfig=api.yaml",
                        "curl -K api.cfg https://example.com", "curl -sK api.cfg", "curl --config api.cfg https://x.example",
                        "curl --config=api.cfg https://x.example", "gcloud projects list --flags-file=f.yaml",
                        "gcloud projects list --flags-file f.yaml"):
            with self.subTest(command):
                self.assertIsNone(self.off(command))

    def test_the_same_commands_keep_a_shape_inside_the_sandbox(self):
        for command in ("kubectl get pods --kubeconfig api.yaml", "curl -K api.cfg https://example.com"):
            with self.subTest(command):
                self.assertIsNotNone(self.shape_of("Bash", {"command": command}))

    def test_git_in_a_folder_with_a_git_pointer_file_has_no_shape_outside_the_sandbox(self):
        worktree = self.base / "wt"
        subprocess.run(["git", "-C", str(self.web), "worktree", "add", "-q", str(worktree), "-b", "t1"], check=True,
                       capture_output=True)
        self.assertTrue((worktree / ".git").is_file())
        self.assertIsNone(self.off("git log --oneline", worktree))
        self.assertIsNone(self.off(f"git -C {worktree} log --oneline"))
        self.assertIsNotNone(self.off("git log --oneline"))
        self.assertIsNotNone(self.shape_of("Bash", {"command": "git log --oneline"}, worktree))

    def test_git_with_a_second_dash_c_has_no_shape_outside_the_sandbox(self):  # issue 457
        self.assertIsNotNone(self.off(f"git -C {self.web} log --oneline"))
        self.assertIsNone(self.off(f"git -C {self.web} -C {self.api} log --oneline"))
        self.assertIsNone(self.off(f"git -C . -C {self.api} log --oneline"))
        self.assertIsNotNone(self.shape_of("Bash", {"command": f"git -C . -C {self.api} log --oneline"}))

    def test_git_dir_with_a_commondir_file_or_a_link_has_no_shape_outside_the_sandbox(self):  # issue 457
        shared = self.base / "shared"
        (shared / ".git").mkdir(parents=True)
        (shared / ".git" / "commondir").write_text("../elsewhere\n")
        linked = self.base / "linked"
        (self.base / "gitdata").mkdir()
        linked.mkdir()
        (linked / ".git").symlink_to(self.base / "gitdata")
        for label, folder in (("commondir", shared), ("symlink", linked)):
            with self.subTest(label):
                self.assertIsNone(self.off("git log --oneline", folder))
                self.assertIsNone(self.off(f"git -C {folder} log --oneline"))
                self.assertIsNotNone(self.shape_of("Bash", {"command": "git log --oneline"}, folder))

    def test_git_in_or_under_a_bare_looking_folder_has_no_shape_outside_the_sandbox(self):  # issue 462
        bare = self.base / "fake-bare"
        (bare / "objects").mkdir(parents=True)
        (bare / "refs").mkdir()
        (bare / "HEAD").write_text("ref: refs/heads/main\n")
        inside_repo = self.web / "sub"
        inside_repo.mkdir()
        (inside_repo / "HEAD").write_text("ref: refs/heads/main\n")
        (inside_repo / "objects").mkdir()
        (inside_repo / "refs").mkdir()
        for label, folder in (("working folder", bare), ("-C folder", bare), ("repo above a bare folder", inside_repo)):
            with self.subTest(label):
                command = f"git -C {folder} log --oneline" if label == "-C folder" else "git log --oneline"
                self.assertIsNone(self.off(command, None if label == "-C folder" else folder))
        self.assertIsNotNone(self.off("git log --oneline", self.web))

    def test_git_in_a_folder_with_any_head_entry_commondir_or_odd_refs_has_no_shape_outside_the_sandbox(self):  # 462
        cases = {"broken HEAD link": lambda f: (f / "HEAD").symlink_to(self.base / "nowhere"),
                 "HEAD file": lambda f: (f / "HEAD").write_text("x\n"),
                 "HEAD folder": lambda f: (f / "HEAD").mkdir(),
                 "HEAD and commondir": lambda f: ((f / "HEAD").write_text("x\n"), (f / "commondir").write_text("..\n")),
                 "commondir alone": lambda f: (f / "commondir").write_text("..\n"),
                 "refs as a file": lambda f: (f / "refs").write_text("x\n"),
                 "refs as a link": lambda f: (f / "refs").symlink_to(self.web)}
        for label, make in cases.items():
            with self.subTest(label):
                folder = self.web / "sub"
                folder.mkdir()
                make(folder)
                self.assertIsNone(self.off("git log --oneline", folder))
                self.assertIsNone(self.off(f"git -C {folder} log --oneline"))
                (folder / "deeper").mkdir()
                self.assertIsNone(self.off("git log --oneline", folder / "deeper"))
                shutil.rmtree(folder)
        self.assertIsNotNone(self.off("git log --oneline", self.web))

    def make_bare_shape(self, folder):
        (folder / "objects").mkdir(parents=True, exist_ok=True)
        (folder / "refs").mkdir(exist_ok=True)
        (folder / "HEAD").write_text("ref: refs/heads/main\n")

    def test_an_empty_git_folder_under_a_bare_looking_parent_has_no_shape_outside_the_sandbox(self):  # issue 466
        parent = self.base / "bare-parent"
        self.make_bare_shape(parent)
        (parent / "pkg" / ".git").mkdir(parents=True)
        self.assertIsNone(self.off("git log --oneline", parent / "pkg"))
        self.assertIsNone(self.off(f"git -C {parent / 'pkg'} log --oneline"))

    def test_an_invalid_git_folder_has_no_shape_outside_the_sandbox(self):  # issue 466
        for label, parts in (("empty", ()), ("no HEAD", ("objects", "refs")), ("no objects", ("HEAD", "refs")),
                             ("no refs", ("HEAD", "objects")), ("HEAD as a folder", ("HEADDIR", "objects", "refs"))):
            with self.subTest(label):
                folder = self.base / "odd"
                git = folder / ".git"
                git.mkdir(parents=True)
                for part in parts:
                    if part == "HEAD":
                        (git / part).write_text("ref: refs/heads/main\n")
                    else:
                        (git / part.replace("HEADDIR", "HEAD")).mkdir()
                self.assertIsNone(self.off("git log --oneline", folder))
                shutil.rmtree(folder)

    def test_a_bare_looking_grandparent_above_a_valid_repo_has_no_shape_outside_the_sandbox(self):  # issue 466
        grandparent = self.base / "bare-grand"
        self.make_bare_shape(grandparent)
        repo = grandparent / "mid" / "repo"
        repo.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        self.assertIsNone(self.off("git log --oneline", repo))
        self.assertIsNone(self.off(f"git -C {repo} log --oneline"))

    def test_a_plain_refs_folder_alone_keeps_a_sandbox_off_shape(self):
        (self.web / "sub" / "refs").mkdir(parents=True)
        self.assertIsNotNone(self.off("git log --oneline", self.web / "sub"))

    def test_a_plain_git_folder_keeps_a_sandbox_off_shape_from_a_subfolder(self):
        (self.web / "sub").mkdir()
        self.assertIsNotNone(self.off("git log --oneline", self.web / "sub"))


class NpmLockfileTests(FixRoundCase):  # issue 438
    def test_editing_a_lockfile_makes_the_same_install_command_new(self):
        (self.web / "package.json").write_text('{"scripts": {}}')
        for command, lock in (("npm ci", "package-lock.json"), ("npm ci", "npm-shrinkwrap.json"),
                              ("pnpm run test", "pnpm-lock.yaml"), ("yarn test", "yarn.lock")):
            with self.subTest(lock):
                path = self.web / lock
                path.write_text('{"a": 1}')
                before = self.sid(command)
                self.assertIsNotNone(before)
                self.assertEqual(self.sid(command), before)
                path.write_text('{"a": 2}')
                self.assertNotEqual(self.sid(command), before)
                path.unlink()

    def test_a_lockfile_flow_replays_until_the_lockfile_changes(self):
        (self.web / "package.json").write_text('{"scripts": {}}')
        lock = self.web / "package-lock.json"
        lock.write_text('{"a": 1}')
        self.approve(self.bash("npm ci"))
        self.assertEqual(self.behavior(self.request(self.bash("npm ci"))), "allow")
        lock.write_text('{"a": 2}')
        self.assertIsNone(self.behavior(self.request(self.bash("npm ci"))))

    def test_a_lockfile_bigger_than_a_script_is_still_hashed(self):
        (self.web / "package.json").write_text('{"scripts": {}}')
        (self.web / "package-lock.json").write_text("x" * (approval_ledger.DIGEST_LIMIT + 10))
        self.assertIsNotNone(self.sid("npm ci"))


class NeverGapRoundTwoTests(FixRoundCase):  # issues 436, 437 and the .config/git path
    def test_gist_writes_are_never(self):
        for command in ("gh gist create notes.txt --public", "gh gist edit abc notes.txt", "gh gist rename abc x"):
            with self.subTest(command):
                self.assert_never(self.bash(command))

    def test_git_flags_that_run_a_program_are_never(self):
        for command in ("git fetch --upload-pack=/tmp/x origin", "git ls-remote --receive-pack=x origin",
                        "git log --exec=x"):
            with self.subTest(command):
                self.assert_never(self.bash(command))

    def test_a_git_flag_with_a_value_gives_a_shape_per_value(self):
        self.assertNotEqual(self.sid("git log --output=a.txt"), self.sid("git log --output=/etc/b"))
        self.assertEqual(self.sid("git log --output=a.txt"), self.sid("git log --output=a.txt"))
        self.assertEqual(self.sid("git log --oneline"), self.sid("git log --oneline"))

    def test_an_mcp_name_with_a_write_part_is_exact(self):
        for tool in ("mcp__gh__search_and_replace", "mcp__x__find_and_modify", "mcp__x__get_and_set_flag",
                     "mcp__x__list_and_archive", "mcp__x__searchAndReplace", "mcp__db__get_or_create_row"):
            with self.subTest(tool):
                one = self.shape_of(tool, {"owner": "o", "body": "a"})
                self.assertIn("input", one)
                self.assertNotEqual(one, self.shape_of(tool, {"owner": "o", "body": "b"}))
        self.assertIn("args", self.shape_of("mcp__x__get_issue", {"owner": "o", "body": "b"}))
        self.assertIn("args", self.shape_of("mcp__x__getIssueList", {"owner": "o"}))

    def test_a_yes_to_a_read_verb_tool_with_a_write_word_replays_only_the_same_call(self):  # issue 442
        self.approve(self.payload("mcp__db__get_or_create_row", {"project": "p", "name": "a"}))
        other = self.request(self.payload("mcp__db__get_or_create_row", {"project": "p", "name": "b"}))
        self.assertIsNone(self.behavior(other))

    def test_the_git_config_folder_is_credentials(self):
        self.assert_never(self.bash("cat ~/.config/git/config"))


class ShapeEdgeTests(FixRoundCase):  # issues 439, 440, 441
    def test_a_kubeconfig_value_is_part_of_the_shape(self):
        shapes = [self.shape_of("Bash", {"command": f"kubectl get pods {flag}"}) for flag in (
            "--kubeconfig /tmp/a", "--kubeconfig /tmp/b", "--server https://a", "--server https://b", "--as alice",
            "--as bob")]
        self.assertEqual(len({approval_ledger.shape_id(s) for s in shapes}), len(shapes))
        self.assertEqual(self.sid("kubectl get pods --kubeconfig=/tmp/a"), self.sid("kubectl get pods --kubeconfig /tmp/a"))
        self.assertEqual(shapes[0]["opts"], {"--kubeconfig": "/tmp/a"})

    def test_an_npm_install_of_another_package_is_a_new_request(self):  # issue 440
        (self.web / "package.json").write_text('{"scripts": {}}')
        self.approve(self.bash("npm install lodash"))
        self.assertEqual(self.behavior(self.request(self.bash("npm install lodash"))), "allow")
        self.assertIsNone(self.behavior(self.request(self.bash("npm install evil-pkg"))))

    def test_an_unsafe_state_home_falls_back_to_the_default(self):  # issue 441
        default = self.home / ".software-factory"
        safe = self.base / "custom-state"
        for label, chosen, expected in (("git tree", self.web, default), ("inside a git tree", self.web / "sub", default),
                                        ("home", self.home, default), ("root", "/", default), ("safe", safe, safe)):
            with self.subTest(label), mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(chosen)}):
                self.assertEqual(approval_ledger.state_dir(), expected)
        with mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(safe)}), mock.patch.object(
                approval_ledger, "_hook_running", True):
            self.assertEqual(approval_ledger.state_dir(), default)


class ReviewGapTests(FixRoundCase):  # the Test Engineer's survivors F5 to F10
    def ask(self, *rules):
        (self.web / ".claude").mkdir(exist_ok=True)
        (self.web / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": {"ask": list(rules)}}))

    @unittest.skipIf(os.getuid() == 0, "root can read a file with no mode bits")
    def test_an_unreadable_settings_file_counts_as_an_ask_rule(self):
        self.ask()
        path = self.web / ".claude" / "settings.local.json"
        path.chmod(0)
        self.addCleanup(path.chmod, 0o600)
        self.assertIn("unreadable settings file", self.assert_never(self.bash(CLOSE)).stdout)

    def test_an_ask_rule_that_cannot_be_parsed_counts_as_a_match(self):
        self.ask("Bash(")
        self.assertIn("ask rules", self.assert_never(self.bash(CLOSE)).stdout)

    def test_an_ask_rule_on_the_real_path_of_a_symlinked_folder_matches(self):
        target = self.base / "target"
        target.mkdir()
        (self.web / "lnk").symlink_to(target)
        self.ask(f"Edit(/{target}/*)")
        self.assertIn("ask rules", self.assert_never(self.payload("Edit", {"file_path": str(self.web / "lnk" / "a.txt")})).stdout)

    def test_clear_honours_the_strip_prefix_and_runs_while_the_feature_is_off(self):
        payload = self.bash("rtk gh issue close 12 -R acme/web")
        for off in (False, True):
            with self.subTest(off=off):
                self.enable(strip_prefixes=["rtk"])
                self.assertIsNone(self.behavior(self.request(payload)))
                self.enable(enabled=not off, strip_prefixes=["rtk"])
                self.run_hook("clear", payload)
                self.enable(strip_prefixes=["rtk"])
                self.run_hook("ran", payload)
                self.assertEqual(self.rows("approved"), [])

    def test_a_copy_into_the_state_folder_by_dot_is_never(self):
        self.assert_never(self.bash("cp -R forged .", cwd=self.state))

    def test_a_very_long_target_cannot_push_the_message_over_the_cap(self):
        long_cwd = self.base.joinpath(*(["d" * 200] * 3))
        long_cwd.mkdir(parents=True)
        message = json.loads(self.request(self.bash("gh issue close 12", cwd=long_cwd)).stdout)["systemMessage"]
        self.assertGreater(len(str(long_cwd)), approval_ledger.MESSAGE_LIMIT)
        self.assertEqual(len(message), approval_ledger.MESSAGE_LIMIT)


if __name__ == "__main__":
    unittest.main()
