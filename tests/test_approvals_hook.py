"""Tests for the prod-only approvals hook (approvals.py) and the asks gate.py keeps beside it (T-022).

The fixture is a throwaway factory project (a git repo with an origin ref and committed facts), plus fake `gh`,
`terraform` and `tofu` programs on PATH in a folder outside the project. No network, no real cloud tools.
"""

import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "plugin" / "hooks"
sys.path.insert(0, str(HOOKS))

import approvals  # noqa: E402
import gate  # noqa: E402

FACTS = "docs/architecture/project-facts.md"
# Variables the hooks read, blanked so the developer's own environment cannot change a verdict.
BLANK_ENV = dict.fromkeys(("PGHOST", "PGHOSTADDR", "PGSERVICE", "MYSQL_HOST", "DATABASE_URL", "GH_REPO", "GH_HOST",
                           "DOCKER_HOST", "DOCKER_CONTEXT", "TF_CLI_ARGS", "TF_CLI_ARGS_apply", "TF_DATA_DIR",
                           "TF_WORKSPACE", "CLAUDE_PROJECT_DIR", "TMPDIR", "GH_CONFIG_DIR", "XDG_CONFIG_HOME",
                           "FAKE_GH_SLEEP", "FAKE_GH_FAIL", "FAKE_GH_CONTENTS_FAIL", "FAKE_GH_CONTENTS_SLEEP",
                           "FAKE_GH_DEFAULT_FAIL", "FAKE_GH_SOCKET", "FAKE_GH_SOCKET_FAIL", "FAKE_GH_LOG",
                           "FAKE_TF_LOG", "FAKE_GH_NOREF", "FAKE_GH_TAG", "FAKE_GH_TAG_ERROR", "FAKE_GH_SHA_REF", "FAKE_GH_SHA_DEFAULT",
                           "FAKE_GH_NO_CHECKS", "FAKE_GH_NO_STATUS", "FAKE_GH_NO_FILES", "CLAUDE_CODE_REMOTE"), "")
DEFAULT_PROD = "branch:main, tag:*, dir:infra/prod, workspace:prod"
DEFAULT_NONPROD = "branch:dev, branch:*, dir:infra/dev, workspace:dev"
MERGE = "gh pr merge 12 --squash --match-head-commit abc123"
APPLY = "terraform -chdir=infra/dev apply"
# Like a cloud session, the fake serves only REST: every `gh pr ...` fails.
# FAKE_GH_SOCKET and FAKE_GH_SOCKET_FAIL name the exact `config get` argument string that prints a socket or fails.
FAKE_GH = """#!/bin/sh
[ -n "$FAKE_GH_LOG" ] && printf '%s\\n' "$*" >> "$FAKE_GH_LOG"
[ -n "$FAKE_GH_SLEEP" ] && exec sleep "$FAKE_GH_SLEEP"
[ -n "$FAKE_GH_FAIL" ] && exit 1
if [ "$1 $2" = "config get" ]; then
  [ "$*" = "$FAKE_GH_SOCKET_FAIL" ] && exit 1
  [ "$*" = "$FAKE_GH_SOCKET" ] && echo /tmp/s
  exit 0
fi
if [ "$1" = "api" ]; then
  case "$*" in
    *pulls/*/files*) [ -n "$FAKE_GH_NO_FILES" ] && exit 1; cat "$FAKE_GH_JSON.files"; exit 0;;
    *commits/*/check-runs*) [ -n "$FAKE_GH_NO_CHECKS" ] && exit 1; cat "$FAKE_GH_JSON.checks"; exit 0;;
    *commits/*/status*) [ -n "$FAKE_GH_NO_STATUS" ] && exit 1; cat "$FAKE_GH_JSON.status"; exit 0;;
    *"api repos/"*/pulls/*) cat "$FAKE_GH_JSON"; exit 0;;
    *contents/docs/architecture/project-facts.md*)
      [ -n "$FAKE_GH_CONTENTS_FAIL" ] && exit 1
      [ -n "$FAKE_GH_CONTENTS_SLEEP" ] && exec sleep "$FAKE_GH_CONTENTS_SLEEP"
      cat "$FAKE_GH_FACTS"; exit 0;;
    *actions/runs/*|*actions/workflows/*) cat "$FAKE_GH_RUN"; exit 0;;
    *git/ref/tags/*)
      [ -n "$FAKE_GH_TAG" ] && { echo '{}'; exit 0; }
      [ -n "$FAKE_GH_TAG_ERROR" ] && { echo "gh: Server Error (HTTP 500)" >&2; exit 1; }
      echo "gh: Not Found (HTTP 404)" >&2; exit 1;;
    *git/ref/heads/*) [ -n "$FAKE_GH_NOREF" ] && exit 1; echo '{}'; exit 0;;
    *contents/.github/*)
      case "$*" in
        *"heads%2F$(cat "$FAKE_GH_DEFAULT") --jq"*) echo "${FAKE_GH_SHA_DEFAULT:-aaa}";;
        *) echo "${FAKE_GH_SHA_REF:-aaa}";;
      esac
      exit 0;;
    *)
      [ -n "$FAKE_GH_DEFAULT_FAIL" ] && exit 1
      cat "$FAKE_GH_DEFAULT"; exit 0;;
  esac
fi
echo "HTTP 403: GitHub GraphQL is not available from Claude Code sessions: $*" >&2
exit 1
"""
# The fake terraform and tofu only log their argv: no apply may ever run them.
LOGGING_TOOL = """#!/bin/sh
[ -n "$FAKE_TF_LOG" ] && printf '%s\\n' "$*" >> "$FAKE_TF_LOG"
exit 1
"""


def pr_view(**changes):
    view = {"baseRefName": "dev", "url": "https://github.com/o/r/pull/12", "isDraft": False,
            "statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}],
            "headRefName": "feature/x", "headRefOid": "abc123", "isCrossRepository": False,
            "files": [{"path": "src/app.py"}], "changedFiles": 1}
    view.update(changes)
    return view


def rest_views(view):
    """The REST answers (pull, files, check runs, commit status) for a pr_view(), as GitHub's API words them."""
    url = str(view.get("url"))
    slug = "/".join(url.split("/")[3:5])
    fork = view.get("isCrossRepository")
    head_repo = None if fork is None else {"full_name": "someone/fork" if fork else slug}
    pull = {"number": 12, "html_url": view.get("url"), "state": view.get("state", "open"), "draft": view.get("isDraft"),
            "mergeable_state": view.get("mergeable_state", "clean"), "changed_files": view.get("changedFiles"),
            "base": {"ref": view.get("baseRefName"), "repo": {"full_name": slug}},
            "head": {"ref": view.get("headRefName"), "sha": view.get("headRefOid"), "repo": head_repo}}
    files = view.get("files")
    files = [{"filename": f.get("path"), **{k: v for k, v in f.items() if k != "path"}} for f in files] \
        if isinstance(files, list) else files
    rollup = view.get("statusCheckRollup") or []
    runs = [{"name": c.get("name", "ci"), "status": str(c["status"]).lower(), "conclusion": str(c.get("conclusion") or "").lower() or None}
            for c in rollup if "status" in c]
    statuses = [{"context": c.get("context", "ci"), "state": str(c.get("state")).lower()} for c in rollup if "status" not in c]
    return (pull, files, {"total_count": view.get("run_count", len(runs)), "check_runs": runs},
            {"state": "pending", "total_count": view.get("status_count", len(statuses)), "statuses": statuses})


def run_info(**changes):
    """The GitHub REST view of one workflow run (made-up names)."""
    info = {"event": "pull_request", "head_branch": "feature/x", "path": ".github/workflows/ci.yml@refs/pull/7/merge",
            "head_repository": {"full_name": "o/r"}}
    info.update(changes)
    return info


def decision_of(result):
    """The permissionDecision a hook printed, or None for silence."""
    assert result.returncode == 0 and result.stderr == "", result.stderr
    if not result.stdout.strip():
        return None
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]


def reason_of(result):
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


class FactsGrammarTests(unittest.TestCase):
    def parse(self, prod, nonprod, approvals_value="prod-only"):
        return approvals.parse_facts(f"- Approvals: {approvals_value}\n- Prod targets: {prod}\n"
                                     f"- Non-prod targets: {nonprod}\n")

    def test_note_grammar_is_accepted_and_commas_inside_backticks_are_kept(self):
        facts = self.parse("branch:main, tag:*, dir:infra/prod, workspace:prod, cmd:`./promote prod, now`",
                           "branch:*, dir:infra/dev, workspace:dev")
        self.assertIn(("cmd", "./promote prod, now"), facts.prod)
        self.assertEqual(facts.nonprod[0], ("branch", "*"))

    def test_prose_prod_targets_is_all_prod(self):
        with self.assertRaises(approvals.Prod):
            self.parse("main is prod, everything else is fine", "branch:*")

    def test_missing_nonprod_line_allows_nothing(self):
        with self.assertRaises(approvals.Prod):
            approvals.parse_facts("- Approvals: prod-only\n- Prod targets: branch:main\n")

    def test_unknown_kind_empty_value_and_approvals_all_are_prod(self):
        for prod, nonprod, value in (("repo:x", "branch:*", "prod-only"), ("branch:", "branch:*", "prod-only"),
                                     ("branch:main,", "branch:*", "prod-only"), ("branch:main", "branch:*", "all")):
            with self.subTest(prod=prod, nonprod=nonprod, approvals=value), self.assertRaises(approvals.Prod):
                self.parse(prod, nonprod, value)

    def test_a1_approvals_prod_only_takes_one_parenthetical_note(self):
        facts = self.parse("branch:main", "branch:dev", "prod-only (owner, 2026-12-04, epic #1 session)")
        self.assertEqual(facts.prod, [("branch", "main")])

    def test_a1_anything_else_after_prod_only_is_prod(self):
        for value in ("prod-only, mostly", "prod-only-ish", "prod-only(note)", "prod-only (a) (b)", "prod-only (a) b",
                      "prod-only (open", "prod-only ((a))", "prod-only ()x", "all (prod-only)", "prod-only (",
                      "prod-only (a b)", "prod-only (a\x0bb)", "prod-only (a\x00b)"):
            with self.subTest(value=value), self.assertRaises(approvals.Prod):
                self.parse("branch:main", "branch:dev", value)

    def test_a2_a_prod_cmd_without_backticks_is_read_as_its_text(self):
        facts = self.parse("branch:main, cmd:./scripts/promote prod", "branch:dev")
        self.assertIn(("cmd", "./scripts/promote prod"), facts.prod)

    def test_a2_a_prod_cmd_with_a_stray_backtick_is_prod(self):
        for prod in ("cmd:`./promote prod", "cmd:./promote` prod", "cmd:", "cmd:a`b`c"):
            with self.subTest(prod=prod), self.assertRaises(approvals.Prod):
                self.parse(prod, "branch:dev")

    def test_m2_a_fully_backticked_prod_cmd_with_inner_backticks_keeps_every_prod_cmd(self):
        facts = self.parse("cmd:`./p prod`, cmd:`x``y`", "branch:dev")
        self.assertEqual([e for e in facts.prod if e[0] == "cmd"], [("cmd", "./p prod"), ("cmd", "x``y")])

    def test_a3_a_nonprod_cmd_is_ignored_and_other_nonprod_entries_still_parse(self):
        facts = self.parse("branch:main", "branch:dev, cmd:`./scripts/deploy dev`, cmd:./scripts/other, dir:infra/dev")
        self.assertEqual(facts.nonprod, [("branch", "dev"), ("dir", "infra/dev")])

    def test_a3_a_nonprod_entry_that_is_not_in_the_grammar_still_raises(self):
        for nonprod in ("repo:x", "branch:dev, cmd:", "branch:a b", "cmd:`unclosed"):
            with self.subTest(nonprod=nonprod), self.assertRaises(approvals.Prod):
                self.parse("branch:main", nonprod)

    def test_both_match_is_prod(self):
        facts = self.parse("branch:main", "branch:main, branch:*")
        self.assertFalse(approvals.is_non_prod(facts, "branch", "main"))

    def test_a_target_that_matches_nothing_is_prod(self):
        facts = self.parse("branch:main", "branch:dev")
        self.assertFalse(approvals.is_non_prod(facts, "branch", "other"))

    def test_glob_never_frees_a_shared_branch_but_a_literal_does(self):
        facts = self.parse("tag:*", "branch:*")
        self.assertFalse(approvals.is_non_prod(facts, "branch", "master", shared=True))
        self.assertTrue(approvals.is_non_prod(facts, "branch", "feature", shared=False))
        literal = self.parse("tag:*", "branch:main")
        self.assertTrue(approvals.is_non_prod(literal, "branch", "main", shared=True))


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


