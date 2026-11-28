"""Tests for the prod-only approvals hook (approvals.py) and the asks gate.py keeps beside it (T-022)."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "plugin" / "hooks"
sys.path.insert(0, str(HOOKS))

import approvals  # noqa: E402
import gate  # noqa: E402

BLANK_ENV = dict.fromkeys(("PGHOST", "PGHOSTADDR", "PGSERVICE", "MYSQL_HOST", "DATABASE_URL", "GH_REPO", "GH_HOST",
                           "DOCKER_HOST", "DOCKER_CONTEXT", "TF_CLI_ARGS", "TF_DATA_DIR", "TF_WORKSPACE"), "")


def run_hook(hook, payload, env=None):
    merged = {**os.environ, **BLANK_ENV, **(env or {})}
    return subprocess.run([sys.executable, str(HOOKS / hook)], input=json.dumps(payload), capture_output=True,
                          text=True, env=merged, timeout=60)


def decision_of(result):
    """The permissionDecision a hook printed, or None for silence."""
    assert result.returncode == 0 and result.stderr == "", result.stderr
    if not result.stdout.strip():
        return None
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]


class ProjectFixture(unittest.TestCase):
    """A throwaway factory project (a git repo with an origin and a facts file) in a temp folder."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="approvals-")
        cls.base = Path(os.path.realpath(cls.temp.name))
        cls.project = cls.make_project(cls.base / "project")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @staticmethod
    def make_project(path):
        (path / "docs" / "factory").mkdir(parents=True)
        (path / "docs" / "factory" / "status.md").write_text("# Status\n")
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        subprocess.run(["git", "-C", str(path), "remote", "add", "origin", "https://github.com/o/r.git"], check=True)
        return path

    def payload(self, command, cwd=None, **extra):
        return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.project), **extra}

    def gate(self, command, **kwargs):
        return decision_of(run_hook("gate.py", self.payload(command, **kwargs)))


class SingleSimpleCommandTests(unittest.TestCase):
    def test_gate_and_approvals_share_one_predicate(self):
        self.assertIs(gate.single_simple_command, approvals.single_simple_command)

    def test_one_plain_command_gives_its_words(self):
        self.assertEqual(approvals.single_simple_command("gh pr merge 12 --body 'a; b'"),
                         ["gh", "pr", "merge", "12", "--body", "a; b"])

    def test_anything_compound_or_wrapped_is_not_simple(self):
        for text in ("cd ../x && gh pr merge 12", "echo 12 | xargs gh pr merge", "GH_REPO=o/r gh pr merge 12",
                     "sudo gh pr merge 12", "env gh pr merge 12", "gh pr merge 12; ls", "gh pr merge $(echo 12)",
                     "gh pr merge `echo 12`", "gh pr merge $N", "gh pr merge 12 > out.txt", "gh pr merge 12\nls",
                     "cat <<EOF\nx\nEOF", "gh pr merge 'unclosed", "", "   "):
            with self.subTest(text=text):
                self.assertIsNone(approvals.single_simple_command(text))


class GateKeepsAsksTests(ProjectFixture):
    """T-022 items 4, 11 and 12: asks that need no facts, and compound or wrapped shapes that never get a pass."""

    def test_pr_edit_base_asks_in_every_spelling(self):
        for command in ("gh pr edit 12 --base main", "gh pr edit 12 -B main", "gh pr edit 12 --base=main",
                        "gh pr edit 12 -Bmain"):
            with self.subTest(command=command):
                self.assertEqual(self.gate(command), "ask")

    def test_pr_edit_without_base_stays_silent(self):
        self.assertIsNone(self.gate("gh pr edit 12 --title 'Fix Bug'"))

    def test_graphql_pr_retarget_and_auto_merge_mutations_ask(self):
        for name in ("updatePullRequest", "enablePullRequestAutoMerge"):
            command = f"gh api graphql -f query='mutation {{ {name}(input: {{pullRequestId: \"x\"}}) {{ clientMutationId }} }}'"
            with self.subTest(name=name):
                self.assertEqual(self.gate(command), "ask")

    def test_graphql_query_stays_silent(self):
        self.assertIsNone(self.gate("gh api graphql -f query='query { viewer { login } }'"))

    def test_alias_and_extension_changes_ask(self):
        for command in ("gh alias set mm 'pr merge'", "gh alias import f.yml", "gh alias delete mm",
                        "gh extension install o/r", "gh extension exec x", "gh ext install o/r"):
            with self.subTest(command=command):
                self.assertEqual(self.gate(command), "ask")

    def test_non_builtin_gh_word_asks_as_a_possible_alias(self):
        self.assertEqual(self.gate("gh mm 12"), "ask")

    def test_gh_reads_stay_silent(self):
        for command in ("gh pr view 12", "gh issue list", "gh api repos/o/r", "gh alias list", "gh extension list"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate(command))

    def test_merge_in_a_compound_or_wrapped_command_asks(self):
        for command in ("cd ../x && gh pr merge 12", "echo 12 | xargs gh pr merge", "GH_REPO=o/r gh pr merge 12",
                        "bash -c 'gh pr merge 12'", "ssh h gh pr merge 12"):
            with self.subTest(command=command):
                self.assertEqual(self.gate(command), "ask")

    def test_terraform_apply_in_a_compound_or_wrapped_command_asks(self):
        for command in ("TF_WORKSPACE=prod terraform -chdir=infra/dev apply tfplan",
                        "terraform -chdir=infra/dev workspace select prod && terraform -chdir=infra/dev apply tfplan"):
            with self.subTest(command=command):
                self.assertEqual(self.gate(command), "ask")

    def test_gate_never_prints_allow(self):
        self.assertEqual(gate.decision([("ask", "x", "y")])["hookSpecificOutput"]["permissionDecision"], "ask")
        source = (HOOKS / "gate.py").read_text()
        self.assertNotIn('"allow"', source)


if __name__ == "__main__":
    unittest.main()
