"""cos_approve.py: the PermissionRequest hook that answers for the owner when the rule says no ask."""

import json
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

HOOKS = Path(__file__).resolve().parents[1] / "plugin" / "hooks"
sys.path.insert(0, str(HOOKS))

import cos_approve  # noqa: E402

ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


def request(command, tool="Bash", **extra):
    return {"tool_name": tool, "tool_input": {"command": command}, "cwd": "/work/acme", "session_id": "s1", **extra}


class CosApproveTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        patcher = mock.patch.object(cos_approve, "state_home", return_value=Path(self.home.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.pre = mock.patch.object(cos_approve, "pre_hook_says_no", return_value=False)
        self.pre_mock = self.pre.start()
        self.addCleanup(self.pre.stop)

    def last_log(self):
        path = Path(self.home.name) / "attention" / "prompts.jsonl"
        return json.loads(path.read_text().splitlines()[-1])

    def test_plain_command_in_class_is_allowed(self):
        for command in ("git -C /work/acme/wt add -A", "git commit -m msg", "git worktree remove /w", "git stash list",
                        "gh pr create --title t --body b", "gh -R acme/app issue close 5", "gh release create v1",
                        "gh run watch 7", "gh repo view", "gh api -X POST repos/acme/app/pulls", "gh search issues x"):
            with self.subTest(command=command):
                self.assertEqual(cos_approve.decide(request(command)), ALLOW)
                self.assertEqual(self.last_log()["decision"], "cos-allow")

    def test_command_that_is_not_one_plain_command_gets_silence(self):
        for command in ("git add . && git commit -m x", "git add .; ls", "git log | head", "git commit -m \"$(cat f)\"",
                        "git log `pwd`", "git log > out", "GITHUB_TOKEN=x gh pr create", "env git status",
                        "sudo git status", "xargs git rm", "git status\nls", "git status &"):
            with self.subTest(command=command):
                self.assertIsNone(cos_approve.decide(request(command)))
                self.assertEqual(self.last_log()["reason"], "not-plain")

    def test_command_outside_the_class_gets_silence(self):
        for command in ("python3 x.py", "bash -c 'git status'", "curl https://example.com", "rm f", "npm test", "terraform apply",
                        "gcloud run deploy", "gh workflow run deploy.yml", "gh secret set X", "gh repo delete a/b",
                        "gh auth login", "gh release delete v1", "gh run delete 1", "git stash", "git stash drop",
                        "git worktree move a b", "git reset --hard", "git clean -fd", "git remote add x y",
                        "git config user.name x", "git -c core.x=1 status", "git"):
            with self.subTest(command=command):
                self.assertIsNone(cos_approve.decide(request(command)))
                self.assertEqual(self.last_log()["reason"], "not-in-class")

    def test_a_gate_or_approvals_ask_leaves_the_prompt_to_the_owner(self):
        for name, reason in (("gate.py", "gate-ask"), ("approvals.py", "approvals-ask")):
            with self.subTest(hook=name):
                self.pre_mock.side_effect = lambda hook, payload, env, name=name: hook == name
                self.assertIsNone(cos_approve.decide(request("git push origin production")))
                self.assertEqual(self.last_log()["reason"], reason)

    def test_both_hooks_run_on_the_same_payload(self):
        cos_approve.decide(request("git status"))
        self.assertEqual([call.args[0] for call in self.pre_mock.call_args_list], ["gate.py", "approvals.py"])
        self.assertEqual({call.args[1]["tool_input"]["command"] for call in self.pre_mock.call_args_list}, {"git status"})

    def test_kill_switch_file_gives_silence(self):
        (Path(self.home.name) / "cos-approve-off").write_text("")
        self.assertIsNone(cos_approve.decide(request("git status")))
        self.assertEqual(self.last_log()["reason"], "kill-switch")

    def test_any_exception_gives_silence(self):
        with mock.patch.object(cos_approve, "program_shape", side_effect=RuntimeError("boom")):
            self.assertIsNone(cos_approve.decide(request("git status")))
        self.assertEqual(self.last_log()["reason"], "error")

    def test_non_bash_tool_is_logged_and_gets_silence(self):
        self.assertIsNone(cos_approve.decide(request("x", tool="Write")))
        self.assertEqual(self.last_log()["reason"], "non-bash")
        self.assertEqual(self.last_log()["tool_name"], "Write")

    def test_pre_hook_failure_means_no(self):
        self.pre.stop()
        self.addCleanup(self.pre.start)
        for failure in (mock.Mock(returncode=1, stdout=""), mock.Mock(returncode=0, stdout="not json"),
                        mock.Mock(returncode=0, stdout=json.dumps({"hookSpecificOutput": {"permissionDecision": "ask"}})),
                        mock.Mock(returncode=0, stdout=json.dumps({"hookSpecificOutput": {"permissionDecision": "deny"}}))):
            with self.subTest(failure=failure.stdout), mock.patch.object(cos_approve.subprocess, "run", return_value=failure):
                self.assertTrue(cos_approve.pre_hook_says_no("gate.py", request("git status"), {}))
        with mock.patch.object(cos_approve.subprocess, "run", side_effect=cos_approve.subprocess.TimeoutExpired("x", 5)):
            self.assertTrue(cos_approve.pre_hook_says_no("gate.py", request("git status"), {}))
        silent = mock.Mock(returncode=0, stdout="")
        with mock.patch.object(cos_approve.subprocess, "run", return_value=silent):
            self.assertFalse(cos_approve.pre_hook_says_no("gate.py", request("git status"), {}))

    def test_log_line_has_the_fields_and_never_the_command(self):
        cos_approve.decide(request("gh api -X POST repos/acme/secret-app/pulls -f title=hunter2", agent_type="software-developer",
                                   ))
        line = self.last_log()
        self.assertEqual(set(line), {"ts", "cwd", "session_id", "agent_type", "tool_name", "shape", "sandbox_off",
                                     "decision", "reason"})
        self.assertEqual((line["shape"], line["agent_type"], line["sandbox_off"]), ("gh api POST", "software-developer", False))
        self.assertTrue(line["ts"].endswith("Z"))
        text = (Path(self.home.name) / "attention" / "prompts.jsonl").read_text()
        for secret in ("hunter2", "secret-app", "repos/"):
            self.assertNotIn(secret, text)

    def test_log_records_sandbox_off_and_main_agent(self):
        payload = request("git status")
        payload["tool_input"]["dangerouslyDisableSandbox"] = True
        cos_approve.decide(payload)
        self.assertEqual((self.last_log()["sandbox_off"], self.last_log()["agent_type"]), (True, "main"))

    def test_api_method_defaults(self):
        self.assertEqual(cos_approve.api_method(["repos/a/b"]), "GET")
        self.assertEqual(cos_approve.api_method(["repos/a/b", "-f", "x=1"]), "POST")
        self.assertEqual(cos_approve.api_method(["--method", "delete", "repos/a/b"]), "DELETE")
        self.assertEqual(cos_approve.api_method(["-XPATCH", "repos/a/b"]), "PATCH")

    def test_log_file_is_private_and_a_write_failure_changes_nothing(self):
        cos_approve.decide(request("git status"))
        mode = stat.S_IMODE((Path(self.home.name) / "attention" / "prompts.jsonl").stat().st_mode)
        self.assertEqual(mode, 0o600)
        with mock.patch.object(cos_approve.os, "open", side_effect=OSError("full")):
            self.assertEqual(cos_approve.decide(request("git status")), ALLOW)


if __name__ == "__main__":
    unittest.main()
