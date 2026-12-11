"""cos_approve.py: the PermissionRequest hook that answers for the owner when the rule says no ask.

Each test gets a real throwaway factory project (docs/factory/status.md, a git repo whose origin is acme/app) so the
project, clean-repo and push-target checks run for real. gate.py and approvals.py are faked as silent unless a test
says otherwise. Regression cases name the finding of docs/reviews/T-COS-1-security.md they come from.
"""

import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HOOKS = Path(__file__).resolve().parents[1] / "plugin" / "hooks"
sys.path.insert(0, str(HOOKS))

import cos_approve  # noqa: E402

ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


def git(repo, *args):
    done = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
                           "-c", "commit.gpgsign=false", *args],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


def make_repo(path, origin, factory=True):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "remote", "add", "origin", origin)
    if factory:
        (path / "docs" / "factory").mkdir(parents=True)
        (path / "docs" / "factory" / "status.md").write_text("# Status\n")
    return path


class CosApproveBase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(os.path.realpath(temp.name))
        self.home = self.base / "home"
        self.home.mkdir()
        self.project = make_repo(self.base / "acme", "https://github.com/acme/app.git")
        (self.project / "docs" / "body.md").write_text("body\n")
        self.outside = self.base / "elsewhere"
        self.outside.mkdir()
        (self.outside / "credentials").write_text("secret\n")
        self.env = {"PATH": os.environ["PATH"]}
        for name, value in (("state_home", self.home), ("user_settings", self.home / "settings.json"),
                            ("scratch_roots", set())):
            patcher = mock.patch.object(cos_approve, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.pre = mock.patch.object(cos_approve, "pre_hook_says_no", return_value=False)
        self.pre_mock = self.pre.start()
        self.addCleanup(self.pre.stop)

    def request(self, command, tool="Bash", cwd=None, sandbox_off=False, **extra):
        tool_input = {"command": command}
        if sandbox_off:
            tool_input["dangerouslyDisableSandbox"] = True
        return {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.project), "session_id": "s1",
                **extra}

    def decide(self, command, **kwargs):
        env = kwargs.pop("env", self.env)
        return cos_approve.decide(self.request(command, **kwargs), env)

    def last_log(self):
        path = self.home / "attention" / "prompts.jsonl"
        return json.loads(path.read_text().splitlines()[-1])

    def assert_silent(self, commands, reason, **kwargs):
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.decide(command, **kwargs))
                self.assertEqual(self.last_log()["reason"], reason)


