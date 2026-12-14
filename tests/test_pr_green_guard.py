"""The PR green guard denies a merge or release question about a PR whose checks are not green."""

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


HOOK_DIR = Path(__file__).resolve().parents[1] / "plugin" / "hooks"
sys.path.insert(0, str(HOOK_DIR))
import pr_green_guard  # noqa: E402


def question(text="Merge PR 42 into main?", options=("Merge", "Wait")):
    return {"question": text, "header": "Merge", "options": [{"label": o, "description": ""} for o in options]}


def gh_result(checks):
    return subprocess.CompletedProcess([], 0, stdout=json.dumps(checks), stderr="")


class PrGreenGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("# Status\n")

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, *questions, gh=None, **extra):
        payload = {"tool_input": {"questions": list(questions)}, "cwd": str(self.project), **extra}
        out = io.StringIO()
        with mock.patch.object(pr_green_guard.subprocess, "run", **({"return_value": gh} if not isinstance(
                gh, BaseException) else {"side_effect": gh})) as run, \
                mock.patch("sys.stdin", io.StringIO(json.dumps(payload))), mock.patch("sys.stdout", out):
            code = pr_green_guard.main()
        self.assertEqual(code, 0)
        return out.getvalue(), run

    def test_mention_forms_are_parsed(self):
        for text in ("Merge #42?", "merge PR 42?", "Release PR #42 now", "approve https://github.com/o/r/pull/42"):
            self.assertEqual(pr_green_guard.mentioned_prs([question(text)]), ["42"], text)

    def test_pr_without_action_word_or_action_without_pr_is_ignored(self):
        self.assertEqual(pr_green_guard.mentioned_prs([question("Status of PR 42?", options=("Yes", "No"))
                                                      | {"header": "Status"}]), [])
        self.assertEqual(pr_green_guard.mentioned_prs([question("Merge the branch?")]), [])

    def test_option_text_counts(self):
        q = question("Ready?", options=("Merge #7", "Wait"))
        self.assertEqual(pr_green_guard.mentioned_prs([q]), ["7"])

    def test_green_checks_pass_and_gh_runs_with_an_argument_list(self):
        out, run = self.run_hook(question(), gh=gh_result([{"name": "unit", "state": "SUCCESS", "bucket": "pass"},
                                                           {"name": "lint", "state": "SKIPPED", "bucket": "skipping"}]))
        self.assertEqual(out, "")
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["gh", "pr", "checks", "42", "--json", "name,state,bucket"])
        self.assertEqual(kwargs["timeout"], 20)
        self.assertNotIn("shell", kwargs)

    def test_failing_and_pending_checks_deny_naming_them(self):
        out, _ = self.run_hook(question(), gh=gh_result([
            {"name": "unit", "state": "FAILURE", "bucket": "fail"},
            {"name": "e2e", "state": "PENDING", "bucket": "pending"},
            {"name": "lint", "state": "SUCCESS", "bucket": "pass"}]))
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertEqual(decision["permissionDecisionReason"],
                         "PR #42 has 2 checks not green (unit, e2e). "
                         "Fix or quarantine the failing part, wait for green, then ask.")

    def test_gh_failures_pass(self):
        for failure in (FileNotFoundError("gh"), subprocess.TimeoutExpired("gh", 20),
                        subprocess.CompletedProcess([], 1, stdout="", stderr="no pull request found")):
            out, _ = self.run_hook(question(), gh=failure)
            self.assertEqual(out, "")

    def test_subagent_and_non_factory_project_are_ignored(self):
        red = gh_result([{"name": "unit", "bucket": "fail"}])
        out, run = self.run_hook(question(), gh=red, agent_id="a1")
        self.assertEqual((out, run.called), ("", False))
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        out, run = self.run_hook(question(), gh=red, cwd=other.name)
        self.assertEqual((out, run.called), ("", False))

    def test_malformed_payload_passes(self):
        with mock.patch("sys.stdin", io.StringIO("nope")):
            self.assertEqual(pr_green_guard.main(), 0)


if __name__ == "__main__":
    unittest.main()
