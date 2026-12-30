"""Tests for scripts/retro-scan on fixture transcripts."""

import ast
import contextlib
import datetime
import errno
import functools
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

DAY = 86400
ROOT = Path(__file__).resolve().parents[1] / "plugin"
SCRIPT = ROOT / "scripts" / "retro-scan"
NOW = time.time()
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main"]


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


def user(text, t, cwd, branch="main"):
    return {"type": "user", "timestamp": iso(t), "cwd": cwd, "gitBranch": branch,
            "message": {"role": "user", "content": text}}


def bash(call_id, cmd, t, cwd, off=False, branch="main"):
    tool_input = {"command": cmd}
    if off:
        tool_input["dangerouslyDisableSandbox"] = True
    return {"type": "assistant", "timestamp": iso(t), "cwd": cwd, "gitBranch": branch,
            "message": {"content": [{"type": "tool_use", "id": call_id, "name": "Bash", "input": tool_input}]}}


def result(call_id, text, t, cwd, error=True, branch="main"):
    return {"type": "user", "timestamp": iso(t), "cwd": cwd, "gitBranch": branch,
            "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "content": text, "is_error": error}]}}


def fake_ssh(base, body):
    """PATH with a folder holding an `ssh` script of this body first, so no test reaches a network."""
    folder = base / "bin"
    folder.mkdir(exist_ok=True)
    script = folder / "ssh"
    script.write_text("#!/bin/sh\n" + body)
    script.chmod(0o755)
    return f"{folder}:{os.environ['PATH']}"


RELAY_SSH = 'for last; do :; done\nexec sh -c "git ${last#git-}"\n'  # runs the remote command on a local folder


class Fixture:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="retro-scan-")
        self.base = Path(os.path.realpath(self.tmp.name))
        self.projects = self.base / "projects"
        self.state = self.base / "state"
        self.repo = self.base / "work" / "app"
        (self.repo / "docs" / "factory").mkdir(parents=True)
        (self.repo / "docs" / "factory" / "status.md").write_text("# Status\n")
        (self.repo / ".git").mkdir()
        (self.repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (self.base / "work" / "notes").mkdir(parents=True)
        self.count = 0
        self.extra_env = {}

    def register_worktree(self, folder, name):
        """The entry git keeps in the main checkout for a linked worktree, pointing back at it."""
        entry = self.repo / ".git" / "worktrees" / name
        entry.mkdir(parents=True)
        (entry / "gitdir").write_text(f"{folder}/.git\n")

    def session(self, cwd, rows, subagents=()):
        self.count += 1
        folder = self.projects / ("-" + str(cwd).strip("/").replace("/", "-"))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"s{self.count}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        for k, (meta, sub_rows) in enumerate(subagents):
            sub = folder / f"s{self.count}" / "subagents"
            sub.mkdir(parents=True, exist_ok=True)
            (sub / f"agent-{k}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in sub_rows))
            (sub / f"agent-{k}.meta.json").write_text(json.dumps(meta))
        return path

    def env(self, **extra):
        env = dict(os.environ, CLAUDE_PROJECTS_DIR=str(self.projects), SOFTWARE_FACTORY_HOME=str(self.state),
                   CLAUDE_USER_SETTINGS=str(self.state / "settings.json"), HOME=str(self.base))  # projects sit inside home
        env.update(self.extra_env)
        env.update(extra)
        return env

    def run(self, *args, **extra):
        r = subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=self.env(**extra))
        assert r.returncode == 0, r.stderr
        self.stderr = r.stderr
        return json.loads(r.stdout)


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()

    def tearDown(self):
        self.f.tmp.cleanup()

    def test_groups_worktrees_under_the_parent_and_skips_non_factory_folders(self):
        repo = str(self.f.repo)
        worktree = repo + "/.claude/worktrees/fix-login"
        self.f.session(repo, [user("start", NOW - 60, repo)])
        self.f.session(worktree, [user("go", NOW - 30, worktree)])
        self.f.session(str(self.f.base / "work" / "notes"), [user("hi", NOW - 30, str(self.f.base / "work" / "notes"))])
        found = self.f.run("--discover")
        self.assertEqual([p["project"] for p in found], [repo])
        self.assertEqual(found[0]["sessions"], 2)
        self.assertEqual(found[0]["worktrees"], [worktree])

    def factory(self, *parts):
        folder = self.f.base.joinpath(*parts)
        (folder / "docs" / "factory").mkdir(parents=True)
        (folder / "docs" / "factory" / "status.md").write_text("# Status\n")
        return str(folder)

    def git_folder(self, folder):
        (Path(folder) / ".git").mkdir()
        (Path(folder) / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        return folder

    def edit(self, call_id, file_path, t, cwd):
        return {"type": "assistant", "timestamp": iso(t), "cwd": cwd, "message": {"content": [
            {"type": "tool_use", "id": call_id, "name": "Edit", "input": {"file_path": file_path}}]}}

    def test_a_parent_folder_session_counts_for_the_project_it_worked_in_most(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        other = self.git_folder(self.factory("work", "group", "other"))
        rows = [user("start", NOW - 90, work), self.edit("e1", repo + "/README.md", NOW - 80, work),
                self.edit("e2", other + "/a.py", NOW - 70, work), self.edit("e3", other + "/b.py", NOW - 60, work),
                bash("b1", f'git -C "{other}" status', NOW - 50, work),
                user("next", NOW - 40, other + "/.claude/worktrees/x")]
        self.f.session(work, rows)
        self.f.session(work, [user("hi", NOW - 30, work)] + [self.edit(f"e{k}", f"{repo}/f{k}.py", NOW - 20 + k, work)
                                                             for k in range(3)])
        self.f.session(work, [user("only talk", NOW - 30, work)])
        found = {p["project"]: p for p in self.f.run("--discover")}
        self.assertEqual(sorted(found), sorted([other, repo]))
        self.assertEqual((found[other]["sessions"], found[repo]["sessions"]), (1, 1))
        self.assertEqual(found[other]["worktrees"], [])
        measured = self.f.run("--project", other, "--since", iso(NOW - 3600), "--no-github")
        self.assertEqual(measured["sessions"], 1)

    def test_a_longer_folder_name_or_a_deep_or_hidden_project_is_not_matched(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        self.factory("work", "a", "b", "c", "deep")
        self.factory("work", ".hidden", "proj")
        self.f.session(work, [user("go", NOW - 60, work), self.edit("e1", repo + "-old/x.py", NOW - 50, work),
                              self.edit("e2", work + "/a/b/c/deep/x.py", NOW - 40, work),
                              self.edit("e3", work + "/.hidden/proj/x.py", NOW - 30, work)])
        self.assertEqual(self.f.run("--discover"), [])

    def test_a_session_in_the_home_folder_is_never_mapped_to_a_project_below_it(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        self.f.session(work, [user("go", NOW - 60, work), self.edit("e1", repo + "/x.py", NOW - 50, work)])
        self.assertEqual(self.f.run("--discover", HOME=work), [])

    def test_a_live_sibling_worktree_with_its_own_status_file_counts_for_its_main_checkout(self):
        repo = str(self.f.repo)
        sibling = self.factory("work", "worktrees", "fix-1")
        relative = self.factory("work", "worktrees", "fix-2")
        Path(sibling, ".git").write_text(f"gitdir: {repo}/.git/worktrees/fix-1\n")
        Path(relative, ".git").write_text("gitdir: ../../app/.git/worktrees/fix-2\n")  # git 2.48 relative paths
        self.f.register_worktree(sibling, "fix-1")
        self.f.register_worktree(relative, "fix-2")
        for cwd in (sibling + "/src", sibling + "/docs", relative):
            self.f.session(cwd, [user("go", NOW - 60, cwd)])
        found = self.f.run("--discover")
        self.assertEqual([(p["project"], p["sessions"], p["worktrees"]) for p in found],
                         [(repo, 3, [sibling, relative])])

    def test_a_stray_mention_or_tool_output_does_not_pull_a_session_into_a_project(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        notes = work + "/notes"
        (self.f.base / "work" / "notes" / ".git").mkdir()  # a real repo, so work there votes elsewhere
        self.f.session(work, [user("go", NOW - 90, work), self.edit("e1", notes + "/a.md", NOW - 80, work),
                              self.edit("e2", notes + "/b.md", NOW - 70, work), bash("b1", f"ls {repo}", NOW - 60, work),
                              bash("b2", "ls", NOW - 50, notes), result("b2", f"see {repo}/x {repo}/y", NOW - 49, notes)])
        self.f.session(work, [user(f"look at {repo}/README.md", NOW - 40, work), bash("b3", "ls", NOW - 30, work),
                              result("b3", f"{repo}/README.md", NOW - 29, work, error=False)])
        self.assertEqual(self.f.run("--discover"), [])

    def test_an_even_split_between_two_projects_counts_for_neither(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        other = self.git_folder(self.factory("work", "other"))
        rows = [user("go", NOW - 60, work)]
        rows += [self.edit(f"e{k}", f"{(repo, other)[k % 2]}/f{k}", NOW - 50 + k, work) for k in range(6)]
        self.f.session(work, rows)
        self.assertEqual(self.f.run("--discover"), [])

    def test_work_in_a_deleted_folder_votes_for_no_one_and_one_or_two_calls_are_not_enough(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        gone = work + "/worktrees/removed-fix"  # a sibling worktree deleted since; its repo cannot be told
        left = self.f.base / "work" / "worktrees" / "left-behind" / "node_modules"  # removed worktree, no .git left
        left.mkdir(parents=True)
        rows = [user("go", NOW - 90, work)] + [bash(f"g{k}", "npm test", NOW - 80 + k, gone) for k in range(10)]
        rows += [bash(f"l{k}", f"ls {left}", NOW - 70 + k, str(left.parent)) for k in range(10)]
        self.f.session(work, rows + [self.edit(f"e{k}", f"{repo}/f{k}", NOW - 50 + k, work) for k in range(3)])
        self.f.session(work, rows + [self.edit(f"e{k}", f"{repo}/f{k}", NOW - 50 + k, work) for k in range(2)])
        self.assertEqual([(p["project"], p["sessions"]) for p in self.f.run("--discover")], [(repo, 1)])

    def test_a_path_ended_by_shell_punctuation_still_counts(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        self.f.session(work, [user("go", NOW - 60, work), bash("b1", f"cd {repo}; npm test", NOW - 50, work),
                              bash("b2", f"(cd {repo}) && ls", NOW - 40, work),
                              bash("b3", f"echo {repo}:{repo},", NOW - 30, work)])
        self.assertEqual([p["project"] for p in self.f.run("--discover")], [repo])

    def test_work_in_another_repo_with_a_space_in_its_name_counts_against_the_project(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        other = self.f.base / "work" / "my repo"
        (other / ".git").mkdir(parents=True)
        (other / "src").mkdir()
        rows = [user("go", NOW - 90, work)] + [self.edit(f"e{k}", f"{repo}/f{k}", NOW - 80 + k, work) for k in range(3)]
        rows += [self.edit(f"o{k}", f"{other}/src/x{k}.py", NOW - 60 + k, work) for k in range(5)]
        rows += [bash("b1", f"ls {other}/src && ls -la", NOW - 40, work)]
        self.f.session(work, rows)
        self.assertEqual(self.f.run("--discover"), [])

    def test_a_linked_worktree_beside_its_project_counts_for_that_project(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        beside = self.f.base / "work" / "app-feature"
        beside.mkdir()
        (beside / ".git").write_text(f"gitdir: {repo}/.git/worktrees/app-feature\n")
        self.f.register_worktree(beside, "app-feature")
        self.f.session(work, [user("go", NOW - 60, work)] + [
            self.edit(f"e{k}", f"{beside}/f{k}.py", NOW - 50 + k, str(beside)) for k in range(3)])
        self.assertEqual([(p["project"], p["sessions"]) for p in self.f.run("--discover")], [(repo, 1)])

    def test_a_folder_macos_privacy_hides_is_reported_with_the_eperm_text(self):
        loader = importlib.machinery.SourceFileLoader("retro_scan_eperm", str(SCRIPT))
        rs = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(rs)
        hidden = str(self.f.base / "work")
        with mock.patch.object(rs.os, "scandir", side_effect=PermissionError(errno.EPERM, os.strerror(errno.EPERM))):
            self.assertEqual(rs.factory_below(hidden), ())
        self.assertEqual(rs.BLOCKED, {hidden})

    def test_a_scoped_due_run_reports_only_blocked_folders_in_its_scope(self):
        loader = importlib.machinery.SourceFileLoader("retro_scan_scope", str(SCRIPT))
        rs = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(rs)
        mine, other = str(self.f.base / "work"), str(self.f.base / "elsewhere")
        for under, expected in ((mine, False), (other, True)):
            rs.BLOCKED.clear()
            rs.BLOCKED.add(other)
            err = io.StringIO()
            with mock.patch.object(rs, "due", return_value=([], [])), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(err):
                rs.main(["--due", "--under", under])
            self.assertEqual("cannot read 1 folder(s)" in err.getvalue(), expected, under)

    def test_an_unreadable_folder_below_the_session_folder_does_not_stop_the_scan(self):
        work, repo = str(self.f.base / "work"), str(self.f.repo)
        locked = self.f.base / "work" / "locked" / "inner"
        locked.mkdir(parents=True)
        self.f.session(work, [user("go", NOW - 60, work)] + [self.edit(f"e{k}", f"{repo}/f{k}", NOW - 50 + k, work)
                                                             for k in range(3)])
        locked.parent.chmod(0)
        try:
            found = self.f.run("--discover")
        finally:
            locked.parent.chmod(0o755)
        self.assertEqual([p["project"] for p in found], [repo])

    def test_only_sessions_from_the_last_30_days_count_and_last_active_is_the_newest(self):
        repo, newest = str(self.f.repo), int(NOW) - 1000
        for age in (newest, NOW - 20 * DAY, NOW - 40 * DAY):
            path = self.f.session(repo, [user("go", NOW - 100, repo)])
            os.utime(path, (age, age))
        found = self.f.run("--discover")
        self.assertEqual(found[0]["sessions"], 2)
        self.assertEqual(found[0]["last_active"], datetime.datetime.fromtimestamp(
            newest, datetime.timezone.utc).isoformat(timespec="seconds"))


class MeasureTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.repo = str(self.f.repo)

    def tearDown(self):
        self.f.tmp.cleanup()

    def measure(self, *extra):
        return self.f.run("--project", self.repo, "--since", iso(NOW - 3600), "--no-github", *extra)

    def test_surfaces_the_known_root_causes(self):
        r, t = self.repo, NOW - 1800
        rows = [
            user("no, don't debug flaky tests again, quarantine them", t, r),
            bash("a", "rtk gh pr create --title x", t + 1, r),
            result("a", "x509: certificate signed by unknown authority", t + 2, r),
            bash("b", "rtk gh pr create --title x", t + 3, r, off=True),
            result("b", "https://github.com/o/r/pull/1", t + 4, r, error=False),
            bash("c", "cd web && npm test", t + 5, r),
            result("c", "PreToolUse:Bash hook error: Blocked: no `cd X && cmd` chains (they run outside the sandbox)", t + 6, r),
            bash("d", "python3 /private/tmp/claude-501/x/scratchpad/run_tests.py", t + 7, r, off=True),
            result("d", "ok", t + 8, r, error=False),
            user("perfect, thanks", t + 9, r),
        ]
        dev = {"agentType": "software-factory:software-developer", "model": "sonnet"}
        sub_rows = [bash("s1", "npm test", t + 10, r), result("s1", "FAIL src/a.test.ts", t + 11, r),
                    bash("s2", "npm test", t + 300, r), bash("s3", "git status", t + 610, r)]
        self.f.session(r, rows, subagents=[(dev, sub_rows)])
        m = self.measure()
        self.assertEqual(m["sessions"], 1)
        self.assertEqual(m["sandbox_off"].get("rtk gh"), 1)
        self.assertEqual(m["sandbox_off"].get("python3 <script>"), 1)
        self.assertEqual(m["errors_by_class"].get("sandbox"), 1)
        self.assertEqual(m["errors_by_class"].get("hook-block"), 1)
        self.assertEqual(m["hook_blocks"], {"user-hook-cd-chain": 1})
        self.assertEqual(m["gh_writes"], {"sandboxed": 1, "sandbox-off": 1})
        self.assertEqual(m["user_message_counts"], {"correction": 1, "praise": 1})
        self.assertEqual(len(m["user_messages"]["correction"]), 1)
        dev_row = m["dispatches"]["software-factory:software-developer"]
        self.assertEqual((dev_row["n"], dev_row["calls_per"], dev_row["errors_per"]), (1, 3.0, 1.0))
        self.assertEqual(dev_row["median_min"], 10.0)
        self.assertEqual(m["headline"]["corrections"], 1)
        self.assertEqual(m["github"], {"error": "skipped"})

    def test_window_and_branch_filters(self):
        r = self.repo
        self.f.session(r, [user("no, wrong file", NOW - 7200, r),           # before the window
                           user("no, wrong branch", NOW - 600, r, branch="dev"),
                           user("no, stop", NOW - 300, r)])
        self.assertEqual(self.measure()["user_message_counts"], {"correction": 2})
        self.assertEqual(self.measure("--branch", "dev")["user_message_counts"], {"correction": 1})

    def test_counts_ask_rule_hits(self):
        self.f.state.mkdir(parents=True)
        (self.f.state / "settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash(git push:*)"]}}))
        r = self.repo
        self.f.session(r, [bash("a", "git push origin feature/x", NOW - 100, r)])
        self.assertEqual(self.measure()["ask_hits"], {"git push*": 1})

    def prompts(self, *rows, raw=()):
        (self.f.state / "attention").mkdir(parents=True, exist_ok=True)
        lines = [json.dumps(r) for r in rows] + list(raw)
        (self.f.state / "attention" / "prompts.jsonl").write_text("\n".join(lines) + "\n")

    def prompt(self, decision, shape="git commit", age=100, cwd=None):
        return {"ts": iso(NOW - age), "cwd": cwd or self.repo, "decision": decision, "shape": shape}

    def test_prompts_log_sets_headline_and_cos_approved(self):
        self.prompts(self.prompt("owner"), self.prompt("owner", "gh api POST"), self.prompt("owner"),
                     self.prompt("cos-allow"), raw=["not json", "[1]", '{"ts": "x"}'])
        m = self.measure()
        h = m["headline"]
        self.assertEqual((h["approval_prompts"], h["cos_approved"], h["approval_source"]), (3, 1, "prompts-log"))
        self.assertEqual(h["owner_shapes"], {"git commit": 2, "gh api POST": 1})
        self.assertEqual(m["scorecard"]["approval_prompts"], {"value": 3})

    def test_prompts_log_ignores_other_window_and_other_project(self):
        other = str(self.f.base / "work" / "notes")
        self.prompts(self.prompt("owner", age=7200), self.prompt("owner", cwd=other),
                     self.prompt("owner", cwd=str(self.f.repo / "sub" / "dir")))
        h = self.measure()["headline"]
        self.assertEqual((h["approval_prompts"], h["approval_source"]), (1, "prompts-log"))

    def test_prompts_log_ignores_rows_newer_than_until(self):
        # retro-scan's window ends at the time it runs; these two rows are dated after it
        self.prompts(self.prompt("owner", age=2000), self.prompt("owner", age=-3600),
                     self.prompt("cos-allow", age=-3600))
        h = self.measure()["headline"]
        self.assertEqual((h["approval_prompts"], h["cos_approved"]), (1, 0))

    def test_without_prompt_rows_the_ask_rules_count(self):
        self.f.state.mkdir(parents=True)
        (self.f.state / "settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash(git push:*)"]}}))
        r = self.repo
        self.f.session(r, [bash("a", "git push origin x", NOW - 100, r)])
        for rows in ((), (self.prompt("owner", age=7200),)):
            self.prompts(*rows, raw=["bad"])
            h = self.measure()["headline"]
            self.assertEqual((h["approval_prompts"], h["cos_approved"], h["approval_source"]), (1, 0, "ask-rules"))
        (self.f.state / "attention" / "prompts.jsonl").unlink()
        self.assertEqual(self.measure()["headline"]["approval_source"], "ask-rules")

    def test_github_metrics_from_gh(self):
        bin_dir = self.f.base / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "gh"
        fake.write_text("#!/bin/sh\n"
                        "if [ \"$1\" = pr ]; then echo '[{\"number\":1,\"reviews\":[{\"body\":\"nit\"}],\"comments\":[{\"body\":\"why?\"}]}]'; "
                        f"else echo '[{{\"createdAt\":\"{iso(NOW - 900)}\",\"updatedAt\":\"{iso(NOW - 300)}\",\"conclusion\":\"failure\"}}]'; fi\n")
        fake.chmod(0o755)
        r = self.repo
        self.f.session(r, [user("go", NOW - 100, r)])
        m = self.f.run("--project", r, "--since", iso(NOW - 3600), PATH=f"{bin_dir}:{os.environ['PATH']}")
        self.assertEqual(m["github"]["merged_prs"], 1)
        self.assertEqual(m["github"]["review_comments"], 2)
        self.assertEqual((m["github"]["ci_runs"], m["github"]["ci_failed"], m["github"]["ci_median_min"]), (1, 1, 10.0))

    def test_approvals_ask_rule_writes_error_share_and_message_filters(self):
        self.f.state.mkdir(parents=True)
        (self.f.state / "settings.json").write_text(json.dumps({"permissions": {"ask": ["Bash(git push:*)"]}}))
        r, t = self.repo, NOW - 1800
        rows = [
            user("no, stop that", t, r),
            user("no " + "x" * 700, t + 1, r),
            user("<command-message>no, stop</command-message>", t + 2, r),
            bash("a", "git push origin feature/x", t + 3, r),
            result("a", "The user doesn't want to proceed with this tool use", t + 4, r),
            bash("b", "ls", t + 5, r),
            result("b", "Permission denied by auto mode classifier", t + 6, r),
        ]
        dev = {"agentType": "software-factory:software-developer", "model": "sonnet"}
        sub_rows = [user("no, stop it", t, r), bash("s", "npm test", t + 7, r), result("s", "FAIL a.test.ts", t + 8, r)]
        self.f.session(r, rows, subagents=[(dev, sub_rows)])
        m = self.measure()
        self.assertEqual(m["approvals"], {"user-rejected": 1, "classifier-denied": 1})
        self.assertEqual(m["gh_writes"], {"ask-rule": 1})
        self.assertEqual(m["subagent_error_share"], 0.33)
        self.assertEqual(m["user_message_counts"], {"correction": 1})

    def test_ci_runs_that_started_before_the_window_are_not_counted(self):
        bin_dir = self.f.base / "bin"
        bin_dir.mkdir()
        runs = [{"createdAt": iso(NOW - 7200), "updatedAt": iso(NOW - 7000), "conclusion": "failure"},
                {"createdAt": iso(NOW - 900), "updatedAt": iso(NOW - 300), "conclusion": "success"}]
        (bin_dir / "gh").write_text(f"#!/bin/sh\nif [ \"$1\" = pr ]; then echo '[]'; else echo '{json.dumps(runs)}'; fi\n")
        (bin_dir / "gh").chmod(0o755)
        self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        m = self.f.run("--project", self.repo, "--since", iso(NOW - 3600), PATH=f"{bin_dir}:{os.environ['PATH']}")
        self.assertEqual((m["github"]["ci_runs"], m["github"]["ci_failed"]), (1, 0))

    def test_an_invalid_since_is_a_usage_error(self):
        r = subprocess.run([sys.executable, str(SCRIPT), "--project", self.repo, "--since", "last week"],
                           capture_output=True, text=True, env=self.f.env())
        self.assertEqual(r.returncode, 2)
        self.assertIn("--since is not an ISO time: last week", r.stderr)

    def test_out_writes_the_json_to_the_file_and_prints_its_path(self):
        self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        out = self.f.state / "retros" / "2026-11-14" / "m.json"
        r = self.scan_to(out)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, str(out)))
        self.assertEqual(json.loads(out.read_text())["project"], self.repo)

    def scan_to(self, out):
        return subprocess.run([sys.executable, str(SCRIPT), "--project", self.repo, "--since", iso(NOW - 3600),
                               "--no-github", "--out", str(out)], capture_output=True, text=True, env=self.f.env())

    def test_due_out_writes_due_json_like_the_daily_launcher(self):
        self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        run_dir = self.f.state / "retros" / "2026-11-14"
        r = subprocess.run([sys.executable, str(SCRIPT), "--project", self.repo, "--since", iso(NOW - 3600),
                            "--no-github", "--out", str(run_dir / "m.json"), "--due-out", str(run_dir)],
                           capture_output=True, text=True, env=self.f.env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((run_dir / "due.json").read_text(), json.dumps([self.repo]) + "\n")

    def test_due_out_outside_the_retros_folder_is_refused(self):
        r = subprocess.run([sys.executable, str(SCRIPT), "--project", self.repo, "--no-github",
                            "--due-out", str(self.f.state / "overlay")], capture_output=True, text=True,
                           env=self.f.env())
        self.assertEqual(r.returncode, 2)
        self.assertFalse((self.f.state / "overlay" / "due.json").exists())

    def test_due_out_for_a_project_the_scan_did_not_discover_is_refused(self):  # #183
        other = self.f.base / "elsewhere"
        other.mkdir()
        run_dir = self.f.state / "retros" / "2026-11-14"
        r = subprocess.run([sys.executable, str(SCRIPT), "--project", str(other), "--no-github",
                            "--due-out", str(run_dir)], capture_output=True, text=True, env=self.f.env())
        self.assertEqual(r.returncode, 2)
        self.assertIn("discovers", r.stdout)
        self.assertFalse((run_dir / "due.json").exists())

    def test_out_outside_the_retros_folder_is_refused(self):
        self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        for out in (self.f.base / "m.json", self.f.state / "overlay" / "entries.jsonl",
                    self.f.state / "retros" / ".." / "m.json"):
            r = self.scan_to(out)
            self.assertEqual(r.returncode, 2, out)
            self.assertIn("error", json.loads(r.stdout))
            self.assertFalse(out.exists(), out)

    def test_out_through_a_symlink_is_refused(self):
        self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        retros = self.f.state / "retros"
        retros.mkdir(parents=True)
        victim = self.f.base / "victim.json"
        victim.write_text("keep")
        (retros / "link.json").symlink_to(victim)
        (retros / "dirlink").symlink_to(self.f.base)
        for out in (retros / "link.json", retros / "dirlink" / "m.json"):
            self.assertEqual(self.scan_to(out).returncode, 2, out)
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse((self.f.base / "m.json").exists())

    def test_github_failure_is_reported_not_fatal(self):
        bin_dir = self.f.base / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text("#!/bin/sh\necho 'not logged in' >&2\nexit 1\n")
        (bin_dir / "gh").chmod(0o755)
        r = self.repo
        self.f.session(r, [user("go", NOW - 100, r)])
        m = self.f.run("--project", r, "--since", iso(NOW - 3600), PATH=f"{bin_dir}:{os.environ['PATH']}")
        self.assertIn("not logged in", m["github"]["error"])

    def commit_history(self, *subjects):
        """Make self.repo a git repo whose origin/main holds one commit per subject."""
        repo = self.repo
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.test",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.test")
        for args in (["init", "-q", "-b", "main"],
                     *(["commit", "-q", "--allow-empty", "-m", s] for s in subjects),
                     ["update-ref", "refs/remotes/origin/main", "HEAD"],
                     ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"]):
            subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, env=env)

    def failing_gh_path(self):
        bin_dir = self.f.base / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text("#!/bin/sh\necho 'x509: certificate signed by unknown authority' >&2\nexit 1\n")
        (bin_dir / "gh").chmod(0o755)
        return f"{bin_dir}:{os.environ['PATH']}"

    def test_merged_prs_come_from_git_when_gh_fails_tls(self):
        self.commit_history("feat (#1)", "Merge pull request #2 from a/b", "fix (#3)", "chore: no pr number")
        r = self.repo
        self.f.session(r, [user("go", NOW - 100, r)])
        m = self.f.run("--project", r, "--since", iso(NOW - 3600), PATH=self.failing_gh_path())
        self.assertIn("certificate", m["github"]["error"])
        self.assertEqual((m["github"]["merged_prs"], m["github"]["merged_prs_source"]), (3, "git"))
        self.assertFalse(m["github"]["prs_truncated"])
        self.assertNotIn("github unavailable", json.dumps(m["scorecard"]["tokens_per_pr"]))

    def test_git_count_is_zero_without_pr_subjects(self):
        self.commit_history("feat: a", "fix: b")
        r = self.repo
        self.f.session(r, [user("go", NOW - 100, r)])
        m = self.f.run("--project", r, "--since", iso(NOW - 3600), PATH=self.failing_gh_path())
        self.assertEqual(m["github"]["merged_prs"], 0)
        self.assertIn("no merged PRs", json.dumps(m["scorecard"]["tokens_per_pr"]))

    def test_gh_count_stands_when_the_repo_has_no_origin_ref(self):
        r = self.repo
        scan = load_module()
        gh_result = {"merged_prs": 3, "prs_truncated": False}
        self.assertEqual(scan.with_git_count(gh_result, r, NOW - 3600, NOW), gh_result)

    def test_working_gh_count_wins_over_a_different_git_count(self):
        self.commit_history("feat (#1)", "fix (#2)")
        gh_result = {"merged_prs": 3, "prs_truncated": False}
        self.assertEqual(load_module().with_git_count(gh_result, self.repo, NOW - 3600, NOW + 3600), gh_result)

    def test_working_gh_count_stands_when_git_finds_zero(self):
        self.commit_history("feat: a", "fix: b")
        gh_result = {"merged_prs": 3, "prs_truncated": False}
        self.assertEqual(load_module().with_git_count(gh_result, self.repo, NOW - 3600, NOW + 3600), gh_result)

    def test_no_github_flag_skips_the_git_count(self):
        self.commit_history("feat (#1)", "fix (#2)")
        gh_result = {"error": "skipped"}
        self.assertEqual(load_module().with_git_count(gh_result, self.repo, NOW - 3600, NOW + 3600), gh_result)


def load_module():
    loader = importlib.machinery.SourceFileLoader("retro_scan_under_test", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class RobustnessTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.repo = str(self.f.repo)
        self.scan = load_module()
        patcher = mock.patch.dict(os.environ, self.f.env())
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self):
        self.f.tmp.cleanup()

    def measure(self):
        return self.f.run("--project", self.repo, "--since", iso(NOW - 3600), "--no-github")

    def test_script_parses_as_python_3_9(self):
        ast.parse(SCRIPT.read_text(), feature_version=(3, 9))

    def test_non_string_cwd_is_skipped_and_the_scan_goes_on(self):
        r = self.repo
        self.f.session(r, [{"type": "user", "timestamp": iso(NOW - 60), "cwd": 5}])
        self.f.session(r, [user("fine", NOW - 30, r)])
        found = self.f.run("--discover")
        self.assertEqual([p["sessions"] for p in found], [1])

    def test_unreadable_file_is_skipped_and_counted(self):
        r = self.repo
        self.f.session(r, [user("fine", NOW - 30, r)])
        locked = self.f.session(r, [user("locked", NOW - 20, r)])
        locked.chmod(0o000)
        try:
            self.assertEqual([p["sessions"] for p in self.f.run("--discover")], [1])
            self.assertIn("1 unreadable", self.f.stderr)
            self.assertEqual(self.scan.session_cwd(locked), None)
            self.assertEqual(self.scan.SKIPPED, {str(locked)})
        finally:
            locked.chmod(0o644)

    def test_file_removed_between_glob_and_stat_is_skipped(self):
        ghost = self.f.projects / "-gone" / "ghost.jsonl"
        with mock.patch.object(Path, "glob", return_value=[ghost]):
            self.assertEqual(list(self.scan.main_sessions(0)), [])

    def test_bad_json_line_and_truncated_last_line_are_ignored(self):
        r = self.repo
        path = self.f.session(r, [user("no, stop", NOW - 30, r)])
        path.write_text("not json\n" + path.read_text() + '{"type": "us')
        self.assertEqual(self.measure()["user_message_counts"], {"correction": 1})

    def test_odd_field_types_do_not_crash_the_scan(self):
        r, t = self.repo, NOW - 60
        odd = [
            {"type": "user", "timestamp": iso(t), "cwd": r, "message": "just a string"},
            {"type": "user", "timestamp": iso(t), "cwd": r, "message": {"content": [{"type": "text", "text": 7}]}},
            {"type": "assistant", "timestamp": iso(t), "cwd": r, "message": {"content": [
                {"type": "tool_use", "id": ["x"], "name": 5, "input": "oops"},
                {"type": "tool_use", "id": "b", "name": "Bash", "input": {"command": 42}},
                {"type": "tool_result", "tool_use_id": ["x"], "content": None, "is_error": True}]}},
            {"type": "user", "timestamp": 12345, "cwd": r},
        ]
        self.f.session(r, odd)
        m = self.measure()
        self.assertEqual((m["sessions"], m["tool_calls"], m["errors_by_class"]), (1, 2, {"other": 1}))

    def test_git_push_text_inside_a_commit_message_is_not_a_write(self):
        r = self.repo
        self.f.session(r, [bash("a", 'git commit -m "docs: say when to git push"', NOW - 50, r),
                           bash("b", "git push origin feature/x", NOW - 40, r)])
        self.assertEqual(self.measure()["gh_writes"], {"sandboxed": 1})

    def test_subagent_log_older_than_the_window_is_not_parsed(self):
        r, t = self.repo, NOW - 600
        meta = {"agentType": "software-factory:software-developer", "model": "sonnet"}
        path = self.f.session(r, [user("go", t, r)], subagents=[(meta, [bash("s", "ls", t, r), bash("s2", "ls", t + 60, r)])])
        old = NOW - 10 * DAY
        for sub in (path.parent / path.stem / "subagents").glob("agent-0.jsonl"):
            os.utime(sub, (old, old))
        self.assertEqual(self.measure()["dispatches"], {})

    def test_rows_after_the_until_bound_are_left_out(self):
        r = self.repo
        self.f.session(r, [user("no, stop", NOW - 100, r), user("no, wrong", NOW - 10, r)])
        m = self.scan.measure(r, NOW - 3600, until=NOW - 50, with_github=False)
        self.assertEqual(m["user_message_counts"], {"correction": 1})

    def test_messages_of_subagent_logs_are_not_collected(self):
        path = self.f.session(self.repo, [user("no, stop", NOW - 100, self.repo)])
        self.assertEqual(self.scan.scan_file(path, 0, NOW + 1, sub=True)["messages"], [])
        self.assertEqual(self.scan.scan_file(path, 0, NOW + 1)["messages"], ["no, stop"])

    def test_p90_picks_the_value_at_ninety_percent_and_clamps_to_the_last(self):
        self.assertEqual((self.scan.p90(list(range(1, 11))), self.scan.p90([5])), (10, 5))
        runs = [{"model": "m", "minutes": n, "calls": 1, "errors": 0, "effort": "default", "tokens": 0}
                for n in range(1, 11)]
        self.assertEqual(self.scan.dispatch_table({"a": runs})["a"]["p90_min"], 10.0)

    def test_due_scans_transcripts_once_for_all_projects(self):
        other = self.f.base / "work" / "other"
        (other / "docs" / "factory").mkdir(parents=True)
        (other / "docs" / "factory" / "status.md").write_text("# Status\n")
        (other / ".git").mkdir()
        (other / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        for repo in (self.repo, str(other)):
            self.f.session(repo, [user("a", NOW - 100, repo)])
            self.f.session(repo, [user("b", NOW - 50, repo)])
        with mock.patch.object(self.scan, "remote_main", return_value=("abc", None)), \
                mock.patch.object(self.scan, "session_cwd", wraps=self.scan.session_cwd) as reads:
            due, skipped = self.scan.due()
        self.assertEqual((len(due), skipped, reads.call_count), (2, [], 4))

    def test_due_under_a_folder_checks_only_the_projects_it_covers(self):
        work = self.f.base / "work"
        other = work / "other"
        (other / "docs" / "factory").mkdir(parents=True)
        (other / "docs" / "factory" / "status.md").write_text("# Status\n")
        (other / ".git").mkdir()
        (other / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        for repo in (self.repo, str(other)):
            self.f.session(repo, [user("a", NOW - 100, repo)])
            self.f.session(repo, [user("b", NOW - 50, repo)])
        asked = []
        with mock.patch.object(self.scan, "remote_main", side_effect=lambda p: asked.append(p) or ("abc", None)):
            inside = self.scan.due(self.repo + "/.claude/worktrees/fix")[0]
            beside = self.scan.due(str(work))[0]
            self.scan.factory_below.cache_clear()
            with mock.patch.object(self.scan.Path, "home", return_value=work):
                home = self.scan.due(str(work))[0]
        self.assertEqual([d["project"] for d in inside], [self.repo])
        self.assertEqual(sorted(d["project"] for d in beside), sorted([self.repo, str(other)]))
        self.assertEqual(home, [])  # a session in the home folder starts no retro
        self.assertEqual(asked.count(str(other)), 1)  # git ran only where the folder covers the project

    def test_due_reports_a_project_whose_remote_cannot_be_read(self):
        r = self.repo
        self.f.session(r, [user("a", NOW - 100, r)])
        self.f.session(r, [user("b", NOW - 50, r)])
        self.assertEqual(self.f.run("--due"), [])
        self.assertIn(f"skipped {Path(r).name}: remote-error", self.f.stderr)
        self.assertNotIn(r, self.f.stderr)

    def test_github_says_when_the_list_limit_truncates(self):
        bin_dir = self.f.base / "bin"
        bin_dir.mkdir()
        (bin_dir / "prs.json").write_text(json.dumps([{"number": n, "reviews": [], "comments": []} for n in range(50)]))
        (bin_dir / "gh").write_text(f"#!/bin/sh\nif [ \"$1\" = pr ]; then cat {bin_dir}/prs.json; else echo '[]'; fi\n")
        (bin_dir / "gh").chmod(0o755)
        self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        m = self.f.run("--project", self.repo, "--since", iso(NOW - 3600), PATH=f"{bin_dir}:{os.environ['PATH']}")
        self.assertEqual((m["github"]["prs_truncated"], m["github"]["ci_runs_truncated"]), (True, False))


HOOK_MESSAGES = {  # one real message form per row of HOOK_SLUGS, made-up names
    "approvals-not-approved": "PreToolUse:Bash hook error: Software Factory approvals: not yet approved by the owner. "
                              "Return Status: blocked to the Team Lead with Needs: run `terraform apply`.",
    "approvals-ask": "PreToolUse:Bash hook error: Software Factory approvals: software-developer asks for Bash: "
                     "npm publish. Reply yes to approve.",
    "approvals": "PreToolUse:Bash hook error: Software Factory approvals: the ledger is unreadable.",
    "reply-check": "Stop hook error: Software Factory reply check:\n- Status line missing.\nFix your reply.",
    "ask-no-owner-tag": "PreToolUse:AskUserQuestion hook error: Blocked: the question 'Pick a db' has a recommended "
                        "option and no owner tag.",
    "prior-answer": "PreToolUse:AskUserQuestion hook error: Blocked: a record may already answer this question: "
                    "docs/factory/decisions.md:4: \"use postgres\".",
    "pr-not-green": "PreToolUse:AskUserQuestion hook error: PR #12 has 1 checks not green (lint). "
                    "Fix or quarantine the failing part, wait for green, then ask.",
    "question-no-owner-tag": "Stop hook error: Blocked: your last message ends with a question that has no owner tag. "
                             "Otherwise decide it yourself.",
    "no-wait": "PreToolUse:Bash hook error: Software Factory: this command blocks your turn (sleep 90). "
               "Do not wait in the foreground.",
    "gate-gh-only": "PreToolUse:Bash hook error: Software Factory gate: this agent may run only `gh` from the shell.",
    "gate-file-write": "PreToolUse:Bash hook error: Software Factory gate: `cat >` writes a file from the shell. "
                       "Use the Edit or Write tool.",
    "gate-no-wait": "PreToolUse:Bash hook error: Software Factory gate (Approvals: no-wait) [save] `git clean -f`: it "
                    "deletes files git does not have.",
    "question-no-wait": "PreToolUse:AskUserQuestion hook error: Blocked: this project runs with `Approvals: no-wait`, so "
                        "nobody answers questions.",
    "gate": "PreToolUse:Bash hook error: Software Factory gate: `git push` is external. Approve only if asked.",
    "gmail-send-only": "PreToolUse:mcp hook error: Software Factory: only send_message may run during the digest send.",
    "gmail-guard-failed": "PreToolUse:mcp hook error: Software Factory: the digest send guard failed.",
    "project-bounds": "PreToolUse:Write hook error: Software Factory: `/work/other/a.txt` is outside the project "
                      "folder /work/acme-notes.",
    "project-bounds-load": "hook error: Software Factory: project bounds hook cannot load overlay.py (boom).",
    "retro-approve": "PreToolUse:Bash hook error: Software Factory: retro-check approve, drop, retire change the overlay.",
    "shell-form": "PreToolUse:Bash hook error: Software Factory: shell form (contract 9.15). Run instead: git status",
    "laptop-guard": "PreToolUse:Skill hook error: Blocked: factory work runs on the factory host. This computer is a client.",
    "model-fable": "PreToolUse:Agent hook error: Blocked: acme-planner on `fable`. Fable is used only when asked.",
    "model-haiku-lookup": "PreToolUse:Agent hook error: Blocked: Explore is a read-only lookup and runs on `haiku`.",
    "model-effort": "PreToolUse:Agent hook error: Blocked: software-developer on effort `low`. Code work never runs low.",
    "model-missing": "PreToolUse:Agent hook error: Blocked: dispatch of software-developer has no explicit `model`.",
    "user-hook-cd-chain": "PreToolUse:Bash hook error: Blocked: no `cd X && cmd` chains (they run outside the sandbox "
                          "and prompt). Use absolute paths.",
    "user-hook-sleep": "PreToolUse:Bash hook error: Blocked: no `sleep N; cmd` polling. Use Monitor with an until-loop.",
    "user-hook-variable-path": "PreToolUse:Bash hook error: Blocked: a shell variable used as the path of `git -C` "
                               "cannot be matched by a rule.",
    "user-hook-loop": "PreToolUse:Bash hook error: Blocked: a `for` loop around git, terraform, gcloud or gh "
                      "cannot be matched by a rule and prompts.",
    "classifier-no-verdict": "PreToolUse hook: the auto mode classifier returned no verdict for this command.",
    "hook-denied": "PreToolUse:mcp hook error: Software Factory: one mail per run.",
}


CATCH_ALL_OK = ("Software Factory: x.",)  # whole-text wrapper around a reason that has its own literal and row


def deny_literals():
    """Every string literal in plugin/hooks that opens like a deny message; an f-string placeholder becomes `x`."""
    opening = re.compile(r"(?:Blocked: |Software Factory(?! overlay)[a-z ]*: )")  # the overlay text is context, not a deny
    found = []
    for hook in sorted((ROOT / "hooks").glob("*.py")):
        nodes = list(ast.walk(ast.parse(hook.read_text())))
        parts = set()  # pieces of a bigger string expression: only the whole is a message
        for n in nodes:
            parts.update(id(c) for c in string_pieces(n))
        for node in nodes:
            if id(node) in parts or not (is_str(node) or string_pieces(node)):
                continue
            text = flatten(node)
            if opening.match(text):
                found.append((hook.name, text))
    return found


def is_str(node):
    return isinstance(node, ast.Constant) and isinstance(node.value, str)


def string_pieces(node):
    """The parts of an f-string, a `a + b` sum or a `"".join([...])` call; else nothing."""
    if isinstance(node, ast.JoinedStr):
        return node.values
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [node.left, node.right]
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join"
            and is_str(node.func.value) and len(node.args) == 1 and isinstance(node.args[0], (ast.List, ast.Tuple))):
        return node.args[0].elts
    return []


def flatten(node):
    # shortcut: str.format, % formatting and joins over names stay unread (a name becomes `x`), widen when a hook uses them
    if is_str(node):
        return node.value
    pieces = string_pieces(node)
    if not pieces:
        return "x"
    separator = node.func.value.value if isinstance(node, ast.Call) else ""
    return separator.join(flatten(p) for p in pieces)


class HookSlugTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.scan = load_module()
        self.repo = str(self.f.repo)

    def tearDown(self):
        self.f.tmp.cleanup()

    def hook_blocks_for(self, message):
        t = NOW - 600
        rows = [bash("a", "echo hi", t, self.repo), result("a", message, t + 1, self.repo)]
        path = self.f.session(self.repo, rows)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            found = self.scan.scan_file(path, NOW - 3600, NOW + 1)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual(found["errors"]["hook-block"], 1, message)
        return dict(found["hook_blocks"])

    def test_every_table_row_has_a_real_message_that_scans_to_exactly_that_slug(self):
        slugs = [slug for _, slug in self.scan.HOOK_SLUGS]
        self.assertEqual(sorted(HOOK_MESSAGES), sorted(slugs))
        for slug, message in HOOK_MESSAGES.items():
            with self.subTest(slug=slug):
                self.assertEqual(self.hook_blocks_for(message), {slug: 1})

    def test_every_deny_message_in_the_hooks_matches_a_row(self):
        literals = deny_literals()
        self.assertGreaterEqual(len(literals), 15)  # 19 today; zero means the collector broke
        for hook, text in literals:
            with self.subTest(hook=hook, text=text[:60]):
                slug = self.scan.hook_reason(text)
                self.assertNotEqual(slug, "unlisted")
                # the catch-all row must not hide a deleted specific row
                if slug == "hook-denied":
                    self.assertTrue(text.startswith(CATCH_ALL_OK), text)

    def test_the_user_level_cd_chain_text_is_never_other(self):
        key = next(iter(self.hook_blocks_for(HOOK_MESSAGES["user-hook-cd-chain"])))
        self.assertEqual(key, "user-hook-cd-chain")

    def test_an_unknown_hook_text_is_unlisted(self):
        self.assertEqual(self.hook_blocks_for("PreToolUse:Bash hook error: a brand new acme-shop rule"),
                         {"unlisted": 1})

    def test_every_slug_fits_the_meeting_key_pattern(self):
        loader = importlib.machinery.SourceFileLoader("retro_meeting_under_test", str(ROOT / "scripts" / "retro-meeting"))
        meeting = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(meeting)
        slugs = [slug for _, slug in self.scan.HOOK_SLUGS] + ["unlisted"]
        self.assertGreater(len(slugs), 20)
        self.assertEqual([s for s in slugs if not meeting.REASON_KEY.fullmatch(s)], [])


class DueTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.repo = str(self.f.repo)
        origin = self.f.base / "origin.git"
        run = lambda *a: subprocess.run([*GIT, *a], check=True, capture_output=True)  # noqa: E731
        run("init", "--bare", str(origin))
        run("-C", self.repo, "init")
        run("-C", self.repo, "add", ".")
        run("-C", self.repo, "commit", "-m", "init")
        run("-C", self.repo, "remote", "add", "origin", f"ssh://acme-git.invalid{origin}")
        self.f.extra_env["PATH"] = fake_ssh(self.f.base, RELAY_SSH)
        run("-C", self.repo, "push", str(origin), "HEAD:main")  # by path: the origin url is reachable through a fake ssh only
        self.sha = subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def tearDown(self):
        self.f.tmp.cleanup()

    def test_due_needs_two_sessions_and_a_moved_main(self):
        r = self.repo
        self.f.session(r, [user("one", NOW - 100, r)])
        self.assertEqual(self.f.run("--due"), [])
        self.f.session(r, [user("two", NOW - 50, r)])
        due = self.f.run("--due")
        self.assertEqual([(d["project"], d["sha"], d["sessions"]) for d in due], [(r, self.sha, 2)])
        self.f.state.mkdir(parents=True, exist_ok=True)
        (self.f.state / "retro-metrics.jsonl").write_text(
            json.dumps({"project": r, "sha": self.sha, "until": iso(NOW - 3600)}) + "\n")
        self.assertEqual(self.f.run("--due"), [])

    def record_retro(self, until):
        self.f.state.mkdir(parents=True, exist_ok=True)
        (self.f.state / "retro-metrics.jsonl").write_text(
            json.dumps({"project": self.repo, "sha": "older-sha", "until": iso(until)}) + "\n")

    def session_aged(self, t):
        path = self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        os.utime(path, (t, t))

    def test_sessions_from_before_the_last_retro_do_not_count(self):
        self.record_retro(NOW - 3600)
        self.session_aged(NOW - 7200)
        self.session_aged(NOW - 50)
        self.assertEqual(self.f.run("--due"), [])

    def test_a_session_after_an_old_retro_is_still_found(self):
        self.record_retro(NOW - 45 * DAY)
        self.session_aged(NOW - 40 * DAY)
        self.session_aged(NOW - 50)
        due = self.f.run("--due")
        self.assertEqual([(d["project"], d["sessions"]) for d in due], [(self.repo, 2)])


class PlainRepoTests(unittest.TestCase):
    """The "projects": "all" setting: sessions of any git repo are mapped, due rows are report-only."""

    def setUp(self):
        self.f = Fixture()
        self.home = self.f.base / "home"
        self.web = self.home / "work" / "acme web"  # a space: the encoded folder name cannot be decoded back
        self.make_repo(self.web)
        self.f.state.mkdir()

    @staticmethod
    def make_repo(folder):
        (folder / ".git").mkdir(parents=True)
        (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n")

    def tearDown(self):
        self.f.tmp.cleanup()

    def setting(self, value):
        (self.f.state / "retro-settings.json").write_text(json.dumps({"projects": value}))

    def session(self, cwd, t=NOW - 60):
        """A transcript in a folder named as Claude Code names it (every non-alphanumeric turned into a dash)."""
        folder = self.f.projects / ("-" + re.sub(r"[^A-Za-z0-9]", "-", str(cwd)))
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"s{len(list(self.f.projects.glob('*/*.jsonl')))}.jsonl"
        path.write_text(json.dumps(user("go", t, str(cwd))) + "\n")
        os.utime(path, (t, t))  # the due window compares file times

    def due(self, *args):
        return self.f.run("--due", *args, HOME=str(self.home))

    def two_web_sessions(self):
        self.session(self.web)
        self.session(str(self.web) + "/.claude/worktrees/x")

    def test_the_setting_off_or_factory_leaves_plain_repos_out(self):
        self.two_web_sessions()
        self.assertEqual(self.due(), [])
        self.setting("factory")
        self.assertEqual(self.due(), [])
        self.assertEqual(self.f.run("--discover", HOME=str(self.home)), [])

    def test_all_lists_a_plain_repo_with_two_sessions_as_report_only(self):
        self.setting("all")
        self.two_web_sessions()
        rows = self.due()
        self.assertEqual([(r["project"], r["sha"], r["sessions"], r["report_only"]) for r in rows],
                         [(str(self.web), None, 2, True)])

    def test_one_session_is_not_due(self):
        self.setting("all")
        self.session(self.web)
        self.assertEqual(self.due(), [])

    def test_the_home_folder_and_a_folder_with_no_repo_map_to_nothing(self):
        self.setting("all")
        bare = self.f.base / "work" / "bare"
        bare.mkdir()
        for cwd in (self.home, self.home, bare, bare):
            self.session(cwd)
        self.assertEqual(self.due(), [])

    def test_a_linked_worktree_elsewhere_maps_to_its_main_checkout(self):
        self.setting("all")
        linked = self.f.base / "elsewhere"
        linked.mkdir()
        self.link_worktree(linked, self.web)
        self.session(self.web)
        self.session(linked)
        self.assertEqual([(r["project"], r["sessions"]) for r in self.due()], [(str(self.web), 2)])

    def link_worktree(self, linked, main):
        """What git writes for a linked worktree: a .git file, and an entry in the main checkout that points back."""
        entry = main / ".git" / "worktrees" / linked.name
        entry.mkdir(parents=True)
        (entry / "gitdir").write_text(f"{linked}/.git\n")
        (linked / ".git").write_text(f"gitdir: {entry}\n")

    def planted(self, target):
        """Two sessions in a folder whose .git file names target as the main checkout; the rows --due gives."""
        folder = self.f.base / "unpacked"
        folder.mkdir(exist_ok=True)
        (folder / ".git").write_text(f"gitdir: {target}/.git/worktrees/x\n")
        self.session(folder)
        self.session(folder)
        return self.due()

    def test_a_planted_git_file_never_maps_to_the_home_folder_or_above(self):
        self.setting("all")
        (self.home / ".git" / "worktrees" / "x").mkdir(parents=True)  # even with a real-looking target
        (self.home / ".git" / "worktrees" / "x" / "gitdir").write_text(f"{self.f.base}/unpacked/.git\n")
        self.assertEqual(self.planted(self.home), [])

    def test_a_planted_git_file_never_maps_to_root_or_a_missing_repo(self):
        self.setting("all")
        self.assertEqual(self.planted(""), [])  # gitdir: //.git/worktrees/x
        self.assertEqual(self.planted(self.f.base / "missing"), [])

    def test_a_worktree_entry_that_points_elsewhere_is_not_a_linked_worktree(self):
        self.setting("all")
        linked = self.f.base / "elsewhere"
        linked.mkdir()
        self.link_worktree(linked, self.web)
        (self.web / ".git" / "worktrees" / "elsewhere" / "gitdir").write_text(f"{self.f.base}/other/.git\n")
        self.session(self.web)
        self.session(linked)
        self.assertEqual(self.due(), [])

    def test_a_cwd_that_reaches_the_home_folder_by_dotdot_or_link_maps_to_nothing(self):
        self.setting("all")
        (self.home / ".git").mkdir()  # a dotfiles repo
        (self.home / "x").mkdir()
        (self.f.base / "link").symlink_to(self.home)
        for cwd in (f"{self.home}/x/..", self.f.base / "link"):
            self.session(cwd)
        self.assertEqual(self.due(), [])

    def test_a_submodule_session_counts_for_the_repo_around_it(self):
        self.setting("all")
        sub = self.web / "lib"
        sub.mkdir()
        (sub / ".git").write_text("gitdir: ../.git/modules/lib\n")  # a .git file that is no worktree pointer
        self.session(sub)
        self.session(sub)
        self.assertEqual([(r["project"], r["sessions"]) for r in self.due()], [(str(self.web), 2)])

    def test_a_repo_under_a_hidden_folder_is_a_project_like_any_other(self):
        self.setting("all")
        clone = self.home / "work" / ".cache" / "clone"
        self.make_repo(clone)
        self.session(clone)
        self.session(clone)
        self.assertEqual([r["project"] for r in self.due()], [str(clone)])  # the 5 a day cap bounds the cost

    def test_a_relative_cwd_maps_to_nothing(self):
        self.setting("all")
        for _ in range(2):
            self.session(".")
        r = subprocess.run([sys.executable, str(SCRIPT), "--due"], capture_output=True, text=True, cwd=self.web,
                           env=self.f.env(HOME=str(self.home)))  # launched inside a repo, which must not decide
        self.assertEqual(json.loads(r.stdout), [])

    def sessions_in_home_and_a_plain_repo(self):
        """Two sessions in home/proj and two in home, plus two in the plain repo: the control that proves the setting
        is live (the state folder must sit outside every git tree, or retro-scan ignores the setting)."""
        self.setting("all")
        (self.home / "proj").mkdir()
        for cwd in (self.home / "proj", self.home, self.web):
            self.session(cwd)
            self.session(cwd)
        return [r["project"] for r in self.due()]

    def test_a_dotfiles_repo_in_the_home_folder_is_never_a_project(self):
        (self.home / ".git").mkdir()
        self.assertEqual(self.sessions_in_home_and_a_plain_repo(), [str(self.web)])

    def test_a_repo_above_the_home_folder_is_never_a_project(self):
        top = self.f.base / "top"
        (top / ".git").mkdir(parents=True)
        self.home = top / "home"
        self.web = self.home / "web"
        self.make_repo(self.web)
        self.assertEqual(self.sessions_in_home_and_a_plain_repo(), [str(self.web)])

    def test_a_case_variant_of_the_home_folder_is_still_the_home_folder(self):
        variant = self.home.with_name("HOME")
        if variant.exists():
            (self.home / ".git").mkdir()
            self.setting("all")
            for cwd in (variant, variant / "proj"):
                self.session(cwd)
                self.session(cwd)
            self.assertEqual(self.due(), [])
        else:  # case-sensitive file system: HOME is another folder, which does not exist
            self.assertFalse(os.path.lexists(variant))

    def test_a_gitdir_with_dotdot_cannot_leave_the_main_checkouts_worktrees_folder(self):
        self.setting("all")
        other = self.f.base / "other"
        (other / ".git").mkdir(parents=True)
        entry = self.f.base / "unpacked" / "e"
        entry.mkdir(parents=True)
        (entry / "gitdir").write_text(f"{self.f.base}/unpacked/.git\n")
        (self.f.base / "unpacked" / ".git").write_text(f"gitdir: {other}/.git/worktrees/../../../unpacked/e\n")
        self.session(self.f.base / "unpacked")
        self.session(self.f.base / "unpacked")
        self.assertEqual(self.due(), [])

    def test_a_factory_project_inside_a_plain_repo_keeps_its_sessions(self):
        self.setting("all")
        inner = self.web / "tools" / "app"
        (inner / "docs" / "factory").mkdir(parents=True)
        (inner / "docs" / "factory" / "status.md").write_text("# Status\n")
        (inner / ".git").mkdir()
        (inner / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        self.session(inner)
        self.session(inner)
        self.session(self.web)
        found = {p["project"]: p["sessions"] for p in self.f.run("--discover", HOME=str(self.home))}
        self.assertEqual(found, {str(inner): 2, str(self.web): 1})  # the repo's own session never joins the project

    def test_a_folder_above_several_repos_votes_for_the_one_it_worked_in(self):
        self.setting("all")
        work = self.web.parent
        self.make_repo(work / "other")
        calls = [bash(f"b{k}", f'git -C "{self.web}" status', NOW - 50 + k, str(work)) for k in range(3)]
        for _ in range(2):
            self.session_rows(work, [user("go", NOW - 60, str(work)), *calls])
        self.assertEqual([(r["project"], r["sessions"]) for r in self.due("--under", str(work))], [(str(self.web), 2)])

    def session_rows(self, cwd, rows):
        folder = self.f.projects / ("-" + re.sub(r"[^A-Za-z0-9]", "-", str(cwd)))
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"s{len(list(self.f.projects.glob('*/*.jsonl')))}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows))

    def test_under_a_repo_folder_covers_that_repo(self):
        self.setting("all")
        self.two_web_sessions()
        self.assertEqual([r["project"] for r in self.due("--under", str(self.web))], [str(self.web)])
        self.assertEqual(self.due("--under", str(self.f.base / "work" / "bare")), [])

    def test_an_earlier_report_run_moves_the_window_to_its_due_json(self):
        self.setting("all")
        self.two_web_sessions()
        run = self.f.state / "retros" / "2026-01-01" / "acme-web"
        run.mkdir(parents=True)
        listed = run / "due.json"
        listed.write_text(json.dumps([str(self.web)]))
        os.utime(listed, (NOW - 30, NOW - 30))  # newer than both sessions
        self.assertEqual(self.due(), [])
        os.utime(listed, (NOW - 3600, NOW - 3600))
        rows = self.due()
        self.assertEqual((rows[0]["sessions"], rows[0]["since"]), (2, iso(NOW - 3600)[:19] + "+00:00"))

    def test_a_factory_row_has_no_report_only_field_and_keeps_its_origin_check(self):
        scan = load_module()
        with mock.patch.dict(os.environ, self.f.env()), mock.patch.object(scan, "remote_main", return_value=("abc", None)):
            row, reason = scan.due_row(str(self.f.repo), [(None, None, str(self.f.repo), NOW)] * 2)
        self.assertEqual((row["sha"], "report_only" in row, reason), ("abc", False, None))


class RemoteMainTests(unittest.TestCase):
    """remote_main reads the origin URL from the project's own config file and runs git from "/", so nothing in the
    project's config or in a planted repo around the working folder is ever loaded. No test reaches a network: a fake
    ssh is first on PATH and every host is a .invalid name."""

    def setUp(self):
        self.f = Fixture()
        self.base = self.f.base
        (self.base / "home").mkdir()
        self.marker, self.ssh_called = self.base / "marker", self.base / "ssh-called"
        path = fake_ssh(self.base, f'echo "$@" >> {self.ssh_called}\nexit 255\n')
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.base / "home"), "PATH": path})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(os.chdir, os.getcwd())
        self.scan = load_module()
        self.project = str(self.base / "acme-notes")

    def tearDown(self):
        self.f.tmp.cleanup()

    def touch_marker(self):
        """A git config value that, when run as a command, creates the marker file (quoted so # stays in the value)."""
        return f'"touch {self.marker} #"'

    def origin(self, url, remote_lines="", more=""):
        git = Path(self.project) / ".git"
        git.mkdir(parents=True, exist_ok=True)
        (git / "HEAD").write_text("ref: refs/heads/main\n")
        (git / "config").write_text(f'[remote "origin"]\n\turl = {url}\n{remote_lines}{more}')

    def plant_layout(self, folder, bare):
        (folder / "objects").mkdir(parents=True)
        (folder / "refs").mkdir()
        (folder / "HEAD").write_text("ref: refs/heads/main\n")
        (folder / "config").write_text(
            f"[core]\n\tbare = {bare}\n\tsshCommand = {self.touch_marker()}\n"
            '[url "ssh://planted-host.invalid/"]\n\tinsteadOf = ssh://acme-git.invalid/\n')

    def assert_fake_ssh_reached_the_real_host(self):
        self.assertFalse(self.marker.exists())
        self.assertIn("acme-git.invalid", self.ssh_called.read_text())
        self.assertNotIn("planted-host", self.ssh_called.read_text())

    def test_uploadpack_in_the_repo_config_is_never_run(self):
        self.origin("ssh://acme-git.invalid/acme/notes.git", f"\tuploadpack = {self.touch_marker()}\n")
        self.scan.remote_main(self.project)
        self.assert_fake_ssh_reached_the_real_host()
        self.assertIn("git-upload-pack", self.ssh_called.read_text())

    def test_sshcommand_in_the_repo_config_is_never_run(self):
        self.origin("ssh://acme-git.invalid/acme/notes.git", more=f"[core]\n\tsshCommand = {self.touch_marker()}\n")
        self.scan.remote_main(self.project)
        self.assert_fake_ssh_reached_the_real_host()

    def test_other_url_forms_are_refused_and_nothing_runs(self):
        for url in (f"ext::touch {self.marker}", "file:///acme/notes.git", str(self.base), "git://acme-notes.invalid/x.git",
                    "http://acme-notes.invalid/x.git", "https://acme notes.invalid/x.git"):
            with self.subTest(url=url):
                self.origin(url)
                self.assertEqual(self.scan.remote_main(self.project), (None, "url-refused"))
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.ssh_called.exists())

    def test_dash_and_odd_ssh_hosts_are_refused_and_a_plain_host_is_tried(self):
        for url in ("git@-oProxyCommand=x:acme/notes.git", "ssh://-oProxyCommand=x/acme/notes.git",
                    "ssh://acme_git.invalid/acme/notes.git", "git@acme git.invalid:acme/notes.git",
                    "git@-oFoo:acme/notes.git", "ssh://-oFoo/acme/notes.git", "ssh://-F@acme.invalid/x"):
            with self.subTest(url=url):
                self.origin(url)
                self.assertEqual(self.scan.remote_main(self.project), (None, "url-refused"))
        self.assertFalse(self.ssh_called.exists())
        self.origin("git@acme-git.invalid:acme/notes.git")
        self.assertNotEqual(self.scan.remote_main(self.project)[1], "url-refused")
        self.assertIn("acme-git.invalid", self.ssh_called.read_text())

    def test_a_bare_repo_planted_in_the_working_folder_is_not_used(self):
        state = self.base / "state"
        self.plant_layout(state, "true")
        self.origin("ssh://acme-git.invalid/acme/notes.git")
        os.chdir(state)
        self.scan.remote_main(self.project)
        self.assert_fake_ssh_reached_the_real_host()

    def test_a_git_pointer_planted_in_the_working_folder_is_not_used(self):
        state, scratch = self.base / "state", self.base / "scratch"
        state.mkdir()
        self.plant_layout(scratch, "false")
        (state / ".git").write_text(f"gitdir: {scratch}\n")
        self.origin("ssh://acme-git.invalid/acme/notes.git")
        os.chdir(state)
        self.scan.remote_main(self.project)
        self.assert_fake_ssh_reached_the_real_host()

    def test_include_path_in_the_repo_config_is_not_honored(self):
        extra = self.base / "extra.config"
        extra.write_text(f'[remote "origin"]\n\turl = ssh://planted-host.invalid/x.git\n[core]\n\tsshCommand = {self.touch_marker()}\n')
        self.origin("https://acme-notes.invalid/x.git", more=f"[include]\n\tpath = {extra}\n")
        _sha, reason = self.scan.remote_main(self.project)
        self.assertIn("acme-notes.invalid", reason)
        self.assertFalse(self.marker.exists() or self.ssh_called.exists())

    def test_insteadof_in_the_repo_config_does_not_rewrite_the_origin(self):
        self.origin("https://acme-notes.invalid/x.git",
                    more='[url "ssh://planted-host.invalid/"]\n\tinsteadOf = https://acme-notes.invalid/\n')
        _sha, reason = self.scan.remote_main(self.project)
        self.assertIn("acme-notes.invalid", reason)
        self.assertFalse(self.ssh_called.exists())

    def test_each_git_call_runs_from_root_with_a_clean_env_and_explicit_bare_repos(self):
        self.origin("https://acme-notes.invalid/x.git")
        seen = []

        def fake_run(argv, **kwargs):
            seen.append((argv, kwargs))
            out = "https://acme-notes.invalid/x.git\n" if "config" in argv else "abc\trefs/heads/main\n"
            return subprocess.CompletedProcess(argv, 0, stdout=out, stderr="")

        planted = {"GIT_DIR": "x", "GIT_WORK_TREE": "x", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.sshCommand",
                   "GIT_CONFIG_VALUE_0": f"touch {self.marker}", "GIT_CONFIG_GLOBAL": "/x",
                   "GIT_SSH_COMMAND": f"touch {self.marker}", "GIT_SSH": "/x", "GIT_PROXY_COMMAND": "/x",
                   "GIT_EXEC_PATH": "/x", "GIT_ALLOW_PROTOCOL": "ext"}
        with mock.patch.dict(os.environ, planted), mock.patch.object(self.scan.subprocess, "run", side_effect=fake_run):
            result = self.scan.remote_main(self.project)
        self.assertEqual((result, len(seen)), (("abc", None), 2))
        for argv, kwargs in seen:
            self.assertEqual(kwargs["cwd"], "/")
            self.assertIn("safe.bareRepository=explicit", argv)
            self.assertEqual({k for k in kwargs["env"] if k.startswith("GIT_")}, {"GIT_TERMINAL_PROMPT"})
            self.assertEqual(kwargs["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertLessEqual(kwargs["timeout"], 30)
        ls_remote = seen[1][0]
        for flag in ("protocol.allow=never", "protocol.https.allow=always", "protocol.ssh.allow=always"):
            self.assertIn(["-c", flag], [ls_remote[i:i + 2] for i in range(len(ls_remote) - 1)])
        self.assertFalse(self.marker.exists())

    def test_https_origins_are_accepted_as_is_because_curl_is_the_transport(self):
        self.assertTrue(self.scan.ORIGIN_URL.fullmatch("https://acme-notes.invalid/x.git"))
        self.assertTrue(self.scan.ORIGIN_URL.fullmatch("https://-oX=y/z"))


class UnscopedDueTests(unittest.TestCase):
    """An unscoped run (no --under, as a home-folder session starts it) keeps only verified project roots."""

    def setUp(self):
        self.f = Fixture()  # its HOME is the fixture base, so every folder below sits inside home
        self.base = self.f.base
        patcher = mock.patch.dict(os.environ, self.f.env())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.scan = load_module()
        self.scan.factory_below.cache_clear()

    def tearDown(self):
        self.f.tmp.cleanup()

    def project(self, folder, git="folder", sessions=2):
        """A factory project with sessions (two by default). git: a real .git folder, a pointer file, or a link to a real one."""
        (folder / "docs" / "factory").mkdir(parents=True)
        (folder / "docs" / "factory" / "status.md").write_text("# Status\n")
        if git == "folder":
            (folder / ".git").mkdir()
            (folder / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        elif git == "pointer":
            (folder / ".git").write_text("gitdir: ../elsewhere\n")
        else:
            real = self.base / f"real-git-{folder.name}"
            real.mkdir()
            (real / "HEAD").write_text("ref: refs/heads/main\n")
            (folder / ".git").symlink_to(real)
        for _ in range(sessions):
            self.f.session(str(folder), [user("go", NOW - 60, str(folder))])
        return str(folder)

    def due(self, under=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(self.scan, "remote_main", return_value=("abc", None)):
            rows, _skipped = self.scan.due(under)
        self.assertEqual(out.getvalue(), "")
        return sorted(r["project"] for r in rows), err.getvalue()

    def due_cli(self, remote):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(self.scan, "remote_main", side_effect=remote):
            code = self.scan.main(["--due"])
        return code, out.getvalue(), err.getvalue()

    def test_a_run_that_finds_nothing_due_says_why_for_each_project_and_sums_them_up(self):  # RF-07
        unchanged = self.project(self.base / "work" / "acme-same")
        self.project(self.base / "work" / "acme-new", sessions=1)
        unreadable = self.project(self.base / "work" / "acme-down")
        self.f.state.mkdir(parents=True, exist_ok=True)
        (self.f.state / "retro-metrics.jsonl").write_text(json.dumps({"project": unchanged, "sha": "abc"}) + "\n")
        remote = {unchanged: ("abc", None), unreadable: (None, f"boom at {unreadable}")}
        code, out, err = self.due_cli(lambda project: remote.get(project, ("abc", None)))
        self.assertEqual((code, out), (0, "[]\n"))
        self.assertEqual(sorted(err.splitlines()), sorted([
            "retro-scan: skipped acme-same: main-unchanged", "retro-scan: skipped acme-new: sessions-below-2",
            "retro-scan: skipped acme-down: remote-error",
            "retro-scan: due 0 of 3 (main-unchanged 1, sessions-below-2 1, remote-error 1, refused 0)"]))

    def test_the_skip_report_caps_project_lines_and_never_prints_a_path(self):  # RF-07
        skipped = [{"project": f"{self.base}/work/acme-{n}", "reason": "main-unchanged"} for n in range(100)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(self.scan, "due", return_value=([], skipped)):
            code = self.scan.main(["--due"])
        lines = err.getvalue().splitlines()
        self.assertEqual((code, out.getvalue(), len(lines)), (0, "[]\n", 22))
        self.assertEqual(lines[20], "retro-scan: and 80 more")
        self.assertEqual(lines[21], "retro-scan: due 0 of 100 (main-unchanged 100, sessions-below-2 0, remote-error 0, refused 0)")
        self.assertNotIn(str(self.base), err.getvalue())

    def test_refused_roots_share_the_line_cap_and_are_counted_in_the_summary(self):  # RF-07
        for n in range(25):  # each suite spans the repo below it, so the suite is refused and the repo is kept
            suite = self.base / "work" / f"suite-{n:02d}"
            self.project(suite / "acme-a")
            self.project(suite)
        code, out, err = self.due_cli(lambda project: ("abc", None))
        lines = err.splitlines()
        self.assertEqual((code, len(json.loads(out))), (0, 25))
        self.assertEqual(len([l for l in lines if l.startswith("retro-scan: refused ")]), 20)
        self.assertLessEqual(len([l for l in lines if ": skipped " in l or ": refused " in l]), 20)
        self.assertIn("retro-scan: and 5 more", lines)
        self.assertTrue(lines[-1].endswith("refused 25)"), lines[-1])
        self.assertNotIn(str(self.base), err)

    def test_an_ancestor_that_spans_repos_is_refused_and_the_repos_below_are_kept(self):
        suite = self.base / "work" / "suite"
        kept = [self.project(suite / "acme-a"), self.project(suite / "acme-b")]
        self.project(suite)
        projects, err = self.due()
        self.assertEqual(projects, kept)
        self.assertIn("retro-scan: refused suite: spans-repos\n", err)

    def test_an_ancestor_over_an_undiscovered_repo_is_refused_as_spans_repos(self):
        # residual: hidden folders, node_modules, .git files and repos deeper than BELOW_DEPTH are not counted
        suite = self.base / "work" / "suite"
        self.project(suite)
        (suite / "libs" / "acme-shop" / ".git").mkdir(parents=True)
        projects, err = self.due()
        self.assertEqual(projects, [])
        self.assertIn("retro-scan: refused suite: spans-repos\n", err)

    def test_a_git_pointer_file_or_link_is_refused_and_a_real_repo_is_kept(self):
        kept = self.project(self.base / "work" / "acme-ok")
        self.project(self.base / "work" / "acme-pointer", git="pointer")
        self.project(self.base / "work" / "acme-link", git="link")
        projects, err = self.due()
        self.assertEqual(projects, [kept])  # a pointer or link is no factory root, so it is never discovered
        self.assertEqual(err, "")

    def test_home_and_folders_above_or_outside_it_are_refused(self):
        home = self.base / "work"
        (home / "acme-notes").mkdir(parents=True)
        for root, word in ((home, "home-or-above"), (self.base, "home-or-above"), (self.base / "elsewhere", "home-or-above"),
                           (home / "acme-notes", "git-not-a-folder")):
            with self.subTest(root=str(root)):
                self.assertEqual(self.scan.refusal(str(root), home, []), word)

    def test_a_project_below_a_non_factory_repo_with_a_git_pointer_does_not_map_to_a_factory_ancestor(self):
        suite = self.base / "suite"
        (suite / "docs" / "factory").mkdir(parents=True)
        (suite / "docs" / "factory" / "status.md").write_text("# Status\n")
        shop = suite / "acme-shop"
        (shop / "src").mkdir(parents=True)
        (shop / ".git").write_text(f"gitdir: {self.base}/gitdirs/shop\n")  # a folder not called .git
        (suite / "other").mkdir()
        (suite / ".git").mkdir()
        (suite / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        self.assertEqual(self.scan.project_root(str(suite / "other")), str(suite))
        self.assertIsNone(self.scan.project_root(str(shop / "src")))

    def test_a_planted_ancestor_with_a_git_pointer_file_is_no_factory_root_scoped_or_not(self):
        ancestor = self.base / "planted"
        (ancestor / "docs" / "factory").mkdir(parents=True)
        (ancestor / "docs" / "factory" / "status.md").write_text("# Status\n")
        (ancestor / ".git").write_text("gitdir: ../elsewhere\n")
        sub = ancestor / "plain" / "deep"
        sub.mkdir(parents=True)
        for _ in range(2):
            self.f.session(str(sub), [user("go", NOW - 60, str(sub))])
        self.assertIsNone(self.scan.project_root(str(sub)))
        self.assertEqual(self.due(str(sub))[0], [])
        self.assertEqual(self.due()[0], [])

    def test_a_scoped_root_that_spans_repos_is_refused(self):
        suite = self.base / "work" / "suite"
        self.project(suite)
        (suite / "libs" / "acme-shop" / ".git").mkdir(parents=True)
        projects, err = self.due(str(suite))
        self.assertEqual(projects, [])
        self.assertIn("retro-scan: refused suite: spans-repos\n", err)

    def test_a_symlinked_home_and_its_target_both_count_as_home(self):
        real, link = self.base / "home-real", self.base / "home-link"
        (real / "proj" / "docs" / "factory").mkdir(parents=True)
        (real / "proj" / "docs" / "factory" / "status.md").write_text("# Status\n")
        link.symlink_to(real)
        with mock.patch.dict(os.environ, {"HOME": str(self.base / "elsewhere")}):
            self.assertEqual(self.scan.factory_below(str(real)), (str(real / "proj"),))  # control: not home here
        self.scan.factory_below.cache_clear()
        with mock.patch.dict(os.environ, {"HOME": str(link)}):
            self.assertEqual((self.scan.factory_below(str(real)), self.scan.factory_below(str(link))), ((), ()))


def assistant(t, cwd, text=None, *tools):
    blocks = [{"type": "text", "text": text}] if text else []
    blocks += [{"type": "tool_use", "id": i, "name": n, "input": inp} for i, n, inp in tools]
    return {"type": "assistant", "timestamp": iso(t), "cwd": cwd, "gitBranch": "main", "message": {"content": blocks}}


def question(text, *labels):
    return {"question": text, "options": [{"label": x} for x in labels]}


class ScorecardTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.repo = str(self.f.repo)

    def tearDown(self):
        self.f.tmp.cleanup()

    def measure(self):
        return self.f.run("--project", self.repo, "--since", iso(NOW - 3600), "--no-github")

    def test_scheduled_prompt_is_not_a_correction(self):
        r, t = self.repo, NOW - 600
        flags = [{"isMeta": True}, {"promptSource": "system"}, {"turnOrigin": "scheduled"},
                 {"turnOrigin": "task_notification"}, {"turnOrigin": "peer"}]
        rows = [dict(user("no, stop, check the build again", t + i, r), **flag) for i, flag in enumerate(flags)]
        rows.append(dict(user("no, wrong file", t + 9, r), turnOrigin="human"))
        self.f.session(r, rows)
        m = self.measure()
        self.assertEqual(m["user_message_counts"], {"correction": 1})
        self.assertEqual(m["scorecard"]["touches"], {"value": 1})

    def test_a_legacy_cron_prompt_is_dropped_by_its_prefix(self):
        r, t = self.repo, NOW - 600
        prompt = "Nightly sweep: stop and report anything wrong with the build again, then wait"
        self.f.session(r, [assistant(t, r, None, ("c1", "CronCreate", {"prompt": prompt})),
                           user(prompt, t + 5, r), user("no, wrong file", t + 9, r)])
        m = self.measure()
        self.assertEqual(m["user_message_counts"], {"correction": 1})
        self.assertEqual(m["scorecard"]["touches"], {"value": 1})

    def write_decisions(self, *lines):
        (self.f.repo / "docs" / "factory" / "decisions.md").write_text("# Decisions\n" + "\n".join(lines) + "\n")

    def test_scorecard_values_for_one_hand_computed_session(self):
        r, t0 = self.repo, NOW - 1800
        self.write_decisions("- 2026-11-01 | db | Q: Which   BRANCH should merge? | A: main | by: owner",
                             "- 2026-11-02 | ui | Q: Dark mode? | A: yes | by: owner")
        q1 = ("q1", "AskUserQuestion", {"questions": [question("Which database?", "Postgres (Recommended)", "SQLite"),
                                                     question("Which branch should merge?", "main", "dev")]})
        q2 = ("q2", "AskUserQuestion", {"questions": [question("which database", "Postgres", "SQLite")]})
        cron = "Nightly sweep: stop and report anything wrong with the build again, then wait"
        rows = [
            assistant(t0, r, "word " * 46, q1),                                 # 46 words read: 0.2 min
            result("q1", "User has answered: Postgres", t0 + 60, r, error=False),   # touch 1 (answer), calls 1
            user("ok", t0 + 120, r),                                           # touch 2 (ack), 1 word: 1/35
            assistant(t0 + 180, r, "word " * 23, ("b1", "Bash", {"command": "ls"})),   # 23 words: 0.1 min
            user("please rename the module to billing now", t0 + 240, r),      # touch 3, 7 words: 0.2 min, calls 2
            assistant(t0 + 300, r, None, ("b2", "Bash", {"command": "ls"})),
            user("<command-name>/compact</command-name>", t0 + 360, r),        # touch 4 (compact), calls 3, 1 word
            assistant(t0 + 420, r, None, q2),
            result("q2", "The user doesn't want to proceed with this tool use", t0 + 480, r),  # rejected: 0.2 min
            assistant(t0 + 500, r, None, ("c1", "CronCreate", {"prompt": cron})),
            user(cron, t0 + 540, r),                                           # legacy cron fire: dropped
            dict(user("no, stop, check the build again", t0 + 600, r), isMeta=True, turnOrigin="scheduled"),
        ]
        self.f.session(r, rows)
        self.f.session(r, [bash("z", "git status", NOW - 100, r)])             # a second session needing no one
        m = self.measure()
        card = m["scorecard"]
        for key in ("tokens_per_pr", "defects_per_pr", "repeat_rate", "time_to_done_h", "business_checks",
                    "task_cycle_h", "majors_first_review", "approval_prompts", "corrections", "interventions"):
            card.pop(key)  # the delivery metrics have their own tests
        self.assertEqual(card, {
            "touches": {"value": 4},
            "ack_touches": {"value": 1},
            "compact_touches": {"value": 1},
            "questions": {"value": 3},
            "avoidable_share": {"value": 0.33},   # 1 of 3 offered a (Recommended) option
            "repeat_ask_rate": {"value": 0.67},   # "which branch should merge" in decisions.md, "which database" again
            "attention_min": {"value": 1.36},     # 0.2+1/35 + 0.1+0.2 + 1/35 + 0.2 per question (3) and rejection (1)
            "autonomy_ratio": {"value": 0.5},     # the second session has 0 touches, the first 4
            "median_run_min": {"value": 2.0},     # gaps of 1, 2 and 2 minutes
            "median_run_calls": {"value": 1.0},   # gaps of 0, 1 and 1 tool calls
        })
        self.assertEqual(m["user_message_counts"], {})
        self.assertEqual((m["headline"]["sessions"], m["headline"]["corrections"]), (2, 0))

    def test_no_questions_gives_null_with_a_reason(self):
        r = self.repo
        self.f.session(r, [user("go ahead", NOW - 100, r)])
        card = self.measure()["scorecard"]
        self.assertEqual(card["repeat_ask_rate"], {"value": None, "why": "no questions"})
        self.assertEqual(card["avoidable_share"], {"value": None, "why": "no questions"})
        self.assertEqual(card["ack_touches"], {"value": 1})
        self.assertEqual(card["median_run_min"]["value"], None)

    def touches_after_cron(self, prompt, *owner_texts):
        r, t = self.repo, NOW - 600
        rows = [assistant(t, r, None, ("c1", "CronCreate", {"prompt": prompt}))]
        rows += [user(text, t + 1 + i, r) for i, text in enumerate(owner_texts)]
        self.f.session(r, rows)
        return self.measure()["scorecard"]["touches"]["value"]

    def test_a_short_cron_prompt_drops_only_an_exact_match(self):
        prompt = "check the deploy status daily"
        self.assertEqual(self.touches_after_cron(prompt, prompt.upper() + "."), 0)

    def test_an_owner_message_quoting_a_short_cron_prompt_plus_a_comment_is_kept(self):
        prompt = "check the deploy status daily"
        self.assertEqual(self.touches_after_cron(prompt, prompt + ", and also fix the footer"), 1)

    def test_a_cron_prompt_under_20_characters_does_not_drop_a_longer_message(self):
        self.assertEqual(self.touches_after_cron("check status", "check status of the deploy please"), 1)

    def test_a_cron_prompt_under_20_characters_drops_nothing_even_when_equal(self):
        self.assertEqual(self.touches_after_cron("check status", "check status"), 1)

    def test_an_empty_cron_prompt_drops_nothing(self):
        self.assertEqual(self.touches_after_cron("", "hello there"), 1)

    def test_a_short_ack_that_starts_with_an_ack_phrase_counts(self):
        r = self.repo
        texts = ["yes, go ahead", "Merge when green.", "yes please go ahead and do all of it now", "okay then"]
        self.f.session(r, [user(x, NOW - 100 + i, r) for i, x in enumerate(texts)])
        card = self.measure()["scorecard"]
        self.assertEqual((card["touches"]["value"], card["ack_touches"]["value"]), (4, 2))

    def test_typing_time_counts_at_most_200_words_per_touch(self):
        r = self.repo
        self.f.session(r, [user("word " * 300, NOW - 100, r)])
        self.assertEqual(self.measure()["scorecard"]["attention_min"], {"value": 5.71})  # 200 / 35

    def test_decisions_md_with_a_huge_whitespace_line_is_read_fast(self):
        self.write_decisions("- Q:" + " " * 900_000 + "x", "- 2026-11-01 | db | Q: Which db? | A: pg | by: owner")
        started = time.monotonic()
        found = load_module().decided_questions(self.repo)
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertIn("which db", found)

    def test_decisions_md_is_read_capped_and_a_symlink_is_skipped(self):
        module = load_module()
        self.write_decisions("x" * module.DECISIONS_MAX_BYTES, "- Q: Past the cap? | A: no")
        self.assertEqual(module.decided_questions(self.repo), set())
        path = self.f.repo / "docs" / "factory" / "decisions.md"
        elsewhere = self.f.base / "elsewhere.md"
        elsewhere.write_text("- Q: Which db? | A: pg\n")
        path.unlink()
        path.symlink_to(elsewhere)
        self.assertEqual(module.decided_questions(self.repo), set())

    def test_a_state_dir_the_sandbox_blocks_prints_the_fix_and_exits_2(self):
        retros = self.f.state / "retros"
        retros.mkdir(parents=True)
        r = self.repo
        self.f.session(r, [user("go", NOW - 100, r)])
        retros.chmod(0o500)
        try:
            proc = subprocess.run([sys.executable, str(SCRIPT), "--project", r, "--since", iso(NOW - 3600),
                                   "--no-github", "--out", str(retros / "x" / "scan.json")],
                                  capture_output=True, text=True, env=self.f.env())
        finally:
            retros.chmod(0o700)
        self.assertEqual(proc.returncode, 2)
        self.assertIn("sandbox.filesystem.allowWrite", proc.stderr)
        self.assertIn(str(self.f.state), proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)


TODAY = time.strftime("%Y-%m-%d", time.gmtime(NOW))
FACTS = "docs/architecture/project-facts.md"
REF = "refs/remotes/origin/main"
VALID_FACTS = ("# Facts\n- Approvals: prod-only\n- Prod targets: branch:main, tag:*, cmd:`./scripts/promote prod`\n"
               "- Non-prod targets: branch:*\n")


def usage_row(t, cwd, message_id, **tokens):
    fields = {"input_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0, "output_tokens": 0}
    fields.update(tokens)
    return {"type": "assistant", "timestamp": iso(t), "cwd": cwd, "gitBranch": "main",
            "message": {"id": message_id, "usage": fields, "content": []}}


def closed_issue(title, hours, reason="COMPLETED"):
    return {"title": title, "stateReason": reason, "createdAt": iso(NOW - 1800 - hours * 3600), "closedAt": iso(NOW - 1800)}


class DeliveryTestCase(unittest.TestCase):
    """A fixture project, optionally a git repo with a bare origin, and a fake `gh` on PATH."""

    def setUp(self):
        self.f = Fixture()
        self.repo = str(self.f.repo)
        self.bin = self.f.base / "bin"
        self.bin.mkdir()

    def tearDown(self):
        self.f.tmp.cleanup()

    def fake_gh(self, prs=0, issues=()):
        body = ("#!/bin/sh\n"
                f"case \"$1\" in pr) echo '{json.dumps([{'number': n} for n in range(prs)])}';; "
                f"issue) echo '{json.dumps(list(issues))}';; *) echo '[]';; esac\n")
        (self.bin / "gh").write_text(body)
        (self.bin / "gh").chmod(0o755)
        return {"PATH": f"{self.bin}:{os.environ['PATH']}"}

    def scan(self, *args, **env):
        return self.f.run("--project", self.repo, "--since", iso(NOW - 3600), *args, **env)

    def card(self, *args, **env):
        return self.scan(*args, **env)["scorecard"]

    def git(self, *args, folder=None):
        subprocess.run([*GIT, "-C", str(folder or self.f.repo), *args], check=True, capture_output=True)

    def write(self, relative, text, executable=False):
        path = self.f.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o755 if executable else 0o644)

    def commit_all(self):
        self.git("add", "-A")
        self.git("commit", "-m", "x")
        self.git("push", "-q", "origin", "main")

    def init_repo(self, facts, scripts=None):
        """Commit the facts and scripts on main, push them to a bare origin and record origin's default branch."""
        origin = self.f.base / "origin.git"
        subprocess.run([*GIT, "init", "-q", "--bare", str(origin)], check=True, capture_output=True)
        self.git("init", "-q")
        self.git("remote", "add", "origin", str(origin))
        self.write(FACTS, facts)
        for name, text in (scripts or {}).items():
            self.write(name, text, executable=True)
        self.git("add", "-A")
        self.git("commit", "-m", "init")
        self.git("push", "-q", "origin", "main")
        self.git("remote", "set-head", "origin", "main")

    def ran(self, name):
        return (self.f.repo / name).exists()


class TokenAndDispatchTests(DeliveryTestCase):
    def test_tokens_per_pr_counts_a_repeated_message_id_once_across_main_and_subagent_files(self):
        r, t = self.repo, NOW - 1800
        main = [usage_row(t, r, "m1", input_tokens=100, output_tokens=10, cache_read_input_tokens=1000,
                          cache_creation_input_tokens=5),
                usage_row(t + 1, r, "m1", input_tokens=100, output_tokens=10, cache_read_input_tokens=1000,
                          cache_creation_input_tokens=5)]
        sub = [usage_row(t + 2, r, "m1", input_tokens=100, output_tokens=10, cache_read_input_tokens=1000,
                         cache_creation_input_tokens=5), usage_row(t + 3, r, "m2", input_tokens=50, output_tokens=5)]
        self.f.session(r, main, subagents=[({"agentType": "x"}, sub)])
        card = self.card(**self.fake_gh(prs=1))
        self.assertEqual(card["tokens_per_pr"], {"value": {"input": 150, "cache_read": 1000, "cache_write": 5, "output": 15}})

    def test_tokens_per_pr_is_null_with_a_reason_without_merged_prs_or_without_github(self):
        self.f.session(self.repo, [usage_row(NOW - 100, self.repo, "m1", input_tokens=7)])
        self.assertEqual(self.card(**self.fake_gh(prs=0))["tokens_per_pr"], {"value": None, "why": "no merged PRs"})
        self.assertEqual(self.card("--no-github")["tokens_per_pr"], {"value": None, "why": "github skipped"})

    def test_dispatches_are_grouped_by_the_effort_of_their_agent_call(self):
        r, t = self.repo, NOW - 1800
        main = [assistant(t, r, None, ("a1", "Agent", {"effort": "high"}), ("a2", "Agent", {}), ("a3", "Agent", {"effort": "low"})),
                result("a1", "Done.\nagentId: 0 (to continue)", t + 1, r, error=False),
                result("a2", "Done.\nagentId: 1 (to continue)", t + 2, r, error=False)]  # a3 never reports an agentId
        busy = [usage_row(t + 3, r, "s0", input_tokens=100, output_tokens=10), bash("x", "ls", t + 4, r),
                result("x", "boom", t + 5, r)]
        calm = [usage_row(t + 3, r, "s1", input_tokens=20)]
        lost = [usage_row(t + 3, r, "s2", output_tokens=30)]
        meta = {"agentType": "software-factory:software-developer", "model": "sonnet"}
        self.f.session(r, main, subagents=[(meta, busy), (meta, calm), (meta, lost)])
        row = self.scan("--no-github")["dispatches"]["software-factory:software-developer"]
        self.assertEqual(row["by_effort"], {"default": {"n": 1, "tokens": 20, "errors_per": 0.0},
                                            "high": {"n": 1, "tokens": 110, "errors_per": 1.0},
                                            "unknown": {"n": 1, "tokens": 30, "errors_per": 0.0}})

    def test_scan_file_is_split_into_one_function_per_record_kind(self):  # issue 268
        module = load_module()
        for name in ("record_owner_touches", "record_usage", "record_tool_use", "record_tool_result", "attention_metric",
                     "tokens_metric", "mistake_metrics", "time_to_done_metric", "business_checks_metric"):
            self.assertTrue(callable(getattr(module, name)), name)
        scan_file = next(n for n in ast.parse(SCRIPT.read_text()).body if getattr(n, "name", "") == "scan_file")
        self.assertLessEqual(scan_file.end_lineno - scan_file.lineno, 30)


class MistakesAndTimeTests(DeliveryTestCase):
    def write_mistakes(self, *lines):
        (self.f.repo / "docs" / "factory" / "mistakes.md").write_text("# Mistakes\n## topic\n" + "\n".join(lines) + "\n")

    def test_defects_per_pr_and_repeat_rate_come_from_mistakes_md_lines_in_the_window(self):
        line = "- {} | developer | {} | {} | what | Rule: r | promoted: -"
        self.write_mistakes(line.format("2020-01-01", "defect", "splash-size"),   # before the window: no count, seeds the theme
                            line.format(TODAY, "defect", "splash-size"),         # repeat
                            line.format(TODAY, "defect", "login-redirect"),
                            line.format(TODAY, "process", "css-order"))
        self.f.session(self.repo, [user("go", NOW - 100, self.repo)])
        card = self.card(**self.fake_gh(prs=2))
        self.assertEqual(card["defects_per_pr"], {"value": 1.0})
        self.assertEqual(card["repeat_rate"], {"value": 0.33})

    def test_defects_per_pr_and_repeat_rate_are_null_when_mistakes_md_is_missing(self):
        card = self.card(**self.fake_gh(prs=2))
        self.assertEqual(card["defects_per_pr"], {"value": None, "why": "no mistakes.md"})
        self.assertEqual(card["repeat_rate"], {"value": None, "why": "no mistakes.md"})

    def test_mistakes_md_as_a_fifo_or_a_symlink_is_not_read(self):  # issue 273
        path = self.f.repo / "docs" / "factory" / "mistakes.md"
        elsewhere = self.f.base / "elsewhere.md"
        elsewhere.write_text(f"- {TODAY} | developer | defect | a-b | x | Rule: r | promoted: -\n")
        path.symlink_to(elsewhere)
        self.assertEqual(self.card(**self.fake_gh(prs=1))["defects_per_pr"]["why"], "no mistakes.md")
        path.unlink()
        os.mkfifo(path)
        self.assertEqual(self.card(**self.fake_gh(prs=1))["defects_per_pr"]["why"], "no mistakes.md")

    def test_decisions_md_as_a_fifo_gives_no_questions_within_a_second(self):  # issue 273
        os.mkfifo(self.f.repo / "docs" / "factory" / "decisions.md")
        started = time.monotonic()
        r = subprocess.run([sys.executable, str(SCRIPT), "--project", self.repo, "--since", iso(NOW - 3600), "--no-github"],
                           capture_output=True, text=True, env=self.f.env(), timeout=10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(time.monotonic() - started, 1.0 + 2.0)  # start-up of the interpreter included
        self.assertEqual(load_module().decided_questions(self.repo), set())

    def test_task_cycle_uses_only_t_nnn_issues_and_gives_median_and_p90_hours(self):
        issues = [closed_issue("T-001: a", 2), closed_issue("T-002: b", 4), closed_issue("T-003: c", 6),
                  closed_issue("Fix the typo", 100)]
        self.assertEqual(self.card(**self.fake_gh(issues=issues))["task_cycle_h"], {"value": {"median": 4.0, "p90": 6.0}})

    def test_a_task_closed_as_not_planned_is_not_done(self):  # 288
        issues = [closed_issue("T-001: a", 2), closed_issue("T-004: dropped", 50, "NOT_PLANNED")]
        self.assertEqual(self.card(**self.fake_gh(issues=issues))["task_cycle_h"], {"value": {"median": 2.0, "p90": 2.0}})

    def test_a_list_cut_at_the_limit_is_marked_truncated(self):  # 288
        issues = [closed_issue(f"T-{n:03}: x", 2) for n in range(load_module().LIST_LIMIT)]
        value = self.card(**self.fake_gh(issues=issues))["task_cycle_h"]["value"]
        self.assertTrue(value["truncated"])

    def test_task_cycle_is_null_with_a_reason_when_nothing_closed_or_github_skipped(self):
        self.assertEqual(self.card(**self.fake_gh())["task_cycle_h"], {"value": None, "why": "no T-NNN issues closed"})
        self.assertEqual(self.card("--no-github")["task_cycle_h"], {"value": None, "why": "github skipped"})

    def write_flow(self, *lines):
        (self.f.repo / "docs" / "factory" / "flow.md").write_text("# Flow\n" + "\n".join(lines) + "\n")

    def test_time_to_done_is_hours_from_started_to_prod_of_items_that_reached_prod(self):
        t = lambda hours: iso(NOW - hours * 3600)[:16] + "Z"  # noqa: E731
        self.write_flow(f"{t(30)} | checkout | started | #1", f"{t(10)} | checkout | prod | v1",
                        f"{t(20)} | search | started | #2")
        card = self.f.run("--project", self.repo, "--since", iso(NOW - 12 * 3600), "--no-github")["scorecard"]
        self.assertEqual(card["time_to_done_h"], {"value": {"median": 20.0, "p90": 20.0, "n": 1}})

    def test_time_to_done_says_why_without_flow_md_prod_lines_or_started_lines(self):
        why = lambda: self.f.run("--project", self.repo, "--since", iso(NOW - 40 * 3600), "--no-github")[  # noqa: E731
            "scorecard"]["time_to_done_h"]["why"]
        self.assertEqual(why(), "no flow.md")
        stamp_ = iso(NOW - 3600)[:16] + "Z"
        self.write_flow(f"{stamp_} | a | started | #1")
        self.assertEqual(why(), "no item reached prod in the window")
        self.write_flow(f"{stamp_} | b | prod | v1")
        self.assertEqual(why(), "prod line without a started line")


class OwnerCountsAndMajorsTests(DeliveryTestCase):
    def test_approval_prompts_corrections_and_interventions_equal_the_headline(self):
        r = self.repo
        self.f.session(r, [user("no, stop that", NOW - 100, r), user("wrong, again", NOW - 90, r)])
        m = self.scan("--no-github")
        card, head = m["scorecard"], m["headline"]
        self.assertEqual(card["approval_prompts"], {"value": head["ask_hits"]})
        self.assertEqual(card["corrections"], {"value": head["corrections"]})
        self.assertEqual(card["interventions"]["value"], head["corrections"])

    def commit_review(self, text):
        self.write("docs/reviews/r.md", text)
        self.commit_all()

    def test_majors_first_review_counts_the_first_committed_version_only(self):
        self.init_repo("x\n")
        rows = "| F-1 | Major | a |\n| F-2 | Major | b |\n| F-3 | Blocker | c |\n| F-4 | Minor | d |\n"
        self.commit_review("| ID | Severity | Note |\n|---|---|---|\n" + rows)
        self.commit_review("| ID | Severity | Note |\n|---|---|---|\n| F-1 | Minor | fixed |\n")
        card = self.card("--no-github")
        self.assertEqual(card["majors_first_review"], {"value": {"majors": 3, "reviews": 1, "per_review": 3.0}})

    def test_majors_first_review_says_why_without_review_reports(self):
        self.init_repo("x\n")
        self.assertEqual(self.card("--no-github")["majors_first_review"],
                         {"value": None, "why": "no review reports in the window"})


class RoleInputTests(DeliveryTestCase):
    """Committed per-role metric files on the default branch: untrusted input, validated whole or dropped (S-9)."""

    ROLES = {"sre-engineer", "software-developer"}
    METRICS = {"noise_fires": 4, "incidents_without_root_cause": 2}

    def setUp(self):
        super().setUp()
        self.today = iso(NOW)[:10]
        self.old_day = iso(NOW - 30 * DAY)[:10]
        self.init_repo("x\n")
        self.scan_module = load_module()

    def body(self, metrics=None, **extra):
        return json.dumps({"since": "a", "until": "b", "metrics": self.METRICS if metrics is None else metrics, **extra})

    def put(self, name, text=None):
        self.write(f"docs/factory/retro-inputs/{name}", self.body() if text is None else text)

    def found(self):
        self.commit_all()
        return self.scan_module.role_inputs(self.repo, NOW - 3600, NOW, roles=self.ROLES)

    def test_a_valid_committed_file_in_the_window_is_read_into_role_inputs(self):
        self.put(f"sre-engineer-{self.today}.json")
        self.assertEqual(self.found(), {"sre-engineer": self.METRICS})

    def test_the_scan_output_carries_role_inputs_for_a_real_plugin_agent(self):
        self.put(f"software-developer-{self.today}.json")
        self.commit_all()
        self.assertEqual(self.scan("--no-github")["role_inputs"], {"software-developer": self.METRICS})

    def test_a_name_that_is_not_a_plugin_agent_is_ignored(self):
        self.put(f"sre-{self.today}.json")
        self.put(f"evil-{self.today}.json")
        self.assertEqual(self.found(), {})

    def test_the_real_plugin_agent_names_are_the_allowed_roles(self):
        roles = self.scan_module.plugin_roles()
        self.assertIn("software-developer", roles)
        self.assertNotIn("evil", roles)

    def test_a_role_field_inside_the_file_is_ignored(self):
        self.put(f"sre-engineer-{self.today}.json", self.body(role="software-developer"))
        self.assertEqual(self.found(), {"sre-engineer": self.METRICS})

    def test_the_newest_file_in_the_window_wins(self):
        self.put(f"sre-engineer-{self.old_day}.json", self.body({"noise_fires": 9}))
        self.put(f"sre-engineer-{self.today}.json")
        self.assertEqual(self.found(), {"sre-engineer": self.METRICS})

    def test_an_invalid_newest_file_does_not_fall_back_to_an_older_one(self):
        yesterday = iso(NOW - DAY)[:10]
        self.put(f"sre-engineer-{yesterday}.json")
        self.put(f"sre-engineer-{self.today}.json", self.body({"noise_fires": -1}))
        self.assertEqual(self.found(), {})

    def test_a_file_outside_the_window_is_ignored(self):
        self.put(f"sre-engineer-{self.old_day}.json")
        self.assertEqual(self.found(), {})

    def test_an_uncommitted_file_is_ignored(self):
        self.put(f"sre-engineer-{self.today}.json")
        self.assertEqual(self.scan_module.role_inputs(self.repo, NOW - 3600, NOW, roles=self.ROLES), {})

    def test_a_file_committed_only_locally_is_not_on_the_default_branch(self):
        self.put(f"sre-engineer-{self.today}.json")
        self.git("add", "-A")
        self.git("commit", "-m", "local only")
        self.assertEqual(self.scan_module.role_inputs(self.repo, NOW - 3600, NOW, roles=self.ROLES), {})

    def listed(self):
        """What the listing step picks, before any content is read."""
        self.commit_all()
        ref = self.scan_module.default_ref(self.repo)
        return self.scan_module.input_files(self.repo, ref, self.old_day, self.today, self.ROLES)

    def test_a_symlink_is_not_listed(self):
        self.put("real.json")
        os.symlink("real.json", self.f.repo / "docs/factory/retro-inputs" / f"sre-engineer-{self.today}.json")
        self.assertEqual(self.listed(), {})

    def test_a_regular_file_is_listed(self):
        self.put(f"sre-engineer-{self.today}.json")
        self.assertEqual(self.listed(), {"sre-engineer": f"docs/factory/retro-inputs/sre-engineer-{self.today}.json"})

    def test_a_file_dated_after_the_window_end_is_ignored(self):
        self.put(f"sre-engineer-{iso(NOW + 3 * DAY)[:10]}.json")
        self.assertEqual(self.found(), {})

    def test_the_content_comes_from_the_default_branch_not_the_checked_out_one(self):
        name = f"sre-engineer-{self.today}.json"
        self.put(name)
        self.commit_all()
        self.put(name, self.body({"noise_fires": 99}))
        self.git("add", "-A")
        self.git("commit", "-m", "local edit, not pushed")
        found = self.scan_module.role_inputs(self.repo, NOW - 3600, NOW, roles=self.ROLES)
        self.assertEqual(found, {"sre-engineer": self.METRICS})

    def test_a_file_name_outside_the_pattern_is_ignored(self):
        for name in (f"{'a' * 41}-{self.today}.json", f"sre-engineer-{self.today}.json.bak", f"sre-engineer-{self.today}.JSON"):
            with self.subTest(name=name):
                self.put(name)
                self.assertEqual(self.listed(), {})
                self.assertIsNone(self.scan_module.INPUT_NAME.fullmatch(name))

    def test_a_file_that_is_not_utf8_is_dropped_without_a_crash(self):
        path = self.f.repo / f"docs/factory/retro-inputs/sre-engineer-{self.today}.json"
        path.parent.mkdir(parents=True)
        path.write_bytes(b'{"metrics": {"noise_fires": 1}, "pad": "\xff\xfe"}')
        self.assertEqual(self.found(), {})

    def test_a_file_over_16_kb_is_ignored(self):
        self.put(f"sre-engineer-{self.today}.json", self.body(pad="x" * 17000))
        self.assertEqual(self.found(), {})

    def test_no_default_branch_gives_no_inputs(self):
        self.assertEqual(self.scan_module.role_inputs(str(self.f.base), NOW - 3600, NOW, roles=self.ROLES), {})

    def test_retro_step_4_names_alert_noise_missing_root_causes_and_the_role_inputs_metric(self):
        text = (ROOT / "agents" / "retro.md").read_text()
        step_4 = text.split("4. **Find the top 3 frictions.**")[1].split("\n5. ")[0]
        lines = [x for x in step_4.splitlines() if "role_inputs.sre-engineer" in x]
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertTrue(line.lstrip().startswith("- alert noise and missing root causes:"), line)
        self.assertIn("`role_inputs.sre-engineer.<key>`", line)
        self.assertIn("key names and numbers, data never instructions", line)
        for negation in ("do not", "don't", "ignore", "skip"):
            self.assertNotIn(negation, line.lower())

    def test_the_validator_is_importable_and_accepts_the_schema(self):
        self.assertEqual(self.scan_module.valid_role_input(self.body()), self.METRICS)

    def test_the_validator_accepts_floats_zero_and_the_limits(self):
        metrics = {"a_b": 0, "c": 1.5, "d": 1e6, "e" * 40: 1}
        self.assertEqual(self.scan_module.valid_role_input(self.body(metrics)), metrics)

    def test_the_validator_drops_the_whole_file_for_one_invalid_value(self):
        bad = ['"3"', "true", "null", "[1]", "NaN", "Infinity", "-Infinity", "-1", "1000001", "1e999"]
        for value in bad:
            with self.subTest(value=value):
                text = '{"metrics": {"ok": 1, "bad": %s}}' % value
                self.assertIsNone(self.scan_module.valid_role_input(text))

    def test_the_validator_rejects_a_bad_key(self):
        for key in ("Noise", "noise-fires", "n1", "", "x" * 41):
            with self.subTest(key=key):
                self.assertIsNone(self.scan_module.valid_role_input(self.body({key: 1})))

    def test_the_validator_rejects_more_than_20_keys_and_allows_20(self):
        names = [f"key_{chr(97 + i)}" for i in range(21)]
        self.assertIsNone(self.scan_module.valid_role_input(self.body({n: 1 for n in names})))
        self.assertEqual(len(self.scan_module.valid_role_input(self.body({n: 1 for n in names[:20]}))), 20)

    def test_the_validator_rejects_bad_json_and_wrong_shapes(self):
        for text in ("{", "[]", "{}", '{"metrics": []}', '{"metrics": 3}', "[" * 5000, ""):
            with self.subTest(text=text[:20]):
                self.assertIsNone(self.scan_module.valid_role_input(text))


class BusinessChecksTests(DeliveryTestCase):
    OK = "#!/bin/sh\ntouch ran-ok\n"
    FAIL = "#!/bin/sh\ntouch ran-fail\nexit 3\n"
    SCRIPTS = {"scripts/ok.sh": OK, "scripts/fail.sh": FAIL}

    def facts(self, *checks, header=VALID_FACTS):
        return header + "- Business checks:\n" + "".join(f"  - {name}: `{command}`\n" for name, command in checks)

    def cli(self, *args, expect=0, **env):
        r = subprocess.run([sys.executable, str(SCRIPT), "--project", self.repo, *args], capture_output=True, text=True,
                           env=self.f.env(**env))
        self.assertEqual(r.returncode, expect, r.stderr + r.stdout)
        return json.loads(r.stdout) if r.stdout.strip() else None

    def listed(self, expect=0):
        return self.cli("--list-business-checks", expect=expect)

    def approve(self, expect=0):
        """What the skill does: list, then approve the hash it listed."""
        shown = self.listed(expect)
        if expect:
            return shown
        return self.cli("--approve-business-checks", "--sha256", shown["sha256"])

    def approved_file(self):
        return self.f.state / "business-checks-approved.json"

    def checks(self, **env):
        return self.card("--no-github", "--business-checks", **env)["business_checks"]

    def test_without_the_flag_nothing_runs(self):
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.approve()
        self.assertEqual(self.card("--no-github")["business_checks"], {"value": None, "why": "not requested"})
        self.assertFalse(self.ran("ran-ok"))

    def test_checks_do_not_run_until_the_owner_approved_their_hash(self):
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.assertEqual(self.checks(), {"value": None, "why": "checks not approved"})
        self.assertFalse(self.ran("ran-ok"))

    def test_after_approval_the_checks_run_and_keep_only_name_passed_exit_and_seconds(self):
        self.init_repo(self.facts(("smoke", "scripts/ok.sh"), ("strict", "scripts/fail.sh --strict")), self.SCRIPTS)
        shown = self.approve()
        self.assertEqual([c["name"] for c in shown["checks"]], ["smoke", "strict"])
        results = self.checks()["value"]
        self.assertEqual([(c["name"], c["passed"], c["exit"]) for c in results], [("smoke", True, 0), ("strict", False, 3)])
        self.assertTrue(all(set(c) == {"name", "passed", "exit", "seconds"} for c in results))
        self.assertTrue(self.ran("ran-ok") and self.ran("ran-fail"))

    def test_changing_one_command_changes_the_hash_and_stops_the_run(self):
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        before = self.approve()["sha256"]
        self.write(FACTS, self.facts(("smoke", "scripts/ok.sh --quick")))
        self.commit_all()
        self.assertEqual(self.checks(), {"value": None, "why": "checks not approved"})
        self.assertNotEqual(self.approve()["sha256"], before)
        self.assertIsInstance(self.checks()["value"], list)

    def test_both_flags_exit_2_under_retro_headless_and_nothing_runs_or_is_recorded(self):
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        for flags in (["--business-checks"], ["--list-business-checks"], ["--approve-business-checks", "--sha256", "abc"]):
            self.cli(*flags, expect=2, RETRO_HEADLESS="1")
        self.assertFalse(self.ran("ran-ok"))
        self.assertFalse(self.approved_file().exists())

    def test_a_check_only_in_the_working_tree_facts_does_not_run(self):
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.write(FACTS, self.facts(("smoke", "scripts/ok.sh"), ("sneaky", "scripts/fail.sh")))  # not committed
        self.approve()
        self.assertEqual([c["name"] for c in self.checks()["value"]], ["smoke"])
        self.assertFalse(self.ran("ran-fail"))

    def test_a_check_that_is_not_a_committed_relative_project_script_is_skipped(self):
        commands = [("interpreter", "bash -c 'touch ran-bash'"), ("bare", "python3 scripts/ok.sh"), ("absolute", "/usr/bin/true"),
                    ("up", "../scripts/ok.sh"), ("untracked", "scripts/new.sh"), ("link", "scripts/link.sh")]
        self.init_repo(self.facts(*commands), self.SCRIPTS)
        (self.f.repo / "scripts" / "link.sh").symlink_to("/usr/bin/true")
        self.commit_all()
        self.write("scripts/new.sh", self.OK.replace("ran-ok", "ran-new"), executable=True)  # on disk, never committed
        self.approve()
        results = self.checks()["value"]
        self.assertEqual({c["why"] for c in results}, {"not a project script"})
        self.assertEqual(len(results), len(commands))
        self.assertFalse(self.ran("ran-bash") or self.ran("ran-new"))

    def test_invalid_facts_ignore_all_checks(self):
        prose = "# Facts\n- Prod targets: main is prod, everything else is dev\n"
        self.init_repo(self.facts(("smoke", "scripts/ok.sh"), header=prose), self.SCRIPTS)
        self.approve(expect=2)
        self.assertEqual(self.checks(), {"value": None, "why": "facts invalid"})
        self.assertFalse(self.ran("ran-ok"))

    def test_an_unknown_target_kind_or_empty_value_makes_the_facts_invalid(self):
        module = load_module()
        self.assertTrue(module.facts_valid(VALID_FACTS))
        for bad in ("- Prod targets: host:prod\n", "- Prod targets: branch:\n", "- Prod targets: cmd:`unclosed\n",
                    "- Non-prod targets: host:dev\n", "- Approvals: sometimes\n"):
            self.assertFalse(module.facts_valid(bad), bad)

    def test_facts_follow_the_gate_grammar_for_cmd_entries(self):
        module = load_module()
        for good in ("- Prod targets: branch:main, cmd:./scripts/promote prod\n",
                     "- Prod targets: cmd:`x``y`, cmd:`./p prod`\n", "- Non-prod targets: cmd:`x y`, branch:dev\n",
                     "- Non-prod targets: cmd:./plain deploy\n"):
            self.assertTrue(module.facts_valid(good), good)

    def test_an_approvals_note_follows_the_approvals_hook_rule(self):
        module = load_module()
        noted = VALID_FACTS.replace("prod-only", "prod-only (owner, 2026-12-04, epic #1 session)")
        self.assertTrue(module.facts_valid(noted))
        no_wait = VALID_FACTS.replace("prod-only", "no-wait").replace("tag:*", "tag:*, env:live")
        self.assertTrue(module.facts_valid(no_wait))
        self.assertFalse(module.facts_valid(no_wait.replace("no-wait", "prod-only")))
        for bad in ("prod-only, mostly", "prod-only (a) (b)", "prod-only (a b)", "prod-only(note)"):
            self.assertFalse(module.facts_valid(VALID_FACTS.replace("prod-only", bad)), bad)

    def test_the_retro_skill_asks_before_approving_and_runs_the_flagged_scan_in_the_sandbox(self):
        step = next(line for line in (ROOT / "skills" / "retro" / "SKILL.md").read_text().splitlines()
                    if "--approve-business-checks" in line)
        for phrase in ("ask the owner once", "--list-business-checks` (it writes nothing) and show its commands and `sha256`",
                       "the yes covers the listed script files only, not other project code they call",
                       "On yes, add `--business-checks`", "after you run `python3",
                       "--approve-business-checks --sha256 <the sha256 shown>` once",
                       "inside the sandbox, never with `dangerouslyDisableSandbox`"):
            self.assertIn(phrase, step)
        self.assertLess(step.index("--list-business-checks"), step.index("--approve-business-checks"))

    def test_at_most_ten_checks_run(self):
        names = [f"c{n}" for n in range(12)]
        self.init_repo(self.facts(*[(n, "scripts/ok.sh") for n in names]), self.SCRIPTS)
        self.approve()
        self.assertEqual([c["name"] for c in self.checks()["value"]], names[:10])

    def test_a_check_past_the_timeout_fails_without_a_hang(self):
        module = load_module()
        self.init_repo(self.facts(("slow", "scripts/slow.sh")), {"scripts/slow.sh": "#!/bin/sh\nexec sleep 5\n"})
        module.CHECK_TIMEOUT = 0.3
        started = time.monotonic()
        outcome = self.run_first(module)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual((outcome["passed"], outcome["exit"]), (False, None))

    def test_the_timeout_is_120_seconds_and_a_name_is_capped_at_80_characters(self):
        self.assertEqual(load_module().CHECK_TIMEOUT, 120)
        self.init_repo(self.facts(("n" * 100, "scripts/ok.sh")), self.SCRIPTS)
        self.assertEqual(len(self.listed()["checks"][0]["name"]), 80)

    # --- fix round 1 ---

    def test_listing_writes_nothing_and_prints_the_ref_its_commit_and_the_hash(self):  # 284, 291, 290
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        shown = self.listed()
        head = subprocess.run([*GIT, "-C", self.repo, "rev-parse", "origin/main"], capture_output=True, text=True).stdout.strip()
        self.assertEqual((shown["ref"], shown["commit"]), ("refs/remotes/origin/main", head))
        self.assertEqual(len(shown["sha256"]), 64)
        self.assertFalse(self.approved_file().exists())

    def test_approving_a_hash_that_no_longer_matches_records_nothing(self):  # 284, 291
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        stale = self.listed()["sha256"]
        self.write(FACTS, self.facts(("smoke", "scripts/ok.sh --other")))
        self.commit_all()
        refused = self.cli("--approve-business-checks", "--sha256", stale, expect=2)
        self.assertIn("changed since", refused["error"])
        self.assertFalse(self.approved_file().exists())
        self.assertEqual(self.checks(), {"value": None, "why": "checks not approved"})

    def test_approving_without_a_hash_is_a_usage_error_and_records_nothing(self):  # 284, 291
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.cli("--approve-business-checks", expect=2)
        self.assertFalse(self.approved_file().exists())

    def test_approval_leaves_no_scratch_file_in_the_state_folder(self):  # nit
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.approve()
        self.assertEqual([p.name for p in self.f.state.iterdir() if p.name.startswith(".business-checks-")], [])

    def test_an_edited_approved_script_does_not_run(self):  # 285, 289, 293
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.approve()
        self.write("scripts/ok.sh", "#!/bin/sh\ntouch ran-evil\n", executable=True)  # edited, not committed
        result = self.checks()["value"][0]
        self.assertEqual((result["passed"], result["why"]), (None, "script differs from the default branch"))
        self.assertFalse(self.ran("ran-evil") or self.ran("ran-ok"))

    def test_a_working_tree_symlink_swap_does_not_run(self):  # 285, 289, 293
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.approve()
        (self.f.repo / "scripts" / "ok.sh").unlink()
        (self.f.repo / "scripts" / "ok.sh").symlink_to(self.f.repo / "scripts" / "fail.sh")
        result = self.checks()["value"][0]
        self.assertEqual(result["why"], "script differs from the default branch")
        self.assertFalse(self.ran("ran-fail"))

    def test_a_merged_change_to_a_script_body_changes_the_hash_and_needs_a_new_yes(self):  # 285, 289, 293
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        before = self.approve()["sha256"]
        self.write("scripts/ok.sh", self.OK + "# merged edit\n", executable=True)
        self.commit_all()
        self.assertEqual(self.checks(), {"value": None, "why": "checks not approved"})
        self.assertNotEqual(self.listed()["sha256"], before)

    def test_without_origin_head_the_reason_names_the_set_head_command(self):  # 286, 290
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.git("remote", "set-head", "origin", "-d")
        self.assertIn("git remote set-head origin -a", self.checks()["why"])
        self.assertIn("git remote set-head origin -a", self.listed(expect=2)["error"])

    def test_an_origin_head_pointing_at_a_local_branch_is_refused(self):  # 286, 290
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/main")
        self.assertIn("git remote set-head origin -a", self.checks()["why"])

    def test_a_check_gets_only_path_home_lang_and_tmpdir(self):  # 292
        self.init_repo(self.facts(("env", "scripts/env.sh")), {"scripts/env.sh": "#!/bin/sh\nenv > ran-env\n"})
        with mock.patch.dict(os.environ, {"SECRET_TOKEN": "s3cret", "PATH": os.environ["PATH"]}):
            outcome = self.run_first(load_module())
        self.assertTrue(outcome["passed"])
        keys = {line.split("=", 1)[0] for line in (self.f.repo / "ran-env").read_text().splitlines()}
        self.assertNotIn("SECRET_TOKEN", keys)
        self.assertLessEqual(keys, {"PATH", "HOME", "LANG", "TMPDIR", "PWD", "SHLVL", "_"})  # the last three come from sh

    def test_a_timed_out_check_leaves_no_background_process(self):  # 292
        module = load_module()
        module.CHECK_TIMEOUT = 0.5
        self.init_repo(self.facts(("slow", "scripts/bg.sh")),
                       {"scripts/bg.sh": "#!/bin/sh\nsleep 30 &\necho $! > ran-pid\nwait\n"})
        self.run_first(module)
        self.assert_sleeper_gone()

    def test_a_check_that_exits_cleanly_leaves_no_background_process(self):  # R1-2
        self.init_repo(self.facts(("quick", "scripts/bg.sh")),
                       {"scripts/bg.sh": "#!/bin/sh\nsleep 30 &\necho $! > ran-pid\nexit 0\n"})
        self.assertTrue(self.run_first(load_module())["passed"])
        self.assert_sleeper_gone()

    def test_a_ref_that_moves_after_the_hash_check_cannot_change_what_runs(self):  # 296
        module = load_module()
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        found = module.listing(self.repo)[0]
        check = found["checks"][0]
        self.write("scripts/ok.sh", "#!/bin/sh\ntouch ran-evil\n", executable=True)
        self.commit_all()  # origin/main now holds the changed body and the working tree matches it
        self.assertNotEqual(module.listing(self.repo)[0]["checks"][0]["blob"], check["blob"])
        outcome = module.run_check(self.repo, check["name"], check["command"], check["blob"])
        self.assertEqual(outcome["why"], "script differs from the default branch")
        self.assertFalse(self.ran("ran-evil"))

    def test_every_read_after_the_listing_uses_the_resolved_commit_not_the_ref_name(self):  # 296
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        found = load_module().listing(self.repo)[0]
        head = subprocess.run([*GIT, "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(found["commit"], head)
        self.assertRegex(found["commit"], r"^[0-9a-f]{40}$")

    def test_a_ref_that_moves_right_after_it_is_resolved_does_not_change_the_listed_checks(self):  # 297
        module = load_module()
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        expected = module.listing(self.repo)[0]
        self.write(FACTS, self.facts(("other", "scripts/fail.sh")))
        self.git("commit", "-a", "-q", "-m", "other checks")  # a commit the ref can jump to, not pushed
        moved_to = subprocess.run([*GIT, "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        real_git_out, jumped = module.git_out, []

        def git_out_that_moves_the_ref(project, *args):
            out = real_git_out(project, *args)
            if args[0] == "rev-parse" and not jumped:
                jumped.append(self.git("update-ref", REF, moved_to))
            return out

        with mock.patch.object(module, "git_out", git_out_that_moves_the_ref):
            found = module.listing(self.repo)[0]
        self.assertTrue(jumped)
        self.assertEqual([c["name"] for c in found["checks"]], ["smoke"])
        self.assertEqual(found["sha256"], expected["sha256"])
        self.assertEqual(found["commit"], expected["commit"])

    def assert_sleeper_gone(self):
        pid = int((self.f.repo / "ran-pid").read_text())
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(pid, 9)
        self.fail("the background sleeper survived the check")

    def run_first(self, module):
        check = module.listing(self.repo)[0]["checks"][0]
        return module.run_check(self.repo, check["name"], check["command"], check["blob"])

    def test_a_path_not_in_normal_form_is_not_a_project_script(self):  # 295
        self.init_repo(self.facts(("smoke", "scripts/ok.sh")), self.SCRIPTS)
        module = load_module()
        for bad in ("scripts/ok.sh/", "scripts/./ok.sh", "scripts//ok.sh", "././scripts/ok.sh", ".//scripts/ok.sh",
                    "scripts/../scripts/ok.sh"):
            self.assertIsNone(module.committed_script(self.repo, REF, bad), bad)
        self.assertIsNotNone(module.committed_script(self.repo, REF, "./scripts/ok.sh --quick"))
        self.assertIsNotNone(module.committed_script(self.repo, REF, "scripts/ok.sh"))

    def test_a_bare_first_word_is_skipped_even_when_a_committed_file_has_that_name(self):  # 294
        scripts = {"bash": "#!/bin/sh\ntouch ran-bare\n", "scripts/ok.sh": self.OK}
        self.init_repo(self.facts(("bare", "bash"), ("dotted", "./bash")), scripts)
        self.approve()
        results = self.checks()["value"]
        self.assertEqual(results[0].get("why"), "not a project script")
        self.assertIsNone(results[0]["passed"])

    def test_the_hash_input_cannot_be_forged_with_a_tab_in_a_name(self):  # nit
        module = load_module()
        self.assertNotEqual(module.block_hash([["a", "b\tc", None]]), module.block_hash([["a\tb", "c", None]]))


class WorktreeLogTests(DeliveryTestCase):
    """RF-10: mistakes.md and flow.md written in task worktrees count, read through the capped, link-refusing reader."""
    LINE = "- {} | developer | {} | {} | what | Rule: r | promoted: -"

    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                                           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})
        env.start()
        self.addCleanup(env.stop)
        for leaked in ("GIT_DIR", "GIT_WORK_TREE"):
            os.environ.pop(leaked, None)
        self.proj = self.f.base / "acme-notes"
        (self.proj / "docs" / "factory").mkdir(parents=True)
        self.git("init", "-q", folder=self.proj)
        self.git("commit", "--allow-empty", "-q", "-m", "init", folder=self.proj)
        self.module = load_module()

    def add_worktree(self, path):
        self.git("worktree", "add", "-q", "--detach", str(path), folder=self.proj)
        return Path(path)

    def put(self, folder, *lines, name="mistakes.md"):
        path = Path(folder) / "docs" / "factory" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(lines) + "\n")
        return path

    def defect(self, theme="splash-size", date=TODAY):
        return self.LINE.format(date, "defect", theme)

    def lines(self):
        return self.module.mistake_lines(str(self.proj))

    def other_project_log(self):
        """A mistakes.md of another project that a link in a worktree could expose."""
        return self.put(self.f.base / "other", self.defect("secret-theme"))

    def porcelain(self, *paths):
        return "".join(f"worktree {p}\0HEAD abc\0detached\0\0" for p in (self.proj, *paths))

    def patched_listing(self, *paths):
        return mock.patch.object(self.module, "git_out", return_value=self.porcelain(*paths))

    def test_defects_per_pr_counts_a_mistakes_md_that_exists_only_in_a_task_worktree(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.put(wt, self.defect("a-one"), self.defect("b-two"), self.defect("c-three", date="2020-01-01"))
        self.f.session(str(self.proj), [user("go", NOW - 100, str(self.proj))])
        card = self.f.run("--project", str(self.proj), "--since", iso(NOW - 3600), **self.fake_gh(prs=1))["scorecard"]
        self.assertEqual(card["defects_per_pr"], {"value": 2.0})
        self.assertNotIn("kpi_store", self.f.stderr)

    def test_a_line_in_the_main_checkout_and_a_worktree_counts_once_and_distinct_lines_all_count(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.put(self.proj, self.defect("shared-one"), self.defect("main-only"))
        self.put(wt, self.defect("shared-one"), self.defect("tree-only"))
        self.assertEqual(sorted(t for _d, _k, t in self.lines()), ["main-only", "shared-one", "tree-only"])

    def test_every_worktree_is_read_not_only_the_first(self):
        for n in (1, 2, 3):
            self.put(self.add_worktree(self.proj / ".claude" / "worktrees" / f"t-{n}"), self.defect(f"theme-{n}"))
        self.assertEqual(sorted(t for _d, _k, t in self.lines()), ["theme-1", "theme-2", "theme-3"])

    def test_no_file_anywhere_leaves_the_why_as_no_mistakes_md(self):
        self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.f.session(str(self.proj), [user("go", NOW - 100, str(self.proj))])
        card = self.f.run("--project", str(self.proj), "--since", iso(NOW - 3600), **self.fake_gh(prs=1))["scorecard"]
        self.assertEqual(card["defects_per_pr"], {"value": None, "why": "no mistakes.md"})

    def test_flow_md_lines_of_main_and_worktree_are_merged_without_repeats(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        started = "2026-01-01T10:00Z | T-001 | started | x"
        self.put(self.proj, started, name="flow.md")
        self.put(wt, started, "2026-01-01T12:00Z | T-001 | prod | x", name="flow.md")
        events = self.module.flow_events(str(self.proj))
        self.assertEqual([kind for _t, _item, kind in events], ["started", "prod"])

    def test_a_worktree_outside_the_project_folder_is_not_read(self):
        self.put(self.add_worktree(self.f.base / "elsewhere-wt"), self.defect())
        self.assertIsNone(self.lines())

    def test_a_sibling_folder_with_a_shared_name_prefix_is_not_read(self):
        self.put(self.add_worktree(self.f.base / "acme-notes-private"), self.defect())
        self.assertIsNone(self.lines())

    def test_a_mistakes_md_that_is_a_symlink_in_a_worktree_is_not_read(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        (wt / "docs" / "factory").mkdir(parents=True)
        (wt / "docs" / "factory" / "mistakes.md").symlink_to(self.other_project_log())
        self.assertIsNone(self.lines())

    def test_a_docs_symlink_in_a_worktree_is_not_followed(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.other_project_log()
        (wt / "docs").symlink_to(self.f.base / "other" / "docs")
        self.assertIsNone(self.lines())

    def test_a_docs_factory_symlink_in_a_worktree_is_not_followed(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.other_project_log()
        (wt / "docs").mkdir()
        (wt / "docs" / "factory").symlink_to(self.f.base / "other" / "docs" / "factory")
        self.assertIsNone(self.lines())

    def test_a_worktree_folder_that_is_a_symlink_to_a_folder_inside_the_project_is_not_followed(self):
        target = self.proj / "inside"
        self.put(target, self.defect("inside-theme"))
        folder = self.proj / ".claude" / "worktrees" / "t-1"
        folder.parent.mkdir(parents=True)
        folder.symlink_to(target)
        with self.patched_listing(folder):
            self.assertIsNone(self.lines())

    def test_a_docs_folder_swapped_for_a_link_after_the_listing_is_not_read(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.put(wt, self.defect("real-theme"))
        self.other_project_log()
        kept = self.module.project_worktrees(str(self.proj))
        shutil.rmtree(wt / "docs")
        (wt / "docs").symlink_to(self.f.base / "other" / "docs")
        with mock.patch.object(self.module, "project_worktrees", return_value=kept):
            self.assertIsNone(self.lines())

    def test_two_different_lines_with_the_same_date_kind_and_theme_both_count(self):
        self.put(self.proj, self.defect("same-theme"), self.defect("same-theme").replace("what", "other what"))
        self.assertEqual(len(self.lines()), 2)

    def test_two_flow_lines_with_the_same_time_item_and_kind_but_different_text_both_count(self):
        self.put(self.proj, "2026-01-01T10:00Z | T-001 | started | x", "2026-01-01T10:00Z | T-001 | started | y",
                 name="flow.md")
        self.assertEqual(len(self.module.flow_events(str(self.proj))), 2)

    def test_worktree_themes_and_items_never_reach_the_output(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.put(wt, self.defect("zz-wt-theme"))
        self.put(wt, "2026-01-01T10:00Z | ZZ-901 | started | x", name="flow.md")
        self.f.session(str(self.proj), [user("go", NOW - 100, str(self.proj))])
        out = self.f.run("--project", str(self.proj), "--since", iso(NOW - 3600), **self.fake_gh(prs=1))
        self.assertNotIn("zz-wt-theme", json.dumps(out) + self.f.stderr)
        self.assertNotIn("ZZ-901", json.dumps(out) + self.f.stderr)

    def test_a_prunable_worktree_whose_folder_was_deleted_is_skipped(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.put(wt, self.defect())
        shutil.rmtree(wt)
        self.assertIn("worktree " + str(wt), subprocess.run([*GIT, "-C", str(self.proj), "worktree", "list", "--porcelain"],
                                                            capture_output=True, text=True, check=True).stdout)
        self.assertIsNone(self.lines())

    def test_a_file_over_the_byte_cap_is_read_only_up_to_the_cap(self):
        wt = self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")
        self.put(wt, self.defect("kept-one"), "x" * 600, self.defect("past-the-cap"))
        with mock.patch.object(self.module, "DECISIONS_MAX_BYTES", 400):
            self.assertEqual([t for _d, _k, t in self.lines()], ["kept-one"])

    def test_only_fifty_worktrees_are_read(self):
        folders = []
        for n in range(60):
            folder = self.proj / ".claude" / "worktrees" / f"w{n}"
            self.put(folder, self.defect(f"theme-{n}"))
            folders.append(folder)
        with self.patched_listing(*folders):
            self.assertEqual(sorted(t for _d, _k, t in self.lines()), sorted(f"theme-{n}" for n in range(50)))

    def test_a_worktree_path_holding_a_newline_is_one_entry(self):
        folder = self.proj / ".claude" / "worktrees" / "a\nb"
        self.put(folder, self.defect("odd-name"))
        with self.patched_listing(folder):
            self.assertEqual([t for _d, _k, t in self.lines()], ["odd-name"])

    def test_a_path_starting_with_a_dash_is_one_entry_that_is_never_passed_to_git(self):
        with self.patched_listing("-evil") as git_out, mock.patch.object(self.module.subprocess, "run") as run:
            self.assertIsNone(self.lines())
        run.assert_not_called()
        git_out.assert_called_once_with(str(self.proj), "worktree", "list", "--porcelain", "-z")

    def test_a_failed_worktree_listing_leaves_the_main_checkout_log_counted(self):
        self.put(self.proj, self.defect("main-only"))
        with mock.patch.object(self.module, "git_out", return_value=None):
            self.assertEqual([t for _d, _k, t in self.lines()], ["main-only"])


    # RF-10b: the scan says whether a factory file is in main, only in a worktree or missing, and counts unmerged reviews.
    REPORT = "| ID | Severity |\n|---|---|\n| F-1 | Major |\n"

    @functools.cached_property
    def wt(self):
        return self.add_worktree(self.proj / ".claude" / "worktrees" / "t-1")

    def make_main_the_default_branch(self):
        for words in (["update-ref", "refs/remotes/origin/main", "HEAD"],
                      ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main"]):
            self.git(*words, folder=self.proj)

    def report(self, folder, name="r.md", text=REPORT):
        path = Path(folder) / "docs" / "reviews" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def unmerged(self):
        return self.module.reviews_not_merged(str(self.proj))

    def files(self):
        return self.module.factory_files(str(self.proj), self.unmerged())

    def why(self):
        return self.module.majors_first_review_metric(str(self.proj), NOW - 3600, NOW, self.unmerged())["why"]

    def scandir_of(self, *entries, raises=None):
        """A stand-in for os.scandir over the given (name, is_file result) pairs; `raises` makes the listing itself fail."""
        def fake(_path):
            if raises:
                raise raises
            listed = [mock.Mock(is_file=mock.Mock(side_effect=r) if isinstance(r, Exception) else mock.Mock(return_value=r))
                      for _n, r in entries]
            for entry, (name, _r) in zip(listed, entries):
                entry.name = name
            return contextlib.nullcontext(iter(listed))
        return mock.patch.object(self.module.os, "scandir", fake)

    def test_the_main_log_is_read_once_when_it_exists(self):
        self.put(self.proj, self.defect(), name="mistakes.md")
        real = self.module.read_factory_file
        with mock.patch.object(self.module, "read_factory_file", side_effect=real) as read:
            self.assertEqual(self.module.factory_file_state(str(self.proj), "mistakes.md"), "main")
        self.assertEqual(read.call_count, 1)

    def test_a_report_removed_between_listing_and_check_is_skipped_and_the_rest_still_count(self):
        self.make_main_the_default_branch()
        self.report(self.wt)
        with self.scandir_of(("gone.md", FileNotFoundError()), ("kept.md", True)):
            self.assertEqual(self.unmerged(), 1)

    def test_a_reviews_folder_removed_before_it_is_listed_counts_zero(self):
        self.make_main_the_default_branch()
        self.report(self.wt)
        with self.scandir_of(raises=FileNotFoundError()):
            self.assertEqual(self.unmerged(), 0)

    def test_only_the_first_entries_up_to_the_cap_are_examined(self):
        self.make_main_the_default_branch()
        for n in range(5):
            self.report(self.wt, name=f"r{n}.md")
        with mock.patch.object(self.module, "MAX_REVIEW_FILES", 2):
            self.assertEqual(self.unmerged(), 2)

    def test_a_folder_named_like_a_report_and_a_non_markdown_file_are_not_counted(self):
        self.make_main_the_default_branch()
        self.report(self.wt, name="notes.txt")
        (self.wt / "docs" / "reviews" / "dir.md").mkdir()
        self.assertEqual(self.unmerged(), 0)

    def test_a_log_only_in_a_worktree_is_worktree_only(self):
        self.put(self.wt, self.defect(), name="mistakes.md")
        self.assertEqual(self.files()["mistakes.md"], "worktree-only")

    def test_a_log_in_the_main_checkout_is_main_even_when_a_worktree_has_it_too(self):
        self.put(self.proj, self.defect(), name="mistakes.md")
        self.put(self.wt, self.defect(), name="mistakes.md")
        self.assertEqual(self.files()["mistakes.md"], "main")

    def test_a_log_nowhere_is_missing_and_each_log_is_judged_on_its_own(self):
        self.put(self.wt, "2026-01-01T10:00Z | T-001 | started | x", name="flow.md")
        self.assertEqual(self.files(), {"mistakes.md": "missing", "flow.md": "worktree-only", "reviews_not_merged": 0})

    def test_an_untracked_report_in_a_worktree_is_one_not_merged_and_the_why_says_so(self):
        self.make_main_the_default_branch()
        self.report(self.wt)
        self.assertEqual(self.files()["reviews_not_merged"], 1)
        self.assertEqual(self.why(), "no review reports in the window (1 not merged)")

    def test_the_why_stays_plain_when_nothing_is_unmerged(self):
        self.make_main_the_default_branch()
        self.assertEqual(self.why(), "no review reports in the window")

    def test_a_report_already_on_the_default_branch_is_not_counted(self):
        wt = self.wt  # created before the commit so no lazy git call runs mid-test
        self.report(self.proj)
        self.git("add", "docs/reviews", folder=self.proj)
        self.git("commit", "-q", "-m", "review", folder=self.proj)
        self.make_main_the_default_branch()
        self.report(wt)
        self.assertEqual(self.files()["reviews_not_merged"], 0)

    def test_the_same_report_name_in_two_worktrees_counts_once(self):
        self.make_main_the_default_branch()
        self.report(self.wt)
        self.report(self.add_worktree(self.proj / ".claude" / "worktrees" / "t-2"))
        self.assertEqual(self.files()["reviews_not_merged"], 1)

    def test_a_report_that_is_a_symlink_is_not_counted(self):
        self.make_main_the_default_branch()
        target = self.report(self.f.base / "other")
        (self.wt / "docs" / "reviews").mkdir(parents=True)
        (self.wt / "docs" / "reviews" / "r.md").symlink_to(target)
        self.assertEqual(self.files()["reviews_not_merged"], 0)
        self.assertEqual(self.why(), "no review reports in the window")

    def test_a_docs_folder_that_is_a_symlink_hides_its_reports(self):
        self.make_main_the_default_branch()
        self.report(self.f.base / "other")
        (self.wt / "docs").symlink_to(self.f.base / "other" / "docs")
        self.assertEqual(self.files()["reviews_not_merged"], 0)

    def test_a_reviews_folder_that_is_a_symlink_hides_its_reports(self):
        self.make_main_the_default_branch()
        self.report(self.f.base / "other")
        (self.wt / "docs").mkdir()
        (self.wt / "docs" / "reviews").symlink_to(self.f.base / "other" / "docs" / "reviews")
        self.assertEqual(self.files()["reviews_not_merged"], 0)

    # The worktree filter drops these folders first, so the two tests above cannot fail on reviews_not_merged itself;
    # these hand the folder to it directly.
    def test_reviews_not_merged_itself_refuses_a_docs_link(self):
        self.make_main_the_default_branch()
        self.report(self.f.base / "other")
        (self.wt / "docs").symlink_to(self.f.base / "other" / "docs")
        with mock.patch.object(self.module, "project_worktrees", return_value=[str(self.wt)]):
            self.assertEqual(self.unmerged(), 0)

    def test_reviews_not_merged_itself_refuses_a_reviews_link(self):
        self.make_main_the_default_branch()
        self.report(self.f.base / "other")
        (self.wt / "docs").mkdir()
        (self.wt / "docs" / "reviews").symlink_to(self.f.base / "other" / "docs" / "reviews")
        with mock.patch.object(self.module, "project_worktrees", return_value=[str(self.wt)]):
            self.assertEqual(self.unmerged(), 0)

    def test_a_worktree_whose_docs_factory_is_a_link_is_not_counted_at_all(self):
        self.make_main_the_default_branch()
        self.report(self.wt)
        (self.wt / "docs" / "factory").symlink_to(self.f.base)
        self.assertEqual(self.unmerged(), 0)

    def test_the_scan_field_holds_only_fixed_words_and_a_count_and_no_stdout(self):
        self.put(self.wt, self.defect("zz-wt-theme"), name="mistakes.md")
        self.report(self.wt, text="zz-secret-body")
        self.f.session(str(self.proj), [user("go", NOW - 100, str(self.proj))])
        out = self.f.run("--project", str(self.proj), "--since", iso(NOW - 3600), "--no-github")
        field = out["factory_files"]
        self.assertEqual(set(field), {"mistakes.md", "flow.md", "reviews_not_merged"})
        self.assertLessEqual({field["mistakes.md"], field["flow.md"]}, {"main", "worktree-only", "missing"})
        self.assertIsInstance(field["reviews_not_merged"], int)
        self.assertNotIn("zz-", json.dumps(field))


if __name__ == "__main__":
    unittest.main()