class CosApproveTests(CosApproveBase):
    def test_plain_command_in_class_is_allowed(self):
        for command in ("git -C docs add -A", "git commit -m msg", "git worktree remove /w", "git stash list",
                        "gh pr create --title t --body b", "gh -R acme/app issue close 5", "gh release create v1",
                        "gh run watch 7", "gh repo view", "gh api -X POST repos/acme/app/pulls", "gh search issues x",
                        "git push origin feature-x", "git switch -c feature-y", "git branch -D feature/x",
                        "git fetch origin", "git status -s", "git log -S needle"):
            with self.subTest(command=command):
                self.assertEqual(self.decide(command), ALLOW)
                self.assertEqual(self.last_log()["decision"], "cos-allow")

    def test_command_that_is_not_one_plain_command_gets_silence(self):
        self.assert_silent(("git add . && git commit -m x", "git add .; ls", "git log | head",
                            "git commit -m \"$(cat f)\"", "git log `pwd`", "git log > out",
                            "GITHUB_TOKEN=x gh pr create", "env git status", "sudo git status", "xargs git rm",
                            "git status\nls", "git status &"), "not-plain")

    def test_command_outside_the_class_gets_silence(self):
        self.assert_silent(("python3 x.py", "bash -c 'git status'", "curl https://example.com", "rm f", "npm test",
                            "terraform apply", "gcloud run deploy", "gh workflow run deploy.yml", "gh secret set X",
                            "gh repo delete a/b", "gh auth login", "gh release delete v1", "gh run delete 1",
                            "git stash", "git stash drop", "git worktree move a b", "git reset --hard",
                            "git clean -fd", "git remote add x y", "git config user.name x", "git -c core.x=1 status",
                            "git -C docs -c core.x=1 status", "git"), "not-in-class")

    def test_m2_run_rerun_is_out_of_the_class(self):
        self.assert_silent(("gh run rerun 12345", "gh run rerun 12345 --failed"), "not-in-class")

    def test_a_gate_or_approvals_ask_leaves_the_prompt_to_the_owner(self):
        for name, reason in (("gate.py", "gate-ask"), ("approvals.py", "approvals-ask")):
            with self.subTest(hook=name):
                self.pre_mock.side_effect = lambda hook, payload, env, name=name: hook == name
                self.assertIsNone(self.decide("git push origin production-x"))
                self.assertEqual(self.last_log()["reason"], reason)

    def test_both_hooks_run_on_the_same_payload(self):
        self.decide("git status")
        self.assertEqual([call.args[0] for call in self.pre_mock.call_args_list], ["gate.py", "approvals.py"])
        self.assertEqual({call.args[1]["tool_input"]["command"] for call in self.pre_mock.call_args_list},
                         {"git status"})

    def test_kill_switch_file_gives_silence(self):
        (self.home / "cos-approve-off").write_text("")
        self.assert_silent(("git status",), "kill-switch")

    def test_any_exception_gives_silence(self):
        with mock.patch.object(cos_approve, "program_shape", side_effect=RuntimeError("boom")):
            self.assert_silent(("git status",), "error")

    def test_non_bash_tool_is_logged_and_gets_silence(self):
        self.assertIsNone(self.decide("x", tool="Write"))
        self.assertEqual((self.last_log()["reason"], self.last_log()["tool_name"]), ("non-bash", "Write"))

    def test_api_method_defaults(self):
        self.assertEqual(cos_approve.api_method(["repos/a/b"]), "GET")
        self.assertEqual(cos_approve.api_method(["repos/a/b", "-f", "x=1"]), "POST")
        self.assertEqual(cos_approve.api_method(["--method", "delete", "repos/a/b"]), "DELETE")
        self.assertEqual(cos_approve.api_method(["-XPATCH", "repos/a/b"]), "PATCH")


class PreHookTests(CosApproveBase):
    def setUp(self):
        super().setUp()
        self.pre.stop()
        self.addCleanup(self.pre.start)

    def test_pre_hook_failure_means_no(self):
        for failure in (mock.Mock(returncode=1, stdout=""), mock.Mock(returncode=0, stdout="not json"),
                        mock.Mock(returncode=0, stdout=json.dumps({"hookSpecificOutput": {"permissionDecision": "ask"}})),
                        mock.Mock(returncode=0, stdout=json.dumps({"hookSpecificOutput": {"permissionDecision": "deny"}}))):
            with self.subTest(failure=failure.stdout), mock.patch.object(cos_approve.subprocess, "run",
                                                                         return_value=failure):
                self.assertTrue(cos_approve.pre_hook_says_no("gate.py", self.request("git status"), {}))
        silent = mock.Mock(returncode=0, stdout="")
        with mock.patch.object(cos_approve.subprocess, "run", return_value=silent):
            self.assertFalse(cos_approve.pre_hook_says_no("gate.py", self.request("git status"), {}))

    def test_f2_a_hung_pre_hook_is_cut_off_by_the_timeout_and_means_no(self):
        hooks = self.base / "hooks"
        hooks.mkdir()
        (hooks / "gate.py").write_text("import time\ntime.sleep(30)\n")
        started = time.monotonic()
        with mock.patch.object(cos_approve, "HOOKS", hooks), mock.patch.object(cos_approve, "HOOK_TIMEOUT", 0.5):
            self.assertTrue(cos_approve.pre_hook_says_no("gate.py", self.request("git status"), self.env))
        self.assertLess(time.monotonic() - started, 10)