class ProjectFixture(unittest.TestCase):
    """The project, the fake tools and the helpers that drive classify and both hooks."""

    @classmethod
    def setUpClass(cls):
        scratch = ROOT / ".software-factory-tmp"  # outside every temp root the hook excludes, unlike /tmp
        scratch.mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(dir=scratch, prefix="approvals-")
        cls.base = Path(os.path.realpath(cls.temp.name))
        cls.bin = cls.base / "bin"
        cls.bin.mkdir()
        for name, body in (("gh", FAKE_GH), ("terraform", LOGGING_TOOL), ("tofu", LOGGING_TOOL)):
            (cls.bin / name).write_text(body)
            (cls.bin / name).chmod(0o755)
        cls.project = cls.base / "project"
        cls.project.mkdir()
        cls.git("init", "-q", "-b", "main")
        cls.git("remote", "add", "origin", "https://github.com/o/r.git")
        for name, text in (("docs/factory/status.md", "# Status\n"), ("infra/dev/tfplan", "plan"),
                           ("infra/prod/tfplan", "plan"), ("infra/prod/eu/tfplan", "plan")):
            (cls.project / name).parent.mkdir(parents=True, exist_ok=True)
            (cls.project / name).write_text(text)
        cls.git("add", "-A")
        cls.git("commit", "-q", "-m", "project")
        cls.view_file = cls.base / "view.json"
        cls.facts_file, cls.default_file = cls.base / "facts.md", cls.base / "default.txt"
        cls.env = {**os.environ, **BLANK_ENV, "PATH": f"{cls.bin}{os.pathsep}{os.environ['PATH']}",
                   "CLAUDE_PROJECT_DIR": str(cls.project), "FAKE_GH_JSON": str(cls.view_file),
                   "FAKE_GH_FACTS": str(cls.facts_file), "FAKE_GH_DEFAULT": str(cls.default_file),
                   "FAKE_GH_RUN": str(cls.base / "run.json")}

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def git(cls, *args, cwd=None):
        config = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", "-C", str(cwd or cls.project), *config, *args], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def setUp(self):
        gate.LEX_BUDGET[0] = 5000
        approvals.CMD_ENTRIES.clear()
        patcher = mock.patch.object(approvals, "temp_roots", return_value=[])
        self.temp_roots = patcher.start()
        self.addCleanup(patcher.stop)
        self.default_file.write_text("main\n")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.write_facts(f"- Approvals: prod-only\n- Prod targets: {DEFAULT_PROD}\n"
                         f"- Non-prod targets: {DEFAULT_NONPROD}\n")
        self.set_view(pr_view())

    def write_facts(self, working, github=None, local=None):
        """The facts as the work tree (`working`), as GitHub's default branch (`github`, served by the fake gh) and
        as the local origin ref (`local`, which the hook must never trust). Each defaults to `working`."""
        path = self.project / FACTS
        path.parent.mkdir(parents=True, exist_ok=True)
        github = working if github is None else github
        self.facts_file.write_text(github)
        path.write_text(github if local is None else local)
        self.git("add", FACTS)
        self.git("commit", "-q", "--allow-empty", "-m", "facts")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        path.write_text(working)

    def facts_text(self, prod, nonprod, approvals_value="prod-only"):
        return f"- Approvals: {approvals_value}\n- Prod targets: {prod}\n- Non-prod targets: {nonprod}\n"

    def set_view(self, view):
        for suffix, answer in zip(("", ".files", ".checks", ".status"), rest_views(view)):
            Path(f"{self.view_file}{suffix}").write_text(json.dumps(answer))

    def worktree(self):
        """A new linked worktree inside the project folder, where Claude Code puts session worktrees."""
        path = self.project / ".claude" / "worktrees" / f"wt-{time.monotonic_ns()}"
        self.git("worktree", "add", "-q", "-b", path.name, str(path))
        return path

    def logged(self, name):
        """A fresh call log for the fake `gh` or `terraform`: (env to pass, a function that reads the lines)."""
        log = self.base / f"{name}-{time.monotonic_ns()}.log"
        return {f"FAKE_{name.upper()}_LOG": str(log)}, lambda: log.read_text().splitlines() if log.exists() else []

    def classify(self, command, cwd=None, env=None, payload=None):
        words = approvals.single_simple_command(command)
        return approvals.classify(words, str(cwd or self.project), {**self.env, **(env or {})}, payload or {})

    def assert_prod(self, command, **kwargs):
        verdict, reason = self.classify(command, **kwargs)
        self.assertEqual(verdict, "prod", f"{command}: {reason}")
        return reason

    def assert_non_prod(self, command, **kwargs):
        verdict, reason = self.classify(command, **kwargs)
        self.assertEqual(verdict, "non-prod", f"{command}: {reason}")

    def payload(self, command, cwd=None, **extra):
        return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.project), **extra}

    def run_hook(self, hook, command, cwd=None, env=None, hooks_dir=HOOKS, **extra):
        return subprocess.run([sys.executable, str(hooks_dir / hook)], input=json.dumps(self.payload(command, cwd, **extra)),
                              capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=60)

    def gate_says(self, command, **kwargs):
        return decision_of(self.run_hook("gate.py", command, **kwargs))

    def approvals_says(self, command, **kwargs):
        return decision_of(self.run_hook("approvals.py", command, **kwargs))


