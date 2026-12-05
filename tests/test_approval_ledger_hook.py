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


class LedgerCase(unittest.TestCase):
    """A temp HOME, state folder and two repos, plus helpers that run the hook as Claude Code does."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ledger-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(os.path.realpath(self.temp.name))
        self.home, self.state = self.base / "home", self.base / "state"
        (self.home / ".claude").mkdir(parents=True)
        self.web, self.api = self.make_repo("acme-web", "web"), self.make_repo("acme-api", "api")
        self.env = {**{k: v for k, v in os.environ.items() if k not in DROPPED_ENV}, "HOME": str(self.home),
                    "SOFTWARE_FACTORY_HOME": str(self.state)}
        self.approvals = self.state / "approvals"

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
        done = subprocess.run([sys.executable, str(script), mode], input=json.dumps(payload), capture_output=True,
                              text=True, env=env or self.env, timeout=30)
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
        (self.home / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"ask": ["Bash(gh issue close:*)"]}}))
        done = self.request(self.bash("gh issue close 31 -R acme/web"))
        self.assertIsNone(self.behavior(done))
        self.assertIn("ask rules", json.loads(done.stdout)["systemMessage"])
        self.assertEqual(self.pending_rows(), [])

    def test_an_exception_while_shaping_prints_nothing(self):
        stdin = io.StringIO(json.dumps(self.bash(CLOSE)))
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(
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
        (self.home / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash(npm run build:*)"]}}))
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
        self.assertEqual(self.command_id(script, sandbox_off=True), self.command_id(script, sandbox_off=True))
        self.assertNotEqual(self.command_id(script, sandbox_off=True), self.command_id(script))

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


if __name__ == "__main__":
    unittest.main()