class FactoryScopeTests(CosApproveBase):
    """B1 and M1: only a factory project, and every -C folder inside it or one of its worktrees."""

    def setUp(self):
        super().setUp()
        self.foreign = make_repo(self.base / "nf", "https://github.com/someorg/prodapp.git", factory=False)

    def test_b1_non_factory_cwd_gets_silence(self):
        self.assert_silent(("git push --force origin main", "git push origin --delete main", "git push --mirror origin",
                            "git branch -D main", "gh issue delete 5", "gh issue transfer 5 other/repo",
                            "gh api -X DELETE repos/someorg/prodapp",
                            "gh api repos/someorg/prodapp/dispatches -f event_type=deploy-prod",
                            "gh pr merge 5 --admin --squash", "gh issue create -R foreign/repo", "git status"),
                           "not-factory", cwd=self.foreign)

    def test_b1_workspace_folder_holding_a_factory_project_is_not_a_factory_cwd(self):
        self.assert_silent(("git status",), "not-factory", cwd=self.base)

    def test_b1_factory_agent_outside_a_factory_project_gets_silence(self):
        self.assert_silent(("git status",), "not-factory", cwd=self.foreign, agent_type="software-factory:team-lead")

    def test_m1_git_c_outside_the_project_gets_silence(self):
        self.assert_silent((f"git -C {self.foreign} push origin feature-x", "git -C /tmp push origin feature-x",
                            "git -C ../nf push origin feature-x"), "outside-project")

    def test_m1_git_c_into_a_worktree_of_the_project_is_allowed(self):
        git(self.project, "commit", "-q", "--allow-empty", "-m", "base")
        worktree = self.base / "wt"
        git(self.project, "worktree", "add", "-q", "-b", "wt", str(worktree))
        self.assertEqual(self.decide(f"git -C {worktree} status"), ALLOW)

    def test_m1_push_must_go_to_origin_with_trusted_push_urls(self):
        git(self.project, "remote", "add", "upstream", "https://github.com/someorg/prodapp.git")
        self.assert_silent(("git push upstream feature-x", "git push https://github.com/acme/app feature-x",
                            "git push"), "push-target")
        for urls in (["https://github.com/someorg/prodapp.git"],
                     ["https://github.com/acme/app.git", "https://github.com/someorg/prodapp.git"],
                     ["https://evil.example/github.com/acme/app.git"]):
            with self.subTest(urls=urls):
                git(self.project, "config", "--replace-all", "remote.origin.pushurl", urls[0])
                for url in urls[1:]:
                    git(self.project, "config", "--add", "remote.origin.pushurl", url)
                self.assert_silent(("git push origin feature-x",), "push-target")