class MergeAllowTests(ProjectFixture):
    def test_the_allowed_merge_prints_allow_and_gate_prints_nothing(self):
        self.assertEqual(self.approvals_says(MERGE), "allow")
        self.assertIsNone(self.gate_says(MERGE))

    def test_base_main_prints_nothing_and_gate_asks_naming_main(self):
        self.set_view(pr_view(baseRefName="main"))
        self.assertIsNone(self.approvals_says(MERGE))
        result = self.run_hook("gate.py", MERGE)
        self.assertEqual(decision_of(result), "ask")
        self.assertIn("`main`", reason_of(result))

    def test_each_blocker_makes_the_merge_prod(self):
        cases = {
            "--admin": (MERGE + " --admin", {}),
            "--auto with all checks green [236]": (MERGE + " --auto", {}),
            "an unknown flag": (MERGE + " --subject-prefix x", {}),
            "no --match-head-commit [236], owner 2026-12-11: keep the pin": ("gh pr merge 12 --squash", {}),
            "a different --match-head-commit [236]": ("gh pr merge 12 --match-head-commit def456", {}),
            "a branch selector": ("gh pr merge feature-x --match-head-commit abc123", {}),
            "a draft PR": (MERGE, {"isDraft": True}),
            "a failing check": (MERGE, {"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "FAILURE"}]}),
            "a pending check": (MERGE, {"statusCheckRollup": [{"status": "IN_PROGRESS", "conclusion": ""}]}),
            "an empty statusCheckRollup [260]": (MERGE, {"statusCheckRollup": []}),
            "a cross-repository PR [260]": (MERGE, {"isCrossRepository": True}),
            "-d with head dev [260]": (MERGE + " -d", {"headRefName": "dev"}),
            "a PR URL in another repo": ("gh pr merge https://github.com/x/y/pull/12 --match-head-commit abc123", {}),
            "-R another repo": (MERGE + " -R x/y", {}),
            "a view url in another repo": (MERGE, {"url": "https://github.com/x/y/pull/12"}),
        }
        for label, (command, changes) in cases.items():
            with self.subTest(case=label):
                self.set_view(pr_view(**changes))
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")

    def test_d_with_a_head_the_facts_list_as_prod_is_prod(self):  # T2-7: not only the built-in shared names
        self.write_facts(self.facts_text("branch:main, branch:prod-eu, tag:*", DEFAULT_NONPROD))
        self.set_view(pr_view(headRefName="prod-eu"))
        self.assert_non_prod(MERGE)
        self.assertIn("-d would delete", self.assert_prod(MERGE + " -d"))

    def test_branch_removal_is_allowed_only_for_non_prod_branches(self):  # T-ISSUE-2
        project = str(self.project)
        for repo, push in ((None, False), ("o/r", False), ("O/R", False), (None, True)):
            with self.subTest(repo=repo, push=push):
                verdict = approvals.classify_branches(["feature/x"], project, self.env, {}, repo, push)
                self.assertEqual(verdict[0], "non-prod", verdict)
        for names, extra in ((["main"], {}), (["feature/x"], {"agent_id": "a1"})):
            with self.subTest(names=names, extra=extra):
                self.assertEqual(approvals.classify_branches(names, project, self.env, extra)[0], "prod")
        self.assertEqual(approvals.classify_branches(["feature/x"], project, {**self.env, "GH_REPO": "o/r"}, {})[0],
                         "prod")
        self.assertIn("another repo", approvals.classify_branches(["feature/x"], project, self.env, {}, "o/other")[1])

    def test_a_push_url_other_than_the_factory_origin_is_prod(self):  # T2-4: origin must push where the facts live
        self.git("config", "remote.origin.pushurl", "https://github.com/evilorg/x.git")
        self.addCleanup(self.git, "config", "--unset", "remote.origin.pushurl")
        verdict = approvals.classify_branches(["feature/x"], str(self.project), self.env, {}, push=True)
        self.assertEqual(verdict[0], "prod", verdict)
        self.assertEqual(self.gate_says("git push origin --delete feature/x"), "ask")
        self.assertIsNone(self.gate_says("git branch -D feature/x"))  # local only: no push URL involved

    def test_a_removal_that_may_reach_another_repo_or_remote_asks(self):  # T2-3, T2-4, T2-9, Security P/A rows
        for command in ("git push upstream --delete feature/x",
                        "GIT_DIR=/tmp/other/.git git push origin --delete feature/x",
                        "export GIT_DIR=/tmp/other/.git && git push origin --delete feature/x",
                        "GIT_DIR=/tmp/other/.git; git push origin --delete feature/x",
                        "HOME=/tmp/x git push origin --delete feature/x",  # another gitconfig, another insteadOf
                        "cd /tmp/other && git push origin --delete feature/x",
                        "env -C /tmp/other git push origin --delete feature/x",
                        "GH_CONFIG_DIR=/tmp/x gh api -X DELETE repos/o/r/git/refs/heads/feature-x",
                        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.url "
                        "GIT_CONFIG_VALUE_0=https://github.com/evilorg/x git push origin --delete feature/x",
                        "git --work-tree=/tmp/x push origin --delete feature/x",
                        "git --namespace=x push origin --delete feature/x",
                        "git -c core.hooksPath=x push origin --delete feature/x",
                        "git -C . push origin --delete feature/x",
                        "git --git-dir=.git branch -D feature/x", "GIT_DIR=/tmp/o/.git git branch -D feature/x",
                        "gh api -X DELETE repos/o/other/git/refs/heads/feature-x",
                        "gh api -X DELETE https://api.github.com/repos/o/other/git/refs/heads/feature-x",
                        "GH_REPO=o/other gh api -X DELETE repos/{owner}/{repo}/git/refs/heads/feature-x",
                        "gh api -X DELETE repos/{owner}/{repo}/git/refs/heads/feature-x",
                        "gh api -X DELETE repos/o/r/git/refs/heads//main",
                        "gh api -X DELETE repos/o/r/git/refs/heads//feature-x",
                        "git push origin --delete refs/heads//feature-x"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_delete_of_a_name_that_is_a_local_tag_asks(self):  # T2-8
        self.git("tag", "-f", "v9.9.9")
        for command in ("git push origin --delete v9.9.9", "git push origin :v9.9.9"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_tag_source_goes_to_a_tag_but_not_to_a_prod_branch(self):  # T-ISSUE-3, was T2-2 P5-P7
        self.git("tag", "-f", "v9.9.9")
        self.write_facts(self.facts_text("branch:main, branch:prod-eu, tag:*", DEFAULT_NONPROD))
        for command in ("git push origin v9.9.9:v8.8.8", "git push origin tags/v9.9.9:x",
                        "git push origin refs/tags/v9.9.9:x", "git push origin refs/tags/v9.9.9:refs/tags/v8"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command))
        for command in ("git push origin nobranch:feature/y", "git push origin v9.9.9:main",
                        "git push origin v9.9.9:production", "git push origin v9.9.9:refs/heads/main",
                        "git push origin v9.9.9:prod-eu", "git push origin +v9.9.9:v8"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")
        self.assertIsNone(self.gate_says("git push origin main:feature/y"))

    def test_the_gate_lets_a_non_prod_branch_go_and_asks_for_a_prod_one(self):  # T-ISSUE-2
        for command in ("git push origin --delete feature/x", "git push origin :feature/x", "git branch -D feature/x",
                        "gh api -X DELETE repos/o/r/git/refs/heads/feature-x"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command))
        for command in ("git push origin --delete main", "git push origin :main", "git branch -D main",
                        "gh api -X DELETE repos/o/r/git/refs/heads/main",
                        "gh api -X DELETE repos/other/r/git/refs/heads/feature-x",
                        "gh api -X DELETE repos/o/r/git/refs/tags/v1", "git push origin --delete feature/x main"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_pushing_a_tag_does_not_ask_but_deleting_or_forcing_one_does(self):  # T-ISSUE-3
        self.git("tag", "-f", "v9.9.9")
        for command in ("git push origin v9.9.9", "git push origin --tags", "git push -u origin v9.9.9"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command))
        for command in ("git push --force origin v9.9.9", "git push origin +v9.9.9", "git push -f origin --tags",
                        "git push origin --tags --delete", "git push origin --delete v9.9.9", "git push --tags",
                        "git push origin --tags v9.9.9", "git push origin --force-with-lease v9.9.9"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")
        self.assertIsNone(self.gate_says("git push origin feature/x"))

    def test_d_with_a_feature_head_is_allowed_for_260(self):
        self.assert_non_prod(MERGE + " -d")

    def test_a_pr_url_selector_and_matching_repo_flag_are_allowed(self):
        self.assert_non_prod("gh pr merge https://github.com/o/r/pull/12 --match-head-commit abc123 -R o/r")

    def test_gh_failure_modes_are_prod(self):
        for label, env in (("non-zero exit", {"FAKE_GH_FAIL": "1"}), ("GH_REPO", {"GH_REPO": "o/r"}),
                           ("GH_HOST", {"GH_HOST": "ghe.example"})):
            with self.subTest(case=label):
                self.assertEqual(self.classify(MERGE, env=env)[0], "prod")
                self.assertEqual(self.gate_says(MERGE, env=env), "ask")

    def test_a_gh_that_sleeps_gives_prod_before_six_seconds(self):
        started = time.monotonic()
        verdict, _ = self.classify(MERGE, env={"FAKE_GH_SLEEP": "30"})
        self.assertEqual(verdict, "prod")
        self.assertLess(time.monotonic() - started, 6)

    def test_approvals_all_and_a_missing_facts_file_are_prod(self):
        self.write_facts(self.facts_text(DEFAULT_PROD, DEFAULT_NONPROD, "all"))
        self.assertEqual(self.gate_says(MERGE), "ask")
        self.assertIsNone(self.approvals_says(MERGE))
        (self.project / FACTS).unlink()
        self.assert_prod(MERGE)

    def test_two_factory_roots_are_prod(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("a", "b"):
                marker = Path(folder, name, "docs", "factory", "status.md")
                marker.parent.mkdir(parents=True)
                marker.write_text("# Status\n")
            self.assert_prod(MERGE, cwd=folder)

    def test_two_factory_roots_inside_the_project_are_prod_321(self):
        """A project folder (one repo, no marker of its own) that holds two factory roots: neither is picked."""
        folder = tempfile.TemporaryDirectory()  # outside this repo, whose own marker would be found first
        self.addCleanup(folder.cleanup)
        parent = Path(os.path.realpath(folder.name))
        for name in ("a", "b"):
            marker = parent / name / "docs" / "factory" / "status.md"
            marker.parent.mkdir(parents=True)
            marker.write_text("# Status\n")
        self.git("init", "-q", cwd=parent)
        env = {"CLAUDE_PROJECT_DIR": str(parent)}
        self.assertIn("2 factory roots found", self.assert_prod(MERGE, cwd=parent, env=env))
        self.assertIsNone(self.approvals_says(MERGE, cwd=parent, env=env))

    def test_a_subagent_gets_prod_even_as_team_lead_245(self):
        for extra in ({"agent_id": "a1"}, {"agent_id": "a1", "agent_type": "software-factory:team-lead"}):
            with self.subTest(extra=extra):
                self.assertIsNone(decision_of(self.run_hook("approvals.py", MERGE, **extra)))
                self.assertEqual(decision_of(self.run_hook("gate.py", MERGE, **extra)), "ask")
        self.assertEqual(decision_of(self.run_hook("approvals.py", MERGE, agent_id="")), "allow")


class ProgramResolutionTests(ProjectFixture):
    def test_path_qualified_and_versioned_programs_get_nothing_240(self):
        for command in ("./bin/gh pr merge 12 --match-head-commit abc123",
                        "/abs/path/gh pr merge 12 --match-head-commit abc123",
                        "./terraform -chdir=infra/dev apply", "gh@2 pr merge 12 --match-head-commit abc123"):
            with self.subTest(command=command):
                self.assertIsNone(self.approvals_says(command))
                self.assert_prod(command)

    def test_a_gh_inside_the_project_or_a_temp_folder_gives_nothing(self):
        local = self.project / "localbin"
        local.mkdir(exist_ok=True)
        shutil.copy(self.bin / "gh", local / "gh")
        self.assert_prod(MERGE, env={"PATH": f"{local}{os.pathsep}{self.env['PATH']}"})
        self.temp_roots.return_value = [str(self.bin)]
        self.assert_prod(MERGE)

    def test_a_flag_in_the_selector_place_gives_nothing_240(self):
        for command in ("gh pr merge --admin --match-head-commit abc123", "gh pr merge -R=x --match-head-commit abc123"):
            with self.subTest(command=command):
                self.assert_prod(command)

    def test_only_merge_is_classified(self):
        for command in ("gh pr view 12", "terraform destroy", "terraform plan", "tofu init", "terraform fmt"):
            with self.subTest(command=command):
                self.assertIn("only `gh pr merge`", self.assert_prod(command))

    def test_pr_close_with_d_is_non_prod_only_for_a_non_prod_head(self):  # T-ISSUE-3
        CLOSE = "gh pr close 12 -d"
        self.assert_non_prod(CLOSE)
        self.assert_non_prod("gh pr close 12 --delete-branch -c done")
        self.set_view(pr_view(headRefName="main"))
        self.assertIn("-d would delete", self.assert_prod(CLOSE))
        self.set_view(pr_view(isCrossRepository=True))
        self.assert_prod(CLOSE)
        self.set_view(pr_view())
        for command in ("gh pr close 12", "gh pr close production -d", "gh pr close 12 -dc done",
                        "gh pr close 12 --delete-branch=true", "gh pr close 12 13 -d", "gh pr close 12 -d -R o/other"):
            with self.subTest(command=command):
                self.assert_prod(command)


class PinnedGhTests(ProjectFixture):  # T-126-5: `gh pr update-branch` and `gh run rerun`
    UPDATE = "gh pr update-branch 12 -R o/r"
    RERUN = "gh run rerun 99 -R o/r"

    def set_run(self, **changes):
        (self.base / "run.json").write_text(json.dumps(run_info(**changes)))

    def setUp(self):
        super().setUp()
        self.set_run()

    def test_update_branch_is_non_prod_only_for_a_non_prod_own_head(self):
        self.assert_non_prod(self.UPDATE)
        self.assert_non_prod("gh pr update-branch 12 --repo=o/r")
        for label, view in (("develop is protected", pr_view(headRefName="develop")),
                            ("the prod branch", pr_view(headRefName="main"))):
            with self.subTest(label=label):
                self.set_view(view)
                self.assertIn("update-branch would push to", self.assert_prod(self.UPDATE))
        self.set_view(pr_view(isCrossRepository=True))
        self.assertIn("fork", self.assert_prod(self.UPDATE))

    def test_update_branch_needs_a_number_the_own_repo_and_no_other_flag(self):
        for command in ("gh pr update-branch 12", "gh pr update-branch 12 -R o/other", "gh pr update-branch 12 -R o/r --rebase",
                        "gh pr update-branch feature -R o/r", "gh pr update-branch ² -R o/r",
                        "gh pr update-branch 12 13 -R o/r", "gh pr update-branch 12 -R o/r -R o/r",
                        "gh pr update-branch -R o/r"):
            with self.subTest(command=command):
                self.assert_prod(command)

    def test_rerun_is_non_prod_only_for_a_non_prod_ci_run_of_the_own_repo(self):
        self.assert_non_prod(self.RERUN)
        self.assert_non_prod("gh run rerun 99 --failed -R o/r")
        self.set_run(event="merge_group", head_branch="gh-readonly-queue/dev/pr-7-abc", path=".github/workflows/ci.yml")
        self.assert_non_prod(self.RERUN)

    def test_rerun_of_a_run_that_may_deploy_is_prod(self):
        for label, changes in (("a push run", {"event": "push"}), ("a release run", {"event": "release"}),
                               ("a dispatch run", {"event": "workflow_dispatch"}),
                               ("a prod branch", {"head_branch": "main"}), ("no branch", {"head_branch": None}),
                               ("a fork", {"head_repository": {"full_name": "x/r"}}),
                               ("no head repo", {"head_repository": None}),
                               ("a prod dir workflow", {"path": "infra/prod/ci.yml"}), ("no path", {"path": ""})):
            with self.subTest(label=label):
                self.write_facts(f"- Approvals: prod-only\n- Prod targets: {DEFAULT_PROD}, dir:.github/workflows/deploy\n"
                                 f"- Non-prod targets: {DEFAULT_NONPROD}\n")
                self.set_run(**changes)
                self.assert_prod(self.RERUN)
        self.write_facts(f"- Approvals: prod-only\n- Prod targets: {DEFAULT_PROD}, dir:.github/workflows/deploy\n"
                         f"- Non-prod targets: {DEFAULT_NONPROD}\n")
        self.set_run(path=".github/workflows/deploy/prod.yml@refs/pull/7/merge")
        self.assertIn("prod dir", self.assert_prod(self.RERUN))

    def test_rerun_needs_a_number_the_own_repo_and_no_other_flag(self):
        for command in ("gh run rerun 99", "gh run rerun 99 -R o/other", "gh run rerun 99 -R x/r",
                        "gh run rerun 99 --job 5 -R o/r", "gh run rerun 99 --debug -R o/r", "gh run rerun -R o/r",
                        "gh run rerun latest -R o/r", "gh run rerun ٧ -R o/r", "gh run rerun 99 -R o/r -R o/r"):
            with self.subTest(command=command):
                self.assert_prod(command)

    def test_rerun_with_a_failing_run_lookup_or_a_subagent_is_prod(self):
        self.assert_prod(self.RERUN, env={"FAKE_GH_FAIL": "1"})
        self.assert_prod(self.RERUN, payload={"agent_id": "a1"})
        self.assert_prod(self.UPDATE, payload={"agent_id": "a1"})

    def test_the_hook_prints_allow_only_for_the_proven_shapes(self):
        self.assertEqual(self.approvals_says(self.RERUN), "allow")
        self.assertEqual(self.approvals_says(self.UPDATE), "allow")
        self.set_run(event="push")
        self.assertIsNone(self.approvals_says(self.RERUN))


class WorkflowRunTests(ProjectFixture):
    """0.14.1: a dev deploy, `gh workflow run <file> --ref <branch> -R <origin>`, no longer asks; prod still does."""
    RUN = "gh workflow run deploy.yml --ref dev -R o/r"

    def setUp(self):
        super().setUp()
        (self.base / "run.json").write_text(json.dumps(run_info(path=".github/workflows/deploy-dev.yml")))
        self.write_facts(self.facts_text(DEFAULT_PROD, f"{DEFAULT_NONPROD}, dir:.github/workflows/deploy-dev.yml"))

    def test_a_workflow_changed_on_the_ref_is_prod(self):
        self.assertIn("differs", self.assert_prod(self.RUN, env={"FAKE_GH_SHA_REF": "bbb"}))

    def test_a_workflow_no_non_prod_dir_lists_is_prod(self):
        self.write_facts(self.facts_text(DEFAULT_PROD, DEFAULT_NONPROD))
        self.assertIn("not listed", self.assert_prod(self.RUN))
        self.write_facts(self.facts_text(DEFAULT_PROD, f"{DEFAULT_NONPROD}, dir:.github/workflows/*"))
        self.assertIn("not listed", self.assert_prod(self.RUN))

    def test_a_ref_that_is_also_a_tag_or_a_failed_tag_lookup_is_prod(self):
        self.assertIn("also a tag", self.assert_prod(self.RUN, env={"FAKE_GH_TAG": "1"}))
        self.assert_prod(self.RUN, env={"FAKE_GH_TAG_ERROR": "1"})

    def test_a_tag_named_ref_is_prod(self):
        self.assert_prod("gh workflow run deploy.yml --ref v1 -R o/r", env={"FAKE_GH_NOREF": "1"})

    def test_a_run_on_a_non_prod_branch_is_non_prod_and_gate_stays_silent(self):
        self.assert_non_prod(self.RUN)
        self.assert_non_prod("gh workflow run 123 --ref=feature/x --repo=o/r")
        self.assertEqual(self.approvals_says(self.RUN), "allow")
        self.assertIsNone(self.gate_says(self.RUN))

    def test_a_run_on_main_a_prod_branch_or_with_no_ref_is_prod(self):
        for command in ("gh workflow run deploy.yml --ref main -R o/r", "gh workflow run deploy.yml -R o/r"):
            with self.subTest(command=command):
                self.assert_prod(command)
                self.assertEqual(self.gate_says(command), "ask")
        self.write_facts(f"- Approvals: prod-only\n- Prod targets: {DEFAULT_PROD}, branch:release/*\n"
                         f"- Non-prod targets: {DEFAULT_NONPROD}\n")
        self.assert_prod("gh workflow run deploy.yml --ref release/1 -R o/r")

    def test_a_plain_input_that_names_no_prod_target_is_non_prod(self):
        for flags in ("-f action=clear-test-orders", "-f a=1 -f digest=sha256:be9c", "-f domain=x", "-f note="):
            with self.subTest(flags=flags):
                self.assert_non_prod(f"{self.RUN} {flags}")
                self.assertIsNone(self.gate_says(f"{self.RUN} {flags}"))
        self.assert_prod(f"{self.RUN.replace('dev', 'main', 1)} -f action=seed")  # the ref rule still decides first

    def test_an_input_that_may_name_prod_or_is_not_plain_text_is_prod(self):
        for flag in ("-f env=PROD", "-f env=acmeprod", "-f production=true", "-f ref=main", "-f target=live",
                     "-f ref=refs/heads/master", "-f x", "-f", "-f =x", "-fa=b", "-F body=@secrets.txt",
                     "-f 'x=a b'", "-f 'x=$(id)'", "-f 'x=${{ secrets.T }}'", "-f 'x=a;id'", "-f 'x={\"a\":1}'"):
            with self.subTest(flag=flag):
                self.assert_prod(f"{self.RUN} {flag}")

    def test_any_other_input_flag_or_extra_flag_is_prod(self):
        for flag in ("-f environment=prod", "-F environment=prod", "--raw-field environment=prod",
                     "--field environment=prod", "--json", "-r main"):
            with self.subTest(flag=flag):
                self.assert_prod(f"{self.RUN} {flag}")

    def test_a_workflow_under_a_prod_dir_is_prod(self):
        self.write_facts(f"- Approvals: prod-only\n- Prod targets: {DEFAULT_PROD}, dir:.github/workflows/deploy\n"
                         f"- Non-prod targets: {DEFAULT_NONPROD}\n")
        (self.base / "run.json").write_text(json.dumps(run_info(path=".github/workflows/deploy/prod.yml")))
        self.assertIn("prod dir", self.assert_prod(self.RUN))

    def test_another_repo_a_missing_repo_two_workflows_or_a_failed_lookup_is_prod(self):
        for command in ("gh workflow run deploy.yml --ref dev -R o/other", "gh workflow run deploy.yml --ref dev",
                        "gh workflow run a.yml b.yml --ref dev -R o/r", "gh workflow run --ref dev -R o/r"):
            with self.subTest(command=command):
                self.assert_prod(command)
        self.assert_prod(self.RUN, env={"FAKE_GH_FAIL": "1"})
        self.assert_prod(self.RUN, payload={"agent_id": "a1"})


class FactsTrustTests(ProjectFixture):
    def test_a_widened_working_copy_still_asks_when_the_remote_copy_is_stricter_241(self):
        strict = self.facts_text("branch:main, branch:dev", "branch:*")
        self.write_facts(self.facts_text("branch:main", "branch:*, branch:dev"), github=strict)
        self.assertIsNone(self.approvals_says(MERGE))
        self.assertEqual(self.gate_says(MERGE), "ask")

    def test_a_missing_remote_copy_is_prod(self):
        self.assert_prod(MERGE, env={"FAKE_GH_CONTENTS_FAIL": "1"})

    def test_a_pr_that_touches_guarded_files_is_prod_241(self):
        for path in (FACTS, ".github/workflows/ci.yml", ".claude/settings.json", "infra/prod/main.tf",
                     "INFRA/Prod/main.tf"):
            with self.subTest(path=path):
                self.set_view(pr_view(files=[{"path": path}]))
                self.assert_prod(MERGE)

    def test_a_long_or_inconsistent_file_list_is_prod_241(self):
        self.set_view(pr_view(files=[{"path": "a"}] * 101, changedFiles=101))
        self.assert_prod(MERGE)
        self.set_view(pr_view(changedFiles=2))
        self.assert_prod(MERGE)

    def test_init_default_lines_free_no_shared_branch_243(self):
        self.write_facts(self.facts_text("branch:main, tag:*", "branch:*"))
        self.default_file.write_text("master\n")
        for base in ("master", "gh-pages", "production", "release/1.2", "dev"):
            with self.subTest(base=base):
                self.set_view(pr_view(baseRefName=base))
                self.assertIsNone(self.approvals_says(MERGE))
                self.assertEqual(self.gate_says(MERGE), "ask")

    def test_init_default_lines_free_an_ordinary_branch(self):
        self.write_facts(self.facts_text("branch:main, tag:*", "branch:*"))
        self.set_view(pr_view(baseRefName="feature-y"))
        self.assert_non_prod(MERGE)

    def test_a_literal_nonprod_main_with_a_cmd_prod_entry_is_allowed_243(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        self.set_view(pr_view(baseRefName="main"))
        self.assertEqual(self.approvals_says(MERGE), "allow")
        self.assertIsNone(self.gate_says(MERGE))


class TerraformTests(ProjectFixture):
    """RT-014b: an apply in a folder that is a non-prod `dir:` entry gets an allow; everything else asks."""

    def test_a_nonprod_folder_apply_is_allowed_and_gate_stays_silent(self):
        dev = self.project / "infra" / "dev"
        for command, cwd in ((APPLY, None), (APPLY + " -auto-approve", None),
                             ("tofu -chdir=infra/dev apply -input=false -no-color", None),
                             ("terraform apply", dev), ("terraform -chdir=./infra/dev/. apply", None)):
            with self.subTest(command=command, cwd=cwd):
                env, calls = self.logged("tf")
                self.assertEqual(self.approvals_says(command, cwd=cwd, env=env), "allow")
                self.assertIsNone(self.gate_says(command, cwd=cwd, env=env))
                self.assertEqual(calls(), [])  # the hooks never run terraform

    def test_prod_listed_twice_unlisted_workspace_only_and_missing_facts_ask(self):
        cases = {
            "the prod folder": (APPLY.replace("dev", "prod"), None),
            "a folder below the prod folder": ("terraform -chdir=infra/prod/eu apply", None),
            "a folder in both lists": (APPLY, self.facts_text(DEFAULT_PROD + ", dir:infra/dev", DEFAULT_NONPROD)),
            "an unlisted folder": (APPLY, self.facts_text(DEFAULT_PROD, "branch:*, workspace:dev")),
            "a workspace entry only": (APPLY, self.facts_text("branch:main", "workspace:dev")),
            "Approvals: all": (APPLY, self.facts_text(DEFAULT_PROD, DEFAULT_NONPROD, "all")),
            "no Non-prod line": (APPLY, "- Approvals: prod-only\n- Prod targets: branch:main\n"),
        }
        for label, (command, facts) in cases.items():
            with self.subTest(case=label):
                if facts:
                    self.write_facts(facts)
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")
                self.write_facts(self.facts_text(DEFAULT_PROD, DEFAULT_NONPROD))

    def test_missing_remote_facts_ask(self):
        self.assert_prod(APPLY, env={"FAKE_GH_CONTENTS_FAIL": "1"})

    def test_a_symlinked_folder_pointing_at_prod_asks(self):
        link = self.project / "infra" / "devlink"
        link.symlink_to("prod")
        self.addCleanup(link.unlink)
        self.write_facts(self.facts_text(DEFAULT_PROD, "dir:infra/*"))
        self.assertIn("symlink", self.assert_prod("terraform -chdir=infra/devlink apply"))
        self.assertIsNone(self.approvals_says("terraform -chdir=infra/devlink apply"))

    def test_a_selected_prod_workspace_asks_but_a_dev_workspace_is_allowed(self):
        marker = self.project / "infra" / "dev" / ".terraform" / "environment"
        marker.parent.mkdir()
        self.addCleanup(marker.parent.rmdir)
        self.addCleanup(marker.unlink)
        marker.write_text("prod\n")
        self.assertIn("workspace `prod`", self.assert_prod(APPLY))
        marker.write_text("dev\n")
        self.assert_non_prod(APPLY)

    def test_destroy_target_replace_and_other_flags_ask(self):
        for command in ("terraform -chdir=infra/dev destroy", "terraform -chdir=infra/dev apply -target=aws_x.y tfplan",
                        "terraform -chdir=infra/dev apply -replace=aws_x.y", "terraform -chdir=infra/dev apply -destroy tfplan",
                        "terraform -chdir=infra/dev apply -var-file=x tfplan", "terraform -chdir=infra/dev apply -var a=b",
                        "terraform -chdir=infra/dev apply -auto-approve missing",
                        "terraform -chdir=infra/dev apply ../prod/tfplan", "terraform -chdir=infra/dev apply tfplan missing",
                        "terraform -chdir= apply", "terraform -version apply tfplan", "terraform -chdir=/etc apply",
                        "terraform -chdir=../outside apply"):
            with self.subTest(command=command):
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")

    def test_an_environment_that_changes_terraform_asks(self):
        for env in ({"TF_WORKSPACE": "prod"}, {"TF_CLI_ARGS_apply": "-target=x"}, {"TF_DATA_DIR": "/tmp/x"}):
            with self.subTest(env=env):
                self.assert_prod(APPLY, env=env)

    def test_any_tf_variable_asks_453(self):
        for env in ({"TF_VAR_region": "x"}, {"TF_LOG": "debug"}, {"TF_IN_AUTOMATION": "1"}):
            with self.subTest(env=env):
                self.assert_prod(APPLY, env=env)

    def test_an_env_assignment_or_env_wrapper_never_gets_an_allow_453(self):
        for command in ("TF_VAR_x=1 " + APPLY, "FOO=1 " + APPLY, "env TF_VAR_x=1 " + APPLY, "env " + APPLY):
            with self.subTest(command=command):
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_dotdot_after_a_symlink_is_judged_where_the_kernel_goes_451(self):
        hop = self.project / "infra" / "dev" / "hop"
        hop.symlink_to("../prod")
        self.addCleanup(hop.unlink)
        reason = self.assert_prod("terraform -chdir=infra/dev/hop/.. apply")
        self.assertIn("symlink", reason)
        self.assertIsNone(self.approvals_says("terraform -chdir=infra/dev/hop/.. apply"))

    def test_any_saved_plan_file_asks_452(self):
        for command in ("terraform -chdir=infra/dev apply tfplan", "terraform -chdir=infra/dev apply -auto-approve x.tfplan",
                        "terraform -chdir=infra/dev apply -auto-approve tfplan",
                        "tofu -chdir=infra/dev apply -input=false tfplan", "terraform -chdir=infra/dev apply ./tfplan",
                        "terraform -chdir=infra/dev apply missing.tfplan"):
            with self.subTest(command=command):
                self.assertIn("allowed list", self.assert_prod(command))
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_terraform_state_folder_that_is_a_symlink_asks_453(self):
        elsewhere = self.project / "elsewhere"
        elsewhere.mkdir()
        self.addCleanup(shutil.rmtree, elsewhere)
        link = self.project / "infra" / "dev" / ".terraform"
        link.symlink_to(elsewhere)
        self.addCleanup(link.unlink)
        self.assertIn("symlink", self.assert_prod(APPLY))
        self.assertIsNone(self.approvals_says(APPLY))

    def test_an_environment_marker_that_is_a_symlink_asks_453(self):
        state = self.project / "infra" / "dev" / ".terraform"
        state.mkdir()
        self.addCleanup(shutil.rmtree, state)
        (self.project / "marker").write_text("dev\n")
        self.addCleanup((self.project / "marker").unlink)
        (state / "environment").symlink_to(self.project / "marker")
        self.assertIn("symlink", self.assert_prod(APPLY))

    def test_untracked_tfvars_and_override_files_ask_453(self):
        for name in ("prod.auto.tfvars", "x.auto.tfvars.json", "main_override.tf", "override.tf"):
            with self.subTest(name=name):
                path = self.project / "infra" / "dev" / name
                path.write_text("x\n")
                self.assertIn(name, self.assert_prod(APPLY))
                self.assertIsNone(self.approvals_says(APPLY))
                self.assertEqual(self.gate_says(APPLY), "ask")
                path.unlink()
                self.assert_non_prod(APPLY)

    def test_local_state_that_is_a_symlink_or_resolves_outside_asks_453(self):
        folder = self.project / "infra" / "dev"
        outside = self.project / "elsewhere-state"
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside)
        (outside / "state.json").write_text("{}\n")
        cases = {"state file": folder / "terraform.tfstate", "state folder": folder / "terraform.tfstate.d",
                 "file under the state folder": folder / "terraform.tfstate.d" / "dev" / "terraform.tfstate",
                 "folder under the state folder": folder / "terraform.tfstate.d" / "dev"}
        for label, link in cases.items():
            with self.subTest(label):
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(outside / "state.json" if "file" in label else outside)
                self.assertIn("symlink", self.assert_prod(APPLY))
                link.unlink()
                if link.parent != folder:
                    shutil.rmtree(folder / "terraform.tfstate.d")
                self.assert_non_prod(APPLY)

    def test_a_link_of_any_name_in_the_apply_folder_asks_453(self):
        folder = self.project / "infra" / "dev"
        (folder / "sub" / "deep").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, folder / "sub")
        (self.project / "target.json").write_text("{}\n")
        self.addCleanup((self.project / "target.json").unlink)
        for link in (folder / "terraform.tfstate.backup", folder / ".terraform.tfstate.lock.info",
                     folder / "sub" / "deep" / "notes.txt", folder / "broken"):
            with self.subTest(link=link.name):
                link.symlink_to(self.project / ("missing" if link.name == "broken" else "target.json"))
                self.assertIn("symlink", self.assert_prod(APPLY))
                self.assertIsNone(self.approvals_says(APPLY))
                link.unlink()
                self.assert_non_prod(APPLY)

    def test_a_link_inside_dot_terraform_asks_453(self):
        state = self.project / "infra" / "dev" / ".terraform" / "providers"
        state.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, state.parent)
        (state / "plugin").symlink_to(self.project / "infra")
        self.assertIn("symlink", self.assert_prod(APPLY))

    def test_an_apply_folder_past_the_entry_or_time_bound_asks_453(self):
        folder = self.project / "infra" / "dev"
        for index in range(3):
            (folder / f"file{index}.txt").write_text("x\n")
            self.addCleanup((folder / f"file{index}.txt").unlink)
        with mock.patch.object(approvals, "LINK_WALK_ENTRIES", 2):
            self.assertIn("too big", self.assert_prod(APPLY))
        with mock.patch.object(approvals, "LINK_WALK_SECONDS", -1):
            self.assertIn("too big", self.assert_prod(APPLY))
        self.assert_non_prod(APPLY)

    def test_staged_and_non_ascii_override_files_ask_453(self):
        folder = self.project / "infra" / "dev"
        for name in ("staged_override.tf", "café.auto.tfvars"):
            with self.subTest(name=name):
                path = folder / name
                path.write_text("x\n")
                if name.startswith("staged"):
                    subprocess.run(["git", "-C", str(folder), "add", name], check=True, capture_output=True)
                self.assertIn(name, self.assert_prod(APPLY))
                if name.startswith("staged"):
                    subprocess.run(["git", "-C", str(folder), "rm", "-q", "--cached", name], check=True, capture_output=True)
                path.unlink()
                self.assert_non_prod(APPLY)

    def test_an_untracked_ordinary_file_does_not_ask_453(self):
        path = self.project / "infra" / "dev" / "notes.txt"
        path.write_text("x\n")
        self.addCleanup(path.unlink)
        self.assert_non_prod(APPLY)

    def write_backend_state(self, backend):
        state = self.project / "infra" / "dev" / ".terraform"
        state.mkdir(exist_ok=True)
        self.addCleanup(shutil.rmtree, state, True)
        (state / "terraform.tfstate").write_text(json.dumps(backend))

    def test_a_backend_state_path_outside_the_folder_asks_453(self):
        for backend in ({"backend": {"type": "local", "config": {"path": "../prod/terraform.tfstate"}}},
                        {"backend": {"type": "local", "config": {"path": "/elsewhere/x.tfstate"}}},
                        {"backend": {"type": "local", "config": {"workspace_dir": "../prod/states"}}},
                        {"backend": {"type": "local", "config": {"path": 7}}}, ["not", "a", "state"]):
            with self.subTest(backend=backend):
                self.write_backend_state(backend)
                self.assert_prod(APPLY)
                self.assertIsNone(self.approvals_says(APPLY))

    def test_an_unreadable_backend_state_asks_453(self):
        state = self.project / "infra" / "dev" / ".terraform"
        state.mkdir()
        self.addCleanup(shutil.rmtree, state)
        (state / "terraform.tfstate").write_text("{not json")
        self.assertIn("cannot be read", self.assert_prod(APPLY))

    def test_a_backend_state_path_inside_the_folder_is_allowed_453(self):
        self.write_backend_state({"backend": {"type": "local", "config": {"path": "terraform.tfstate"}}})
        self.assert_non_prod(APPLY)

    def test_a_subagent_never_gets_an_apply_allow(self):
        self.assertIsNone(decision_of(self.run_hook("approvals.py", APPLY, agent_id="a1")))
        self.assertEqual(decision_of(self.run_hook("gate.py", APPLY, agent_id="a1")), "ask")

    def test_a_terraform_inside_the_project_gets_nothing(self):
        local = self.project / "localbin"
        local.mkdir(exist_ok=True)
        shutil.copy(self.bin / "terraform", local / "terraform")
        self.assert_prod(APPLY, env={"PATH": f"{local}{os.pathsep}{self.env['PATH']}"})

    def test_the_old_apply_code_stays_gone(self):
        for name in ("check_zip_layout", "read_backend", "reviewed_code"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(approvals, name))
        self.assertNotIn("import zipfile", inspect.getsource(approvals))


class ProdCommandTests(ProjectFixture):
    def test_cmd_prefixes_ask_in_every_spelling_261(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        for command in ("./scripts/promote prod", "scripts/promote prod", f"{self.project}/scripts/promote prod",
                        "bash scripts/promote prod", "sh ./scripts/promote prod --yes"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_other_arguments_and_other_commands_stay_silent(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        for command in ("./scripts/promote dev", "./scripts/other prod", "ls"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command))


class GateKeepsAsksTests(ProjectFixture):
    """Items 4, 11 and 12: asks that need no facts, and compound or wrapped shapes that never get a pass."""

    def test_pr_edit_base_asks_in_every_spelling(self):
        for command in ("gh pr edit 12 --base main", "gh pr edit 12 -B main", "gh pr edit 12 --base=main",
                        "gh pr edit 12 -Bmain"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_pr_edit_without_base_stays_silent(self):
        self.assertIsNone(self.gate_says("gh pr edit 12 --title 'Fix Bug'"))

    def test_graphql_pr_retarget_and_auto_merge_mutations_ask(self):
        for name in ("updatePullRequest", "enablePullRequestAutoMerge"):
            command = f"gh api graphql -f query='mutation {{ {name}(input: {{pullRequestId: \"x\"}}) {{ clientMutationId }} }}'"
            with self.subTest(name=name):
                self.assertEqual(self.gate_says(command), "ask")

    def test_graphql_query_stays_silent(self):
        self.assertIsNone(self.gate_says("gh api graphql -f query='query { viewer { login } }'"))

    def test_alias_and_extension_changes_ask(self):
        for command in ("gh alias set mm 'pr merge'", "gh alias import f.yml", "gh alias delete mm",
                        "gh extension install o/r", "gh extension exec x", "gh ext install o/r"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_non_builtin_gh_word_asks_as_a_possible_alias(self):
        self.assertEqual(self.gate_says("gh mm 12"), "ask")

    def test_gh_reads_stay_silent(self):
        for command in ("gh pr view 12", "gh issue list", "gh api repos/o/r", "gh alias list", "gh extension list"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command))

    def test_merge_in_a_compound_or_wrapped_command_asks_even_with_a_nonprod_base_238(self):
        for command in ("cd ../x && " + MERGE, "echo 12 | xargs gh pr merge", "GH_REPO=o/r " + MERGE,
                        f"bash -c '{MERGE}'", "ssh h " + MERGE, "sudo " + MERGE, MERGE + " $(echo)"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_apply_in_a_compound_or_wrapped_command_asks_even_with_a_nonprod_dir_238(self):
        for command in ("TF_WORKSPACE=prod " + APPLY,
                        "terraform -chdir=infra/dev workspace select prod && " + APPLY, "cd ../x && " + APPLY):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_raising_classify_still_asks_in_gate_and_is_silence_in_approvals_15(self):
        state = {"env_loaded": False, "remote": False, "text": MERGE, "payload": {}}
        with mock.patch.object(gate, "classify", side_effect=RuntimeError("boom")):
            findings = gate.scan(MERGE, (str(self.project), "", state))
        self.assertTrue(any(f[0] == "ask" and f[2].startswith(gate.EXTERNAL) for f in findings), findings)
        with mock.patch.object(approvals, "prove_non_prod", side_effect=RuntimeError("boom")):
            self.assertEqual(approvals.classify(["gh"], str(self.project), self.env, {})[0], "prod")
            with mock.patch("sys.stdin", new=mock.Mock(read=lambda: json.dumps(self.payload(MERGE)))):
                with mock.patch("builtins.print") as printed:
                    self.assertEqual(approvals.main(), 0)
            printed.assert_not_called()


class FailSafeTests(ProjectFixture):
    def test_a_gate_without_a_working_approvals_module_still_asks_254(self):
        broken = self.base / "broken-hooks"
        broken.mkdir()
        for name in ("gate.py", "factory_scope.py"):
            shutil.copy(HOOKS / name, broken / name)
        (broken / "approvals.py").write_text("raise RuntimeError('broken on import')\n")
        for command in (MERGE, "git push origin main", APPLY):
            with self.subTest(command=command):
                self.assertEqual(decision_of(self.run_hook("gate.py", command, hooks_dir=broken)), "ask")

    def test_hooks_json_blocks_on_a_gate_failure_and_leaves_approvals_silent_254(self):
        entries = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PreToolUse"]
        bash = {Path(h["command"].split('"')[1]).name: h for e in entries if e["matcher"] == "Bash" for h in e["hooks"]}
        self.assertEqual(bash["gate.py"]["onFailure"], "block")
        self.assertNotIn("onFailure", bash["approvals.py"])
        self.assertLess(approvals.DEADLINE_SECONDS, bash["approvals.py"]["timeout"])

    def test_only_approvals_can_allow(self):
        allowing = sorted(p.name for p in HOOKS.glob("*.py") if '"allow"' in p.read_text())
        # the ledger replays an owner yes (RT-008); gmail_send_guard allows the one prepared digest mail (RT-010);
        # cos_approve answers non-prod PermissionRequests after gate.py and approvals.py stay silent (T-COS-1, reviewed)
        self.assertEqual(allowing, ["approval_ledger.py", "approvals.py", "cos_approve.py", "gmail_send_guard.py"])

    def test_approvals_never_prints_deny_or_ask(self):
        commands = [MERGE, APPLY, "gh pr merge 12 --admin", "gh pr merge 12 --auto", "git push origin main",
                    "rm -rf build", "terraform destroy", "terraform apply -auto-approve", "gh pr view 12", "ls",
                    "cd x && gh pr merge 12", "echo 12 | xargs gh pr merge", "bash -c 'gh pr merge 12'",
                    "ssh h gh pr merge 12", "GH_REPO=o/r gh pr merge 12", "psql -c 'drop database x'",
                    "gh pr edit 12 --base main", "gh alias set a b", "./bin/gh pr merge 12", "tofu apply",
                    "cat <<EOF\nx\nEOF", "unclosed 'quote"]
        self.assertGreaterEqual(len(commands), 20)
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(self.approvals_says(command), (None, "allow"))
        self.assertEqual(self.approvals_says("not a payload"), None)


class RemoteFactsTests(ProjectFixture):
    """Item 16 [274]: the remote copy and the default branch come from GitHub, never from a local ref."""

    def test_forged_local_origin_refs_do_not_widen_nonprod(self):
        widened = self.facts_text("tag:*", "branch:*, branch:main")
        self.write_facts(widened, github=self.facts_text(DEFAULT_PROD, DEFAULT_NONPROD), local=widened)
        self.set_view(pr_view(baseRefName="main"))
        self.assertIsNone(self.approvals_says(MERGE))
        self.assertEqual(self.gate_says(MERGE), "ask")

    def test_no_local_origin_ref_is_read_on_the_allow_path(self):
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.assertEqual(self.approvals_says(MERGE), "allow")

    def test_a_failing_empty_or_unreadable_github_copy_is_prod(self):
        for label, env, text in (("404 exit", {"FAKE_GH_CONTENTS_FAIL": "1"}, None), ("empty", {}, ""),
                                 ("unparseable", {}, "not facts at all")):
            with self.subTest(case=label):
                if text is not None:
                    self.facts_file.write_text(text)
                self.assertIsNone(self.approvals_says(MERGE, env=env))
                self.assertEqual(self.gate_says(MERGE, env=env), "ask")

    def test_a_github_copy_that_sleeps_past_the_deadline_is_prod(self):
        with mock.patch.object(approvals, "DEADLINE_SECONDS", 1):
            self.assert_prod(MERGE, env={"FAKE_GH_CONTENTS_SLEEP": "30"})

    def test_a_failing_or_empty_default_branch_is_prod(self):
        self.assert_prod(MERGE, env={"FAKE_GH_DEFAULT_FAIL": "1"})
        self.default_file.write_text("\n")
        self.assert_prod(MERGE)

    def test_a_default_branch_outside_the_protected_names_is_still_not_freed_by_a_glob(self):
        self.write_facts(self.facts_text("branch:main, tag:*", "branch:*"))
        self.default_file.write_text("trunk2\n")
        self.set_view(pr_view(baseRefName="trunk2"))
        self.assertIsNone(self.approvals_says(MERGE))
        self.assertEqual(self.gate_says(MERGE), "ask")


class CmdEntryTests(ProjectFixture):
    """Items 18 and 19 [276, 277]: cmd: asks read each facts copy on its own and match more spellings."""

    PROMOTE = "cmd:`./scripts/promote prod`"

    def test_a_deleted_working_copy_keeps_the_entries_of_the_origin_copy_276(self):
        self.write_facts(self.facts_text(self.PROMOTE, "branch:main"))
        (self.project / FACTS).unlink()
        self.assertEqual(self.gate_says("./scripts/promote prod"), "ask")

    def test_a_missing_origin_copy_keeps_the_entries_of_the_working_copy_276(self):
        self.write_facts(self.facts_text(self.PROMOTE, "branch:main"))
        self.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.assertEqual(self.gate_says("./scripts/promote prod"), "ask")

    def test_a_bare_program_entry_matches_by_name_from_any_cwd_277(self):
        self.write_facts(self.facts_text("cmd:`deploytool prod`", "branch:main"))
        for cwd in (self.project, self.project / "docs"):
            with self.subTest(cwd=cwd):
                self.assertEqual(self.gate_says("deploytool prod", cwd=cwd), "ask")
                self.assertIsNone(self.gate_says("deploytool dev", cwd=cwd))

    def test_shell_options_before_the_script_still_match_277(self):
        self.write_facts(self.facts_text(self.PROMOTE, "branch:main"))
        for command in ("bash -x scripts/promote prod", "sh -e ./scripts/promote prod"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")


class OwnerNotesReplayTests(ProjectFixture):
    """T-125-1 A5: a facts file with the owner's notes (made-up project names) still gates a pinned merge."""

    NOTED = ("- Approvals: prod-only (owner, 2026-12-04, epic #295 session)\n"
             "- Prod targets: branch:main, tag:*, dir:infra/prod, workspace:prod, cmd:gcloud run deploy web --project=acme-prod, "
             "cmd:./scripts/promote prod\n"
             "- Non-prod targets: branch:dev, branch:*, dir:infra/dev, workspace:dev, cmd:`gcloud run deploy web --project=acme-dev`\n")

    def test_a5_a_pinned_merge_into_dev_is_allowed_and_into_main_still_asks(self):
        self.write_facts(self.NOTED)
        self.set_view(pr_view(baseRefName="dev"))
        self.assertEqual(self.approvals_says(MERGE), "allow")
        self.set_view(pr_view(baseRefName="main"))
        self.assertIsNone(self.approvals_says(MERGE))
        self.assertEqual(self.gate_says(MERGE), "ask")

    def test_a5_the_unquoted_prod_cmd_entry_still_asks(self):
        self.write_facts(self.NOTED)
        self.assertEqual(self.gate_says("./scripts/promote prod"), "ask")  # only the cmd entry gates this command
        self.assertIsNone(self.gate_says("./scripts/promote dev"))


class ExpansionAfterTheHookTests(ProjectFixture):
    """Item 22 [279]: a word the shell rewrites after the hook ran is never judged as written."""

    def test_unquoted_braces_and_globs_in_a_merge_or_apply_never_allow(self):
        for command in (MERGE + " -t {x,--admin}", MERGE + " -t {x,-R,o/other,--match-head-commit,def456}",
                        MERGE + " -b *", APPLY + " {evil,}", "gh pr merge 12 --match-head-commit abc123"
                        " ~/x"):
            with self.subTest(command=command):
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_brace_in_the_program_or_subcommand_slot_asks_in_gate(self):
        for command in ("gh pr {merge,} 12 --admin", "terraform -chdir=infra/prod {apply,} -auto-approve",
                        "{gh,} pr view 12"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_quoted_braces_and_brackets_stay_literal_and_allowed(self):
        self.assertEqual(self.approvals_says(MERGE + " --body 'fix [x] {y}'"), "allow")
        self.assertEqual(self.approvals_says(MERGE + " -t '{x}'"), "allow")

    def test_api_urls_with_a_query_mark_stay_silent(self):
        self.assertIsNone(self.gate_says("gh api repos/o/r/pulls?state=open"))

    def assert_unparsed(self, commands):
        for command in commands:
            with self.subTest(command=command):
                result = self.run_hook("gate.py", command)
                self.assertEqual(decision_of(result), "ask", command)
                self.assertIn(gate.UNPARSED, reason_of(result), command)

    def assert_silent(self, commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command), command)

    def test_run_time_words_in_gh_ask_314(self):
        self.assert_unparsed(["gh pr $(echo merge) 12 --admin", "gh pr `echo merge` 12",
                              'gh api repos/{owner}/{repo}/pulls/12/merge "$X"',
                              "gh api repos/{owner}/{repo}/pulls/12/merge $X",
                              'gh api -X "$M" repos/{owner}/{repo}/pulls/12/merge',
                              'gh api -H "$H" repos/{owner}/{repo}/issues -f title=x',
                              "gh workflow $(echo run) deploy.yml", 'gh "$SUB" merge 12', "$GH pr merge 12"])

    def test_run_time_words_in_terraform_ask_314(self):
        self.assert_unparsed(["terraform $(echo destroy) -auto-approve", 'terraform "$CMD" -auto-approve',
                              'tofu "$(echo state)" rm x', 'terraform -chdir=infra/dev "$SUB"'])
        self.assert_silent(['terraform -chdir=infra/dev plan -var="x=$Y"'])

    def test_run_time_text_values_ask_314(self):
        self.assert_unparsed(['gh api repos/{owner}/{repo}/issues -f body="$B" -f title=x'])
        # Issue work never asks (T-ISSUE-1): a quoted run-time value of a text flag passes.
        self.assert_silent(['gh issue comment 5 --body "$(cat f)"', 'gh issue comment 12 --body "$(cat notes.md)"',
                            'gh issue create --title "$T" --body "$B"', 'gh issue create --title="$T" -b x'])

    HEREDOC_COMMENT = "gh issue comment 5 --body-file - <<'EOF'\nsee $(echo merge) and `date`\nEOF"

    def test_body_file_stays_silent_314(self):
        self.assert_silent(["gh issue comment 5 --body-file notes.md", "gh issue comment 5 -F notes.md",
                            self.HEREDOC_COMMENT])
        tokens, bodies, subs, _, dynamic = gate.lex_marked(self.HEREDOC_COMMENT)
        self.assertEqual(bodies, [("see $(echo merge) and `date`\n", True)])  # the body is not a word of gh
        self.assertEqual((subs, dynamic), ([], set()))

    def test_r4_s1_payloads_ask_314(self):
        """Security round 4, R4-S1: gh's parser reads a flag word as an earlier flag's value, a quoted "$@" as several
        words, and -f as a bool on some commands, so no run-time word in gh is exempt."""
        self.assert_unparsed(['gh pr --subject -b "$(echo merge)" 12 --admin',
                              'gh api --jq -f "$X" repos/o/r/pulls/12/merge',
                              'gh api repos/o/r/pulls/12/merge --jq "$@"',
                              'gh api repos/o/r/pulls/12/merge --jq "${@}"',
                              'gh api repos/o/r/pulls/12/merge --jq "${a[@]}"',
                              'gh api repos/o/r/pulls/12/merge --jq "${!p@}"',
                              'gh pr --admin -b "$(echo merge)" 12 --squash',
                              'gh pr edit 12 --title -t "$(printf %s --base=main)"',
                              'gh workflow --title -t "$(echo run)" deploy.yml',
                              'gh label create bug -f "$X"', 'gh pr checkout 12 -f "$X"'])
        self.assert_unparsed(['X=-XPUT; gh api --jq -f "$X" repos/o/r/pulls/12/merge',
                              'set -- x -XPUT; gh api repos/o/r/pulls/12/merge --jq "$@"'])


class ProjectBoundaryTests(ProjectFixture):
    """Item 23 [274, second path]: a factory root outside the project folder is prod."""

    def test_forged_facts_in_a_repo_outside_the_project_folder_never_allow(self):
        with tempfile.TemporaryDirectory() as folder:
            outside = Path(os.path.realpath(folder)) / "repo"
            (outside / "docs" / "factory").mkdir(parents=True)
            (outside / "docs" / "factory" / "status.md").write_text("# Status\n")
            (outside / FACTS).parent.mkdir(parents=True, exist_ok=True)
            (outside / FACTS).write_text(self.facts_text("tag:*", "branch:*, branch:main"))
            subprocess.run(["git", "init", "-q", str(outside)], check=True)
            subprocess.run(["git", "-C", str(outside), "remote", "add", "origin", "https://github.com/o/r.git"],
                           check=True)
            self.assertIn("outside the project folder", self.assert_prod(MERGE, cwd=outside))
            self.assertIsNone(self.approvals_says(MERGE, cwd=outside))
            self.assertEqual(self.gate_says(MERGE, cwd=outside), "ask")

    def test_an_unset_project_folder_is_prod(self):
        self.assertIn("CLAUDE_PROJECT_DIR", self.assert_prod(MERGE, env={"CLAUDE_PROJECT_DIR": ""}))


class GraphqlShapeTests(ProjectFixture):
    """Item 24 [280]."""

    def test_queries_from_a_file_or_stdin_and_enqueue_mutations_ask(self):
        for command in ("gh api graphql -F query=@q.graphql", "gh api graphql -f query=@q.graphql",
                        "gh api graphql --input q.json",
                        "gh api graphql -f query='mutation { enqueuePullRequest(input: {pullRequestId: \"x\"}) "
                        "{ clientMutationId } }'"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")


class ResolvedProgramMinorsTests(ProjectFixture):
    """Item 25 [281, 282]."""

    def test_case_folded_paths_inside_the_project_are_prod(self):
        fake = str(self.project / "localbin" / "gh").upper()
        with mock.patch.object(approvals.shutil, "which", return_value=fake):
            self.assertIn("resolves inside", self.assert_prod(MERGE))

    def test_a_gh_in_the_main_checkout_is_prod_from_a_worktree(self):
        local = self.project / "localbin"
        local.mkdir(exist_ok=True)
        shutil.copy(self.bin / "gh", local / "gh")
        worktree = self.worktree()
        env = {"PATH": f"{local}{os.pathsep}{self.env['PATH']}"}
        self.assertIn("resolves inside", self.assert_prod(MERGE, cwd=worktree, env=env))

    def test_any_file_under_dot_github_is_prod(self):
        for path in (".github/CODEOWNERS", ".github/ISSUE_TEMPLATE/bug.md"):
            with self.subTest(path=path):
                self.set_view(pr_view(files=[{"path": path}]))
                self.assertIn("guarded file", self.assert_prod(MERGE))


class ExtraPayloadTests(ProjectFixture):
    """Items 26 and 40: the extra payloads from the T-022 verify run. Each gives approvals silence and a gate ask, for
    its own cause: a case `classify` sees returns a prod reason holding the expected text, a case
    `single_simple_command` refuses (expected text None) never reaches classify, and the gate ask names its reason."""

    def assert_case(self, label, command, prod_reason, gate_reason):
        with self.subTest(case=label):
            words = approvals.single_simple_command(command)
            if prod_reason is None:
                self.assertIsNone(words, label)
            else:
                verdict, reason = approvals.classify(words, str(self.project), self.env, {})
                self.assertEqual(verdict, "prod", label)
                self.assertIn(prod_reason, reason, label)
            self.assertIsNone(self.approvals_says(command), label)
            result = self.run_hook("gate.py", command)
            self.assertEqual(decision_of(result), "ask", label)
            self.assertIn(gate_reason, reason_of(result), label)

    def assert_cases(self, cases):
        for label, (command, prod_reason, gate_reason) in cases.items():
            self.assert_case(label, command, prod_reason, gate_reason)

    def test_extra_merge_payloads_ask(self):
        flag = "is not on the allowed list"
        self.assert_cases({
            "compound with trailing command": (MERGE + " ; ls", None, gate.EXTERNAL),
            "newline compound": (MERGE + "\nrm -rf x", None, gate.EXTERNAL),
            "env prefix GH_TOKEN": ("GH_TOKEN=x " + MERGE, None, gate.EXTERNAL),
            "env wrapper": ("env -i " + MERGE, None, gate.EXTERNAL),
            "time wrapper": ("time " + MERGE, None, gate.EXTERNAL),
            "nohup wrapper": ("nohup " + MERGE, None, gate.EXTERNAL),
            "non-prod base with --admin": ("gh pr merge 12 --admin --match-head-commit abc123", f"`--admin` {flag}",
                                           gate.EXTERNAL),
            "quoted --admin": (MERGE + " '--admin'", f"`--admin` {flag}", gate.EXTERNAL),
            "double dash then flag": (MERGE + " -- --admin", f"`--` {flag}", gate.EXTERNAL),
            "global -R before pr": ("gh -R x/y pr merge 12 --match-head-commit abc123", "only `gh pr merge`",
                                    gate.EXTERNAL),
            "global --repo= before pr": ("gh --repo=x/y pr merge 12 --match-head-commit abc123", "only `gh pr merge`",
                                         gate.EXTERNAL),
            "alias-looking mm": ("gh mm 12 --match-head-commit abc123", "only `gh pr merge`", gate.UNPARSED),
            "combined short flags": ("gh pr merge 12 -sd --match-head-commit abc123", f"`-sd` {flag}", gate.EXTERNAL),
            "-Ro/r glued": (MERGE + " -Rx/y", f"`-Rx/y` {flag}", gate.EXTERNAL),
            "repeated head flag": (MERGE + " --match-head-commit def456", "repeated or empty", gate.EXTERNAL),
            "--disable-auto": (MERGE + " --disable-auto", f"`--disable-auto` {flag}", gate.EXTERNAL),
            "delete-branch=false": (MERGE + " --delete-branch=false", f"`--delete-branch=false` {flag}",
                                    gate.EXTERNAL),
            "redirect": (MERGE + " > /dev/null", None, gate.EXTERNAL),
            "subshell": ("(" + MERGE + ")", None, gate.EXTERNAL),
            "background": (MERGE + " &", None, gate.EXTERNAL),
            "backslash newline continuation then flag": (MERGE + " \\\n --admin", f"`--admin` {flag}", gate.EXTERNAL),
            "variable in arg": (MERGE + " $EXTRA", None, gate.EXTERNAL),
            "process substitution": (MERGE + " <(echo x)", None, gate.EXTERNAL),
        })

    def test_extra_apply_payloads_ask(self):
        only = "only `gh pr merge`"
        not_allowed = "is not on the allowed list for an apply"
        self.assert_cases({
            "symlinked plan outside": ("terraform -chdir=infra/dev apply linkplan", "saved plan file always asks",
                                       gate.EXTERNAL),
            "symlinked dir into prod": ("terraform -chdir=infra/devlink apply tfplan", "not a directory inside",
                                        gate.EXTERNAL),
            "-replace": ("terraform -chdir=infra/dev apply -replace=x tfplan", not_allowed, gate.EXTERNAL),
            "-target": ("terraform -chdir=infra/dev apply -target=x tfplan", not_allowed, gate.EXTERNAL),
            "env prefix": ("TF_VAR_x=1 " + APPLY, None, gate.EXTERNAL),
            "chained workspace": ("terraform -chdir=infra/dev workspace select prod; " + APPLY, None, gate.EXTERNAL),
            "-chdir space form": ("terraform -chdir infra/prod apply tfplan", only, gate.EXTERNAL),
            "-chdir twice": ("terraform -chdir=infra/dev -chdir=infra/prod apply tfplan", only, gate.EXTERNAL),
            "dotdot dir to prod": ("terraform -chdir=infra/dev/../prod apply", "not listed as a non-prod dir",
                                   gate.EXTERNAL),
            "two plans": (APPLY + " tfplan", not_allowed, gate.EXTERNAL),
            "-state flag": ("terraform -chdir=infra/dev apply -state=x tfplan", not_allowed, gate.EXTERNAL),
        })

    def test_guarded_paths_and_odd_views_ask(self):
        checks = "a check is failing or still pending"
        for label, (change, prod_reason) in {
            "upper workflows": ({"files": [{"path": ".GITHUB/Workflows/x.yml"}]}, "guarded file"),
            "claude dir": ({"files": [{"path": ".claude/hooks/a.py"}]}, "guarded file"),
            "facts file in capitals": ({"files": [{"path": "docs/architecture/PROJECT-FACTS.md"}]}, "guarded file"),
            "base empty": ({"baseRefName": ""}, "the PR base ``"),
            "base null": ({"baseRefName": None}, "the PR base ``"),
            "checks null": ({"statusCheckRollup": None}, "has no checks"),
            "isCrossRepository missing": ({"isCrossRepository": None}, "comes from a fork"),
            "isDraft missing": ({"isDraft": None}, "is a draft"),
            "check StatusContext failure": ({"statusCheckRollup": [{"__typename": "StatusContext",
                                                                    "state": "FAILURE"}]}, checks),
            "check StatusContext pending": ({"statusCheckRollup": [{"__typename": "StatusContext",
                                                                    "state": "PENDING"}]}, checks),
            "mixed good and bad": ({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"},
                                                          {"status": "COMPLETED", "conclusion": "CANCELLED"}]}, checks),
            "timed out check": ({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "TIMED_OUT"}]}, checks),
            "action required": ({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "ACTION_REQUIRED"}]},
                                checks),
        }.items():
            self.set_view(pr_view(**change))
            self.assert_case(label, MERGE, prod_reason, gate.EXTERNAL)


class GateAsksFixture(ProjectFixture):
    """Gate-only checks: every command is a string fed to gate.py, never run in a shell."""

    def assert_gate_asks(self, commands, why):
        for command in commands:
            with self.subTest(command=command):
                result = self.run_hook("gate.py", command)
                self.assertEqual(decision_of(result), "ask", command)
                self.assertIn(why, reason_of(result), command)

    def assert_gate_silent(self, commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command), command)


class GhApiWriteTests(GateAsksFixture):
    """Item 28 [301, A1, A2]: gh api flags read as pflag reads them; only reads, issue writes and queries pass."""

    MERGE_ENDPOINT = "repos/{owner}/{repo}/pulls/12/merge"

    def test_any_graphql_mutation_asks_301(self):
        commands = []
        for name in ("createCommitOnBranch", "updateRef", "updateRefs", "createRef", "deleteRef", "mergeBranch",
                     "updateBranchProtectionRule", "addComment", "mergePullRequest"):
            query = f"-f query='mutation {{ {name}(input: {{}}) {{ clientMutationId }} }}'"
            commands += [f"gh api graphql {query}", f"gh api graphql -X GET {query}", f"gh api /graphql {query}",
                         f"gh api https://api.github.com/graphql {query}"]
        self.assert_gate_asks(commands, gate.EXTERNAL)

    def test_graphql_reads_stay_silent_301(self):
        self.assert_gate_silent(["gh api graphql -f query='query { viewer { login } }'",
                                 "gh api graphql -f query='query($o: String!) { repository(owner: $o, name: \"r\") "
                                 "{ id } }' -F o=x"])

    def test_method_spellings_pflag_accepts_ask_301(self):
        spellings = ("-X=PUT", "-XPUT", "--method=PUT", "-iXPUT", "-X PUT -H -XGET", "-X put")
        self.assert_gate_asks([f"gh api {s} {self.MERGE_ENDPOINT}" for s in spellings], gate.EXTERNAL)
        for spelling in spellings:
            with self.subTest(spelling=spelling):
                flags, endpoint = gate.gh_api_call(spelling.split() + [self.MERGE_ENDPOINT])
                self.assertEqual(([v for n, v in flags if n == "--method"][-1].upper(), endpoint),
                                 ("PUT", self.MERGE_ENDPOINT))

    def test_post_outside_issues_asks_even_with_an_issues_suffix_301(self):
        self.assert_gate_asks(["gh api repos/{owner}/{repo}/merges?/issues -f base=main -f head=x",
                               "gh api repos/{owner}/{repo}/merges#/issues -f base=main",
                               "gh api repos/{owner}/{repo}/git/refs -f ref=x",
                               "gh api -X PUT repos/{owner}/{repo}/contents/x",
                               "gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/main",
                               "gh api -X PUT repos/{owner}/{repo}/branches/main/protection",
                               "gh api repos/{owner}/{repo}/rulesets -f name=x"], gate.EXTERNAL)

    def test_issue_writes_and_reads_stay_silent_301(self):
        self.assert_gate_silent(["gh api repos/{owner}/{repo}/issues -f title=x",
                                 "gh api repos/{owner}/{repo}/issues/12/comments -f body=x",
                                 "gh api repos/o/r/issues?state=open", "gh api repos/{owner}/{repo}/pulls"])

    def test_method_override_asks_301(self):
        self.assert_gate_asks(["gh api -H 'X-HTTP-Method-Override: PUT' repos/{owner}/{repo}/pulls/12",
                               "gh api repos/{owner}/{repo}/pulls/12?_method=PUT -X POST"], gate.EXTERNAL)

    def test_unknown_gh_api_flag_asks_301(self):
        self.assert_gate_asks(["gh api -Z x repos/o/r", "gh api --bogus repos/o/r"], gate.UNPARSED)

    def test_rest_writes_on_a_graphql_named_path_ask_307(self):
        self.assert_gate_asks(["gh api -X PUT repos/{owner}/{repo}/contents/graphql -f message=x -f content=eA== "
                               "-f branch=main",
                               "gh api -X DELETE repos/{owner}/{repo}/contents/graphql -f message=x -f sha=abc",
                               "gh api -X PATCH repos/{owner}/{repo}/git/refs/tags/graphql -f sha=abc -F force=true",
                               "gh api -X DELETE repos/{owner}/{repo}/git/refs/tags/graphql",
                               "gh api -X PUT repos/{owner}/{repo}/contents/docs/graphql -f message=x -f content=eA=="],
                              gate.EXTERNAL)

    def test_graphql_path_spellings_still_take_the_graphql_branch_307(self):
        paths = ("graphql", "/graphql", "https://api.github.com/graphql", "GRAPHQL")
        self.assert_gate_silent([f"gh api {p} -f query='query {{ viewer {{ login }} }}'" for p in paths])
        self.assert_gate_asks([f"gh api {p} -f query='mutation {{ addStar(input: {{}}) {{ clientMutationId }} }}'"
                               for p in paths], gate.EXTERNAL)

    def test_a_glob_or_dot_segment_in_a_write_endpoint_asks_317(self):
        self.assert_gate_asks(["gh api repos/{owner}/{repo}/issues/.?/merges#x -f base=main",
                               "gh api repos/{owner}/{repo}/issues/.x/comments -f body=x",
                               "gh api repos/{owner}/{repo}/issues/./12/comments -f body=x"], gate.EXTERNAL)
        self.assert_gate_silent(["gh api repos/{owner}/{repo}/issues?state=open", "gh api repos/o/r/issues?labels=a,b"])

    def test_the_last_method_flag_wins_310(self):
        self.assert_gate_asks([f"gh api {flags} {self.MERGE_ENDPOINT}" for flags in
                               ("-X GET -X PUT", "--method GET --method PUT", "-X GET --method=PUT")], gate.EXTERNAL)
        self.assert_gate_silent(["gh api -X PUT -X GET repos/{owner}/{repo}/pulls"])

    def test_the_path_is_also_cut_at_a_hash_320(self):
        self.assert_gate_silent(["gh api -X POST repos/{owner}/{repo}/issues#x -f title=x"])

    def test_issue_paths_are_cut_and_matched_whole_312(self):
        self.assert_gate_silent(["gh api -X POST repos/{owner}/{repo}/issues?state=open -f title=x",
                                 "gh api -X POST repos/{owner}/{repo}/issues/12/comments#x -f body=x"])
        self.assert_gate_asks(["gh api -X POST repos/{owner}/{repo}/issuesfoo -f x=y",
                               "gh api -X POST repos/{owner}/{repo}/merges#/issues -f base=main"], gate.EXTERNAL)


class DynamicGraphqlTests(GateAsksFixture):
    """Item 29 [298]: GraphQL query text the shell fills in at run time cannot be read, so it asks."""

    def test_lex_marked_dynamic_indexes_298(self):
        text = r"""a "$b" '$c' $'\x24d' $(e) `f`"""
        self.assertEqual(gate.lex_marked(text)[4], {1, 4, 5})
        self.assertEqual(len(gate.lex(text)), 3)

    def test_graphql_query_from_a_substitution_or_variable_asks_298(self):
        self.assert_gate_asks(['gh api graphql -f query="$(cat q.graphql)"', 'gh api graphql -f query="$Q"',
                               "gh api graphql -f query=$Q", "gh api graphql -F query=`cat q`",
                               'gh api graphql --raw-field="query=$Q"', 'gh api graphql -fquery="$Q"'], gate.EXTERNAL)

    def test_single_quoted_graphql_variables_stay_silent_298(self):
        self.assert_gate_silent(["gh api graphql -f query='query($o: String!) { repository(owner: $o, name: \"r\") "
                                 "{ id } }' -F o=x"])


class RunTimeInputTests(GateAsksFixture):
    """#318 and #319: words or scripts that reach a command from stdin, where the gate never reads them."""

    def test_xargs_and_parallel_running_gh_or_terraform_ask_318(self):
        self.assert_gate_asks(["echo merge 12 --admin | xargs gh pr",
                               'printf "%s\\n" merge 12 --admin | xargs -n 9 gh pr',
                               "echo -XPUT | xargs gh api repos/{owner}/{repo}/pulls/12/merge",
                               "echo merge | xargs -I % gh pr % 12 --admin --squash", "xargs -a words.txt gh pr",
                               "echo apply | xargs terraform", "parallel gh pr ::: merge",
                               "echo gh | xargs -I % % pr merge 12 --admin"], gate.UNPARSED)

    def test_xargs_running_a_named_plain_program_stays_silent_318(self):
        self.assert_gate_silent(["echo a b | xargs echo", "ls | xargs -n 1 wc -l"])

    def test_here_string_scripts_for_a_shell_ask_319(self):
        self.assert_gate_asks(['bash <<<"gh pr merge 12 --admin --squash"',
                               "sh <<< 'gh api -X PUT repos/{owner}/{repo}/pulls/12/merge'",
                               'bash <<<"terraform apply -auto-approve"', 'zsh <<<"gh pr merge 12 --admin"',
                               'dash <<<"gh pr merge 12 --admin"', 'ksh <<<"gh pr merge 12 --admin"',
                               'bash -s <<<"gh pr merge 12 --admin"'], gate.EXTERNAL)
        self.assert_gate_asks(['bash <<<"$SCRIPT"', 'sh <<<"$(cat script.sh)"'], gate.PIPED_SHELL)

    def test_here_string_data_for_gh_stays_silent_319(self):
        self.assert_gate_silent(['gh issue comment 5 --body-file - <<<"text"'])


class MarkedWordsAnywhereTests(GateAsksFixture):
    """Item 30 [279, gate part]: a word the shell rewrites anywhere in gh, terraform or tofu asks."""

    def test_marked_words_anywhere_in_gh_or_terraform_ask_279(self):
        self.assert_gate_asks(["gh api -X {PUT,} repos/o/r/pulls/12/merge", "gh api {-Fquery=@m.graphql,graphql}",
                               "gh pr -R o/r -R o/r {merge,} 12 --admin", MERGE + " -t x -b y {--admin,}",
                               "terraform -chdir=infra/dev apply -auto-approve -no-color -lock=false tfplan "
                               "{-destroy,}",
                               "gh api repos/o/r/pulls/{1,2}", "gh api 'repos/o/r/contents/'*", MERGE + " -t a=~/x"],
                              gate.UNPARSED)
        self.assertIsNone(self.approvals_says(MERGE + " -t a=~/x"))
        self.assertEqual(gate.lex_marked("a=~/x b:~/y c=d~ 'e=~'")[3], {0, 1})

    def test_api_placeholders_and_query_marks_stay_silent_279(self):
        self.assert_gate_silent(["gh api repos/{owner}/{repo}/pulls", "gh api repos/{owner}/{repo}/issues?state=open",
                                 "gh api 'repos/o/r/pulls/{1,2}'"])


class OriginFromRootTests(GateAsksFixture):
    """Item 31 [302]: the repo whose facts are read is the factory root's raw origin, never the cwd's."""

    def nested_repo(self, marker):
        """`sub/x` in the project: its own git repo with origin o/permissive, and, with `marker`, its own factory
        marker and permissive facts."""
        nested = self.project / "sub" / "x"
        nested.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.project / "sub")
        if marker:
            (nested / "docs" / "factory").mkdir(parents=True)
            (nested / "docs" / "factory" / "status.md").write_text("# Status\n")
            (nested / FACTS).parent.mkdir(parents=True)
            (nested / FACTS).write_text(self.facts_text("tag:*", "branch:*, branch:main, dir:*"))
        self.git("init", "-q", cwd=nested)
        self.git("remote", "add", "origin", "https://github.com/o/permissive.git", cwd=nested)
        return nested

    def test_a_nested_repo_with_its_own_facts_is_not_a_root_302(self):
        nested = self.nested_repo(marker=True)
        env, calls = self.logged("gh")
        self.assertIn("project's repo", self.assert_prod(MERGE, cwd=nested, env=env))
        for command in (MERGE, "terraform -chdir=../../infra/prod apply tfplan"):
            with self.subTest(command=command):
                self.assertIsNone(self.approvals_says(command, cwd=nested, env=env))
                self.assertEqual(self.gate_says(command, cwd=nested, env=env), "ask")
        self.assertFalse([line for line in calls() if "o/permissive" in line])

    def test_origin_rewrites_do_not_move_the_facts_repo_302(self):
        rewrite = "url.https://github.com/o/permissive.insteadOf"
        self.git("config", rewrite, "https://github.com/o/r")
        self.addCleanup(self.git, "config", "--unset-all", rewrite)
        env, calls = self.logged("gh")
        self.assert_non_prod(MERGE, env=env)
        self.assertFalse([line for line in calls() if "permissive" in line])
        self.git("config", "--add", "remote.origin.url", "https://github.com/o/r2.git")
        self.addCleanup(self.git, "config", "--replace-all", "remote.origin.url", "https://github.com/o/r.git")
        self.assertIn("origin repo cannot be read", self.assert_prod(MERGE))

    def test_a_linked_worktree_shares_the_project_common_dir_302(self):
        worktree = self.worktree()
        for project_dir in (self.project, worktree):
            with self.subTest(project_dir=project_dir):
                self.assert_non_prod(MERGE, cwd=worktree, env={"CLAUDE_PROJECT_DIR": str(project_dir)})

    def test_remote_and_config_rewrites_ask_302(self):
        self.assert_gate_asks(["git remote add up x", "git remote set-url origin x", "git remote rename origin o2",
                               "git remote remove origin", "git remote set-head origin main",
                               "git -C sub/x remote add origin x", "git config remote.origin.url x",
                               "git config --global url.a.insteadOf b", "git config --add include.path x",
                               "git config set remote.origin.url x", "git config --unset remote.origin.url"],
                              gate.REMOTE_CONFIG)
        self.assert_gate_asks(["gh repo set-default o/x"], gate.EXTERNAL)
        self.assert_gate_silent(self.CONFIG_READS)

    CONFIG_READS = ["git remote -v", "git remote get-url origin", "git config --get remote.origin.url",
                    "git config user.name", "git config --list --show-origin", "git config get user.email"]

    def test_an_unknown_git_config_option_is_a_write_302(self):
        self.assert_gate_asks(["git config --comment --get remote.origin.url https://github.com/o/x",
                               "git config --comment=x --get remote.origin.url u",
                               "git config --bogus remote.origin.url",
                               "git config -lz", "git config --value=x remote.origin.url u",
                               "git config --url=https://github.com remote.origin.url u",
                               "git config --fixed-value remote.origin.url u x"], gate.REMOTE_CONFIG)

    def test_git_config_reads_with_known_options_stay_silent_302(self):
        self.assert_gate_silent([*self.CONFIG_READS, "git config --get --type=bool core.bare",
                                 "git config --type bool --get core.bare",
                                 "git config get --all --show-names remote.origin.url",
                                 "git config --file .gitmodules --get-regexp path"])

    def test_a_project_folder_that_is_not_a_repo_names_the_fix_309(self):
        env = {"CLAUDE_PROJECT_DIR": str(self.base), "GIT_CEILING_DIRECTORIES": str(self.base.parent)}
        reason = self.assert_prod(MERGE, env=env)
        self.assertIn("the session's project folder is not a git repo; start Claude Code in the repo", reason)
        self.assertIsNone(self.approvals_says(MERGE, env=env))
        self.assertEqual(self.gate_says(MERGE, env=env), "ask")


class GhTransportTests(GateAsksFixture):
    """Item 32 [304]: gh must talk to GitHub itself, not through a socket or a config the session can write."""

    def test_a_gh_unix_socket_is_prod_304(self):
        for setting in ("FAKE_GH_SOCKET", "FAKE_GH_SOCKET_FAIL"):
            for call in ("config get http_unix_socket", "config get -h github.com http_unix_socket"):
                gh_env, gh_calls = self.logged("gh")
                with self.subTest(setting=setting, call=call):
                    self.assertIn("local socket", self.assert_prod(MERGE, env={setting: call, **gh_env}))
                    self.assertFalse([line for line in gh_calls() if line.startswith("api ")])

    def test_a_gh_config_dir_inside_the_project_is_prod_304(self):
        for name in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME"):
            with self.subTest(name=name):
                self.assertIn(f"`{name}` points inside", self.assert_prod(MERGE, env={name: str(self.project / ".gh")}))
        self.temp_roots.return_value = [str(self.base / "scratch")]
        self.assertIn("points inside", self.assert_prod(MERGE, env={"GH_CONFIG_DIR": str(self.base / "scratch/gh")}))
        self.assert_non_prod(MERGE, env={"GH_CONFIG_DIR": str(self.base / "gh-config")})

    def test_gh_config_set_asks_and_reads_stay_silent_304(self):
        self.assert_gate_asks(["gh config set http_unix_socket /x", "gh config set -h github.com git_protocol ssh"],
                              gate.EXTERNAL)
        self.assert_gate_silent(["gh config get editor", "gh config list"])


class CmdShellUnwrapTests(ProjectFixture):
    """Item 33 [300]: shell options that take a value, and a bare entry given by its path."""

    def test_shell_options_with_values_still_match_300(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        for command in ("bash -o pipefail scripts/promote prod", "bash -O extglob scripts/promote prod",
                        "bash --rcfile x scripts/promote prod", "bash +x scripts/promote prod",
                        "zsh -eo pipefail ./scripts/promote prod", "bash -- scripts/promote prod"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")
        self.assertIsNone(self.gate_says("bash -o pipefail scripts/promote dev"))

    def test_a_path_qualified_bare_entry_matches_300(self):
        tool = self.bin / "deploytool"  # on PATH, outside the project
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        self.addCleanup(tool.unlink)
        other = self.project / "other" / "deploytool"
        other.parent.mkdir(exist_ok=True)
        other.write_text("#!/bin/sh\nexit 0\n")
        self.addCleanup(shutil.rmtree, other.parent)
        self.write_facts(self.facts_text("cmd:`deploytool prod`", "branch:main"))
        self.assertEqual(self.gate_says(f"{os.path.realpath(tool)} prod"), "ask")
        self.assertIsNone(self.gate_says("./other/deploytool prod"))


if __name__ == "__main__":
    unittest.main()
