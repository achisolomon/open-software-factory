"""Tests for `Approvals: no-wait` (owner_policy.py) beyond the approval matrix: opting in, work that would be lost, who may
deploy, tags that deploy, MCP tools, questions, the owner inbox, and faults. Nothing real runs (see test_approvals_hook.py)."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_approvals_hook as tah  # noqa: E402
from test_owner_approval_matrix import NW_NONPROD, NW_PROD, PIN  # noqa: E402

import approvals  # noqa: E402
import gate  # noqa: E402
import owner_policy  # noqa: E402

INBOX = tah.ROOT / "plugin" / "scripts" / "owner-inbox"
SECRET = "ghp_" + "a1B2" * 9


class NoWaitFixture(tah.ProjectFixture):
    def setUp(self):
        super().setUp()
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        self.env = {**self.env, "SOFTWARE_FACTORY_HOME": state.name}
        self.git("remote", "set-url", "origin", "https://github.com/acme/app.git")
        self.git("checkout", "-q", "-f", "main")
        self.opt_in()
        self.set_view(tah.pr_view(url="https://github.com/acme/app/pull/12"))

    def opt_in(self, mode="no-wait", prod=NW_PROD, nonprod=NW_NONPROD, **kwargs):
        self.write_facts(self.facts_text(prod, nonprod, mode), **kwargs)

    def gate(self, command, **kwargs):
        """("go" | "ask" | class, reason) of gate.py for one Bash command."""
        return self.verdict(self.run_hook("gate.py", command, session_id="s1", **kwargs))

    def verdict(self, done):
        decision = tah.decision_of(done)
        if decision is None:
            return "go", ""
        reason = tah.reason_of(done)
        found = next((kind for kind in owner_policy.HELD if f"[{kind}]" in reason), decision)
        return (found if decision == "deny" else decision), reason

    def assert_gate(self, command, expected, **kwargs):
        found, reason = self.gate(command, **kwargs)
        self.assertEqual(found, expected, f"{command}: {reason}")
        return reason

    def hook(self, name, payload):
        done = subprocess.run([sys.executable, str(tah.HOOKS / name)], input=json.dumps(payload), capture_output=True,
                              text=True, env=self.env, timeout=60)
        return json.loads(done.stdout) if done.stdout.strip() else None

    def inbox(self, *args):
        return subprocess.run([sys.executable, str(INBOX), *args], capture_output=True, text=True, env=self.env).stdout


class OptInTests(NoWaitFixture):
    LOCAL, EXTERNAL = "git stash clear", "gh secret set X"

    def test_only_a_readable_no_wait_line_opts_in(self):
        cases = {"prod-only": self.facts_text(NW_PROD.split(", env")[0], "branch:dev"),
                 "all": self.facts_text("branch:main", "branch:dev", "all"),
                 "missing line": "- Prod targets: branch:main\n- Non-prod targets: branch:dev\n",
                 "prose": self.facts_text("branch:main", "branch:dev", "no-wait, mostly"),
                 "twice": self.facts_text("branch:main", "branch:dev", "no-wait") + "- Approvals: no-wait\n",
                 "unreadable targets": self.facts_text("main is prod", "branch:dev", "no-wait"),
                 "no Prod line": "- Approvals: no-wait\n- Non-prod targets: branch:dev\n"}
        for case, facts in cases.items():
            with self.subTest(case=case):
                self.write_facts(facts)
                self.assert_gate(self.EXTERNAL, "ask")
        (self.project / tah.FACTS).unlink()
        self.assert_gate(self.EXTERNAL, "ask")

    def test_the_new_kinds_stay_unknown_under_prod_only(self):
        for entry in ("env:dev", "host:dev.example.com"):
            with self.subTest(entry=entry), self.assertRaises(approvals.Prod):
                approvals.parse_facts(self.facts_text("branch:main", entry))
        self.assertEqual(approvals.parse_facts(self.facts_text("branch:main", "cmd:x")).nonprod, [])

    def test_a_working_copy_alone_frees_nothing(self):
        opted_in = self.facts_text(NW_PROD, NW_NONPROD, "no-wait")
        self.write_facts(opted_in, github=self.facts_text("branch:main", "branch:dev"))
        for command in ("git push origin HEAD:dev", "gh variable set X --env dev --body y",
                        "firebase deploy --project example-web-dev"):
            with self.subTest(command=command):
                self.assert_gate(command, "production")

    def test_a_github_failure_denies_and_never_asks(self):
        for command in (PIN, "gh variable set X --env dev --body y", "git push origin HEAD:dev"):
            with self.subTest(command=command):
                self.assert_gate(command, "rewrite", env={"FAKE_GH_DEFAULT_FAIL": "1"})

    def test_a_workspace_that_is_no_git_repo_can_still_prove_a_merge(self):
        with tempfile.TemporaryDirectory(dir=self.base) as folder:
            outer = Path(folder)
            env = {"CLAUDE_PROJECT_DIR": str(outer)}
            with mock.patch.object(approvals, "no_wait_workspace", wraps=approvals.no_wait_workspace):
                deadline = approvals.Deadline(5)
                # the checkout of this repo is above the fixture, so the folder itself counts as inside a git repo
                self.assertFalse(approvals.no_wait_workspace(str(outer), self.project, self.env, deadline))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(os.path.realpath(folder)) / "app"
            subprocess.run(["git", "clone", "-q", str(self.project), str(root)], check=True, capture_output=True)
            self.git("remote", "set-url", "origin", "https://github.com/acme/app.git", cwd=root)
            env = {**self.env, "CLAUDE_PROJECT_DIR": folder}
            words = approvals.single_simple_command(PIN)
            self.assertEqual(approvals.classify(words, str(root), env, {}), (
                "non-prod", "merge into `dev`, a non-prod branch, with the head pinned"))
            (root / tah.FACTS).write_text(self.facts_text(tah.DEFAULT_PROD, tah.DEFAULT_NONPROD))
            self.assertEqual(approvals.classify(words, str(root), env, {})[0], "prod")  # prod-only: as before


class SaveFirstTests(NoWaitFixture):
    def setUp(self):
        super().setUp()
        (self.project / ".git" / "info" / "exclude").write_text(".claude/\nnode_modules/\n.env\n")
        self.fresh = self.git("rev-parse", "HEAD")

    def commit(self, cwd, name="new.txt"):
        (cwd / name).write_text("work\n")
        self.git("add", "-A", cwd=cwd)
        self.git("commit", "-q", "-m", "work", cwd=cwd)

    def test_reset_and_checkout_go_only_on_a_clean_tree(self):
        status = self.project / "docs/factory/status.md"
        before = status.read_text()
        for command in ("git reset --hard", "git checkout -- .", "git restore .", "git checkout -f main"):
            with self.subTest(command=command):
                self.assert_gate(command, "go")
                status.write_text("changed\n")
                self.assert_gate(command, "save")
                status.write_text(before)
        self.assert_gate("cd docs && git reset --hard", "rewrite")

    def test_reset_to_another_commit_needs_pushed_commits(self):
        tree = self.worktree()
        self.assert_gate("git reset --hard HEAD~1", "go", cwd=tree)
        self.commit(tree)
        self.assert_gate("git reset --hard HEAD~1", "save", cwd=tree)

    def test_clean_goes_only_when_it_deletes_nothing(self):
        self.assert_gate("git clean -fd", "go")
        (self.project / "note.txt").write_text("x")
        try:
            self.assert_gate("git clean -fd", "save")
        finally:
            (self.project / "note.txt").unlink()

    def test_worktree_and_branch_with_unpushed_work_stay(self):
        tree = self.worktree()
        for command in (f"git worktree remove {tree}", f"git worktree remove --force {tree}", f"git branch -D {tree.name}"):
            with self.subTest(command=command, state="pushed"):
                self.assert_gate(command, "go")
        self.commit(tree)
        for command in (f"git worktree remove {tree}", f"git worktree remove --force {tree}", f"git branch -D {tree.name}"):
            with self.subTest(command=command, state="unpushed"):
                self.assert_gate(command, "save")
        self.assert_gate("git branch -D main", "irreversible")

    def test_a_dirty_worktree_stays(self):
        tree = self.worktree()
        (tree / "draft.txt").write_text("x")
        self.assert_gate(f"git worktree remove --force {tree}", "save")

    def test_stash(self):
        self.assert_gate("git stash clear", "go")
        (self.project / "docs/factory/status.md").write_text("changed\n")
        self.git("stash")
        try:
            self.assert_gate("git stash drop", "save")
        finally:
            self.git("stash", "clear")

    def test_rm_rf(self):
        for name, content in (("node_modules/x/a.js", ""), ("notes/a.md", "x"), ("mixed/node_modules/a.js", ""),
                              ("mixed/.env", "x")):
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        try:
            for target, expected in (("node_modules", "go"), ("notes", "save"), ("mixed", "save"), ("infra", "go"),
                                     (".claude", "save"), ("*", "rewrite"), ("$X", "rewrite"), ("..", "save"),
                                     ("not-there", "go")):
                with self.subTest(target=target):
                    self.worktree() if target == ".claude" else None
                    self.assert_gate(f"rm -rf {target}", expected)
            self.assert_gate("rm -rf node_modules && npm ci", "go")
            self.assert_gate("cd docs && rm -rf node_modules", "rewrite")
        finally:
            for name in ("node_modules/x/a.js", "notes/a.md", "mixed/node_modules/a.js", "mixed/.env"):
                (self.project / name).unlink()


class RoleAndTagTests(NoWaitFixture):
    def as_agent(self, name):
        return {"agent_id": "a1", "agent_type": f"software-factory:{name}"}

    def test_only_devops_deploys_and_no_subagent_merges(self):
        apply = f"terraform -chdir={self.project}/infra/dev apply"
        self.assert_gate(apply, "go", **self.as_agent("devops-engineer"))
        self.assert_gate(apply, "rewrite", **self.as_agent("developer"))
        self.assert_gate(PIN, "rewrite", **self.as_agent("devops-engineer"))
        self.assert_gate("git push origin feature/x", "go", **self.as_agent("developer"))
        self.assert_gate("git push origin dev", "rewrite", **self.as_agent("developer"))

    def test_a_tag_goes_unless_a_workflow_deploys_on_it(self):
        self.git("tag", "-f", "v1.0.0")
        self.assert_gate("gh release create v1.0.0", "go")
        for text in ("on:\n  push:\n    tags: ['v*']\n", "on: [push, release]\n", '"on":\n  release:\n    types: [published]\n',
                     "on: push\njobs:\n  a:\n    if: startsWith(github.ref, 'refs/tags/')\n"):
            with self.subTest(text=text):
                self.workflow(text)
                for command in ("gh release create v1.0.0", "git push origin v1.0.0"):
                    self.assert_gate(command, "production")
        self.workflow("on:\n  push:\n    branches: [dev]\njobs:\n  release-notes:\n    steps: []\n")
        self.assert_gate("gh release create v1.0.0", "go")
        self.workflow("on:\n  push:\n    tags: ['v*']\n")
        self.opt_in(nonprod=NW_NONPROD + ", tag:v*")
        self.assert_gate("gh release create v1.0.0", "go")

    def workflow(self, text):
        path = self.project / ".github/workflows/x.yml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        self.git("add", "-A", ".github")
        self.git("commit", "-q", "--allow-empty", "-m", "workflow")
        self.git("tag", "-f", "v1.0.0")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")


class BypassTests(NoWaitFixture):
    """Forms that must never let a production action through."""

    def test_production_forms_are_held(self):
        self.set_view(tah.pr_view(url="https://github.com/acme/app/pull/12", baseRefName="production"))
        for command in (
                f"true; {PIN}", f"{PIN} &", f"({PIN})", f"{{ {PIN}; }}", f"if true; then {PIN}; fi", f"env A=1 {PIN}",
                f"nohup {PIN}", f"timeout 5 {PIN}", f'eval "{PIN}"', f"sh -c '{PIN}'", f"bash <<'X'\n{PIN}\nX",
                f"bash <<< '{PIN}'", f"echo '{PIN}' | sh", f"x=$({PIN})", f"`{PIN}`", "g=gh; $g pr merge 12",
                "gh pr $V 12", "gh 'pr' \"merge\" 12", "/usr/bin/gh pr merge 12", "command gh pr merge 12", "gh -R acme/app pr merge 12",
                PIN + " --admin", PIN + " --auto", "gh mm 12", "find . -name x -exec gh pr merge 12 \\;",
                "gh api --method=PUT repos/acme/app/pulls/12/merge", "gh api -XPUT /repos/acme/app/pulls/12/merge",
                "gh api repos/acme/app/merges -f base=production -f head=x",
                "gh api -X PATCH repos/acme/app/git/refs/heads/production -f sha=x",
                "gh api -X PUT repos/acme/app/contents/a -f branch=production", "gh api graphql --input q.json",
                "gh api repos/acme/app/dispatches -f event_type=deploy", "gh run rerun 5", "gh run rerun 5 -R acme/app",
                "gh workflow run prod.yml", "gh pr update-branch 12", "gh pr edit 12 --base production",
                "gh pr edit 12 -Bproduction", "git -C . push origin production", "git push origin HEAD:production",
                "git push origin HEAD:refs/heads/production", "git push origin HEAD:heads/prod-eu", "git push --all origin",
                "git push --mirror origin", "git push https://github.com/acme/app production", "git push origin 'prod*'",
                "git -c remote.origin.push=HEAD:production push origin", "git --git-dir=x push origin feature/x",
                "GIT_DIR=x git push origin feature/x", "git push origin $B", "git push origin HEAD", "git push origin @",
                "git push --repo=origin production", "git push origin feature/x production",
                "git config alias.p 'push origin production'", "git update-ref refs/remotes/origin/HEAD x && git push origin main",
                "vercel --prod", "npx vercel@latest --prod", "vercel --target production", "vercel alias set a b",
                "firebase use prod && firebase deploy", "FIREBASE_TOKEN=x firebase deploy --project example-web-dev",
                "gcloud --project p run deploy web", "gcloud beta run services update web", "aws ecs update-service --service x",
                "aws s3 sync . s3://b", "kubectl --context live apply -f x", "helm upgrade x y", "heroku ps:scale web=2",
                "ansible-playbook site.yml", "terraform workspace delete x", "terraform apply", "tofu destroy",
                "ssh web1 deploy.sh", "ssh web1 'cat a; rm b'", "docker -H tcp://web1:2375 run x", "docker push acme/x",
                "bash scripts/deploy.sh production", "npm run deploy", "python3 scripts/promote.py", "bash ./scripts/promote",
                "rsync -a dist/ web1:/srv/", "curl -XPOST https://api.example.com/x", "curl -d a=1 https://dev.example.com https://api.example.com",
                "curl -sSd a=1 api.example.com/x", "wget --post-data=a https://api.example.com", "http POST api.example.com/x a=1",
                "curl -K conf", "curl -X \"$M\" https://api.example.com/x", "mysql -h db1 -e 'UPDATE a SET b=1'"):
            with self.subTest(command=command):
                self.assertNotIn(self.gate(command)[0], ("go", "ask"))

    def test_a_push_to_dev_may_not_change_the_facts(self):
        self.bin_gh_sha(self.git("rev-parse", "HEAD"))
        tree = self.worktree()
        path = tree / tah.FACTS
        path.write_text(path.read_text() + "\nnote\n")
        self.git("commit", "-qam", "facts", cwd=tree)
        reason = self.assert_gate("git push origin HEAD:dev", "production", cwd=tree)
        self.assertIn("guarded file", reason)

    def bin_gh_sha(self, sha):
        gh = self.bin / "gh"
        gh.write_text(tah.FAKE_GH.replace("exit 1; echo '{}'; exit 0;;", f"exit 1; echo {sha}; exit 0;;"))
        self.addCleanup(gh.write_text, tah.FAKE_GH)

    def test_a_push_to_dev_behind_github_is_sent_back(self):
        self.bin_gh_sha("f" * 40)
        self.assertIn("fetch and merge", self.assert_gate("git push origin HEAD:dev", "rewrite"))

    def test_mcp_tools_do_not_go_around_the_gate(self):
        cases = {"mcp__github__merge_pull_request": ({"owner": "acme"}, "rewrite"),
                 "mcp__github__push_files": ({"owner": "acme"}, "rewrite"),
                 "mcp__github__run_workflow": ({"owner": "acme"}, "rewrite"),
                 "mcp__github__add_issue_comment": ({"owner": "acme"}, "go"),
                 "mcp__github__add_issue_comment ": ({"owner": "evilorg"}, "irreversible"),
                 "mcp__github__pull_request_read": ({"owner": "evilorg"}, "go"),
                 "mcp__github__get_file_contents": ({"owner": "evilorg"}, "go"),
                 "mcp__db__execute_sql": ({"query": "delete from a"}, "production"),
                 "mcp__db__execute_sql ": ({"query": "select 1"}, "go"),
                 "mcp__host__deployToHost": ({}, "production"), "mcp__chat__send_message": ({}, "irreversible"),
                 "mcp__claude-code-remote__send_message": ({}, "go")}
        for tool, (tool_input, expected) in cases.items():
            payload = {"tool_name": tool.strip(), "tool_input": tool_input, "cwd": str(self.project)}
            with self.subTest(tool=tool, tool_input=tool_input):
                out = self.hook("gate.py", payload)
                reason = out["hookSpecificOutput"]["permissionDecisionReason"] if out else "[go]"
                self.assertIn(f"[{expected}]", reason)
        self.opt_in("prod-only", "branch:main", "branch:dev")
        self.assertIsNone(self.hook("gate.py", {"tool_name": "mcp__github__merge_pull_request", "cwd": str(self.project),
                                                "tool_input": {"command": "git push origin main"}}))

    def test_a_fault_or_a_slow_check_is_a_deny(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(self.project)}
        for effect in (RuntimeError("x"), gate.OutOfTime()):
            with self.subTest(effect=effect), mock.patch.object(owner_policy, "review", side_effect=effect), \
                    mock.patch.dict(os.environ, self.env), mock.patch("sys.stdin") as stdin, mock.patch("builtins.print") as out:
                stdin.read.return_value = json.dumps(payload)
                gate.main()
                self.assertIn('"deny"', out.call_args[0][0])


class InboxTests(NoWaitFixture):
    def test_production_lands_once_with_inputs_and_link(self):
        command = "gh workflow run promote.yml --ref main -f version=3 -R acme/app"
        for _ in range(2):
            self.assertIn("carry on with other work", self.assert_gate(command, "production"))
        listed = self.inbox("list", "--all")
        self.assertIn("1 open", listed)
        self.assertIn(f"run: {command}", listed)
        self.assertIn("link: https://github.com/acme/app/actions/workflows/promote.yml", listed)

    def test_irreversible_is_logged_and_not_open(self):
        self.assert_gate("gh issue delete 5", "irreversible")
        self.assertIn("0 open", self.inbox("list", "--all"))
        self.assertIn("gh issue delete 5", self.inbox("skipped", "--all"))

    def test_no_secret_reaches_the_inbox_or_the_reason(self):
        for command in (f"FOO_TOKEN={SECRET} vercel --prod", f"vercel --prod --token {SECRET}", f"gh secret set X --body {SECRET}",
                        f"gh secret set X -b '{SECRET[4:]}'", f"curl -X POST -H 'Authorization: Bearer {SECRET[4:]}' https://api.example.com",
                        f"psql postgres://u:{SECRET[4:]}@db.example.com/x -c 'DELETE FROM a'"):
            with self.subTest(command=command[:20]):
                found, reason = self.gate(command)
                self.assertNotIn(found, ("go", "ask"))
                self.assertNotIn(SECRET[4:], reason + self.inbox("list", "--all") + self.inbox("skipped", "--all"))


class QuestionTests(NoWaitFixture):
    def ask(self, *texts, **extra):
        questions = [{"question": t, "header": "h", "options": [{"label": "a"}]} for t in texts]
        return self.hook("ask_guard.py", {"tool_name": "AskUserQuestion", "tool_input": {"questions": questions},
                                          "cwd": str(self.project), **extra})

    def test_only_prod_questions_pass(self):
        self.assertIsNone(self.ask("[prod] Promote 3 to production?"))
        self.assertIn("1 open", self.inbox("list", "--all"))
        for texts in (["Which library?"], ["[gate] Approve the PRD?"], ["[cost] Buy it?"], ["Is [prod] ok?"],
                      ["[prod] Promote?", "Which color?"], []):
            with self.subTest(texts=texts):
                out = self.ask(*texts)["hookSpecificOutput"]
                self.assertEqual(out["permissionDecision"], "deny")
                self.assertIn("decisions.md", out["permissionDecisionReason"])
        self.assertIsNotNone(self.ask("Which library?", agent_id="a1"))

    def test_the_last_message_may_not_end_with_another_question(self):
        def stop(text):
            return self.hook("question_guard.py", {"cwd": str(self.project), "last_assistant_message": text})
        self.assertEqual(stop("Done.\n\n[gate] Shall I go on?")["decision"], "block")
        self.assertIsNone(stop("Done."))
        self.assertIsNone(stop("Done.\n\n[prod] Promote version 3?"))
        self.assertIn("Promote version 3?", self.inbox("list", "--all"))


if __name__ == "__main__":
    unittest.main()