class GitSafetyTests(CosApproveBase):
    """B2 and m1."""

    def test_b2_flags_that_run_other_code_get_silence(self):
        self.assert_silent(("git rebase --exec /bin/x HEAD~1", "git rebase -x 'touch a' HEAD~1",
                            "git rebase --exe=/bin/x HEAD~1", "git rebase -ix true HEAD~1",
                            "git fetch --upload-pack=/bin/x /some/repo", "git fetch --upload-p=/bin/x origin",
                            "git pull --upload-pack=/bin/x /some/repo", "git push --receive-pack=/bin/x origin f",
                            "git merge -s evil feature-x", "git merge --strategy=evil feature-x",
                            "git diff --ext-diff", "git show --textconv HEAD", "git commit -S -m x",
                            "git commit --gpg-sign=k -m x", "git commit --template=t", "git log --exec-path=/x"),
                           "exec-flag")

    def test_b2_unclean_repo_gets_silence_with_the_sandbox_off_or_for_network_commands(self):
        setups = {
            "hook file": lambda: (self.project / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n"),
            "core.hooksPath": lambda: git(self.project, "config", "core.hooksPath", ".husky"),
            "core.fsmonitor": lambda: git(self.project, "config", "core.fsmonitor", "/bin/x"),
            "alias": lambda: git(self.project, "config", "alias.st", "!/bin/x"),
            "textconv": lambda: git(self.project, "config", "diff.bin.textconv", "/bin/x"),
            "filter": lambda: git(self.project, "config", "filter.x.smudge", "/bin/x"),
            "credential helper": lambda: git(self.project, "config", "credential.helper", "/bin/x"),
        }
        for name, make_unclean in setups.items():
            with self.subTest(setup=name):
                self.setUp()
                make_unclean()
                self.assert_silent(("git status", "git commit -m x"), "unclean-repo", sandbox_off=True)
                self.assert_silent(("git push origin feature-x", "git fetch origin", "git pull origin feature-x"),
                                   "unclean-repo")
                self.assertEqual(self.decide("git commit -m x"), ALLOW)  # the sandbox still holds it

    def test_b2_clean_repo_with_known_credential_helpers_is_allowed_with_the_sandbox_off(self):
        for helper in ("osxkeychain", "store", "!gh auth git-credential", "!/usr/local/bin/gh auth git-credential"):
            with self.subTest(helper=helper):
                git(self.project, "config", "credential.helper", helper)
                self.assertEqual(self.decide("git status", sandbox_off=True), ALLOW)

    def test_m1_local_moves_of_a_protected_branch_get_silence(self):
        self.assert_silent(("git branch -f main HEAD~3", "git branch -D main", "git branch -d develop",
                            "git branch -M feature-x main", "git branch -m newname", "git branch --force dev x",
                            "git checkout -B main", "git checkout -Bmain", "git switch -C main",
                            "git switch --force-create=production", "git fetch origin +HEAD:main",
                            "git fetch origin feature:main", "git fetch origin x:refs/heads/develop",
                            "git pull origin +x:y"), "protected-branch")


class GhSafetyTests(CosApproveBase):
    """B3 and M3."""

    def test_b3_file_arguments_outside_the_project_get_silence(self):
        secret = self.outside / "credentials"
        (self.project / ".env").write_text("K=v\n")
        (self.project / "link.md").symlink_to(secret)
        self.assert_silent((f"gh issue create -t x --body-file {secret}", f"gh issue comment 1 --body-file={secret}",
                            f"gh pr comment 1 -F {secret}", f"gh pr comment 1 -F{secret}",
                            f"gh release create v9.9.9 {secret}", f"gh release create v9.9.9 {secret}#label",
                            f"gh release create v9.9.9 --notes-file {secret}",
                            f"gh api repos/acme/app/issues -F body=@{secret}",
                            f"gh api repos/acme/app/issues --field=body=@{secret}",
                            f"gh api repos/acme/app/issues --input {secret}",
                            "gh issue create -t x --body-file -", "gh api repos/acme/app/issues --input -",
                            "gh issue create -t x --body-file .env", "gh pr comment 1 --body-file link.md",
                            "gh pr comment 1 --body-file docs", "gh pr comment 1 --body-file missing.md",
                            "gh issue create -t x --body-file"), "file-arg")

    def test_b3_regular_files_inside_the_project_or_scratch_are_allowed(self):
        scratch = self.base / "claude-scratch"
        (scratch / "s").mkdir(parents=True)
        (scratch / "s" / "body.md").write_text("b\n")
        (self.project / ".software-factory-tmp").mkdir()
        (self.project / ".software-factory-tmp" / "b.md").write_text("b\n")
        with mock.patch.object(cos_approve, "scratch_roots", return_value={scratch}):
            for command in ("gh issue create -t x --body-file docs/body.md",
                            f"gh pr comment 1 -F {self.project}/docs/body.md",
                            "gh release create v1 docs/body.md#notes", "gh api repos/acme/app/issues -F body=@docs/body.md",
                            "gh api repos/acme/app/issues -f title=x -F n=5",
                            f"gh issue comment 1 --body-file {scratch}/s/body.md",
                            "gh issue comment 1 --body-file .software-factory-tmp/b.md"):
                with self.subTest(command=command):
                    self.assertEqual(self.decide(command), ALLOW)

    def test_m3_hostname_flag_or_host_variables_get_silence(self):
        self.assert_silent(("gh api --hostname github.com.attacker.example user", "gh api --hostname=x.example user",
                            "gh issue list --hostname x.example"), "gh-host")
        for name in ("GH_HOST", "GH_ENTERPRISE_TOKEN"):
            with self.subTest(variable=name):
                self.assert_silent(("gh issue list",), "gh-host", env={**self.env, name: "x"})


class AskRuleTests(CosApproveBase):
    """m3: the user's and the project's own ask rules keep their dialog."""

    def test_user_ask_rule_gets_silence(self):
        (self.home / "settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash(git push:*)"]}}))
        self.assert_silent(("git push origin feature-x",), "user-ask-rule")
        self.assertEqual(self.decide("git status"), ALLOW)

    def test_project_local_ask_rule_and_bare_bash_rule_get_silence(self):
        (self.project / ".claude").mkdir()
        (self.project / ".claude" / "settings.local.json").write_text(
            json.dumps({"permissions": {"ask": ["Bash(gh release:*)"]}}))
        self.assert_silent(("gh release create v1",), "user-ask-rule", cwd=self.project / "docs")
        (self.project / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash"]}}))
        self.assert_silent(("git status",), "user-ask-rule")

    def test_unreadable_settings_give_silence(self):
        (self.home / "settings.json").write_text("{not json")
        self.assert_silent(("git status",), "error")


class LogTests(CosApproveBase):
    """m2: the log is private, never followed through a link, and holds only fixed words."""

    def test_log_line_has_the_fields_and_never_the_command(self):
        self.decide("gh api -X POST repos/acme/secret-app/pulls -f title=hunter2", agent_type="software-developer")
        line = self.last_log()
        self.assertEqual(set(line), {"ts", "cwd", "session_id", "agent_type", "tool_name", "shape", "sandbox_off",
                                     "decision", "reason"})
        self.assertEqual((line["shape"], line["agent_type"], line["sandbox_off"]),
                         ("gh api POST", "software-developer", False))
        self.assertTrue(line["ts"].endswith("Z"))
        text = (self.home / "attention" / "prompts.jsonl").read_text()
        for secret in ("hunter2", "secret-app", "repos/"):
            self.assertNotIn(secret, text)

    def test_log_records_sandbox_off_and_main_agent(self):
        self.decide("git status", sandbox_off=True)
        self.assertEqual((self.last_log()["sandbox_off"], self.last_log()["agent_type"]), (True, "main"))

    def test_m2_shape_words_outside_the_vocabulary_become_other(self):
        for command, shape in (("gh api -X SECRETNAME repos/a/b", "gh api other"),
                               ("gh release frobnicate-private", "gh release other"),
                               ("/opt/private-tool/deploy-acme", "other"), ("gh run rerun 1", "gh run other"),
                               ("git worktree secret-name", "git worktree other")):
            with self.subTest(command=command):
                self.decide(command)
                self.assertEqual(self.last_log()["shape"], shape)
        self.decide("x", tool="mcp__private__thing")
        self.assertEqual(self.last_log()["shape"], "other")

    def test_m2_log_is_never_written_through_a_symlink(self):
        target = self.base / "target.txt"
        target.write_text("")
        (self.home / "attention").mkdir()
        (self.home / "attention" / "prompts.jsonl").symlink_to(target)
        self.assertEqual(self.decide("git status"), ALLOW)
        self.assertEqual(target.read_text(), "")

    def test_log_file_is_private_and_a_write_failure_changes_nothing(self):
        self.decide("git status")
        mode = stat.S_IMODE((self.home / "attention" / "prompts.jsonl").stat().st_mode)
        self.assertEqual(mode, 0o600)
        with mock.patch.object(cos_approve.os, "open", side_effect=OSError("full")):
            self.assertEqual(self.decide("git status"), ALLOW)


if __name__ == "__main__":
    unittest.main()
