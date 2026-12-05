"""Tests for hooks/worktree_safety.py and the worktree rules of scripts/scratch-clean (T-C01)."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "plugin" / "scripts" / "scratch-clean"
sys.path.insert(0, str(ROOT / "plugin" / "hooks"))
import worktree_safety  # noqa: E402

DISCARD_SENTENCE = "pass `--discard-changes` only for a throwaway worktree you made in this run"
EXIT_REFUSED = 2
EXIT_KEPT = 3


def fixture_env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
    )
    return env


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, env=fixture_env(), check=True, capture_output=True, text=True)


def run_clean(*args, scratch):
    env = {k: v for k, v in os.environ.items() if k not in ("FACTORY_TMP", "TMPDIR")}
    env["FACTORY_TMP"] = str(scratch)
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, env=env)


class WorktreeFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.scratch = self.base / "scratch"
        self.scratch.mkdir()
        self.repo = self.base / "demo-shop"
        self.repo.mkdir()
        git("init", "-q", "-b", "main", cwd=self.repo)
        (self.repo / "app.txt").write_text("one\n")
        git("add", "app.txt", cwd=self.repo)
        git("commit", "-q", "-m", "first", cwd=self.repo)
        self.common = str(self.repo / ".git")

    def add_worktree(self, name, parent=None):
        path = (parent or self.scratch) / name
        git("worktree", "add", "-q", "--detach", str(path), "HEAD", cwd=self.repo)
        return path


class ScratchCleanWorktreeTests(WorktreeFixture):
    def test_modified_tracked_file_keeps_worktree(self):
        wt = self.add_worktree("t-014")
        (wt / "app.txt").write_text("changed\n")
        result = run_clean(wt, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT, result.stderr)
        self.assertIn(f"scratch-clean: kept {wt}, uncommitted changes", result.stdout)
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_untracked_file_keeps_worktree(self):
        wt = self.add_worktree("t-014")
        (wt / "notes.txt").write_text("keep me\n")
        result = run_clean(wt, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT, result.stderr)
        self.assertTrue((wt / "notes.txt").exists())

    def test_clean_worktree_is_removed(self):
        wt = self.add_worktree("t-014")
        result = run_clean(wt, scratch=self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(wt.exists())
        self.assertNotIn("t-014", git("worktree", "list", cwd=self.repo).stdout)

    def test_dirty_worktree_outside_scratch_is_refused_and_untouched(self):
        wt = self.add_worktree("t-014", parent=self.base)
        (wt / "app.txt").write_text("changed\n")
        result = run_clean(wt, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_REFUSED)
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_discard_changes_removes_dirty_worktree(self):
        wt = self.add_worktree("t-014")
        (wt / "app.txt").write_text("changed\n")
        (wt / "notes.txt").write_text("gone\n")
        result = run_clean("--discard-changes", wt, scratch=self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(wt.exists())

    def test_kept_worktree_does_not_stop_the_other_paths(self):
        dirty = self.add_worktree("t-014")
        (dirty / "notes.txt").write_text("keep\n")
        loose = self.scratch / "loose.txt"
        loose.write_text("x")
        result = run_clean(dirty, loose, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT)
        self.assertFalse(loose.exists())


class RemoveWorktreeTests(WorktreeFixture):
    def test_dirty_worktree_is_kept_without_the_flag(self):
        wt = self.add_worktree("t-014")
        (wt / "app.txt").write_text("changed\n")
        self.assertEqual(worktree_safety.remove_worktree(wt, self.common), (False, "uncommitted"))
        self.assertTrue(wt.exists())

    def test_clean_worktree_removal_runs_git_without_force(self):
        wt = self.add_worktree("t-014")
        calls = self.record_git_calls(lambda: worktree_safety.remove_worktree(wt, self.common))
        self.assertFalse(wt.exists())
        removal = [c for c in calls if "remove" in c][0]
        self.assertNotIn("--force", removal)

    def test_discard_changes_runs_git_with_force(self):
        wt = self.add_worktree("t-014")
        (wt / "app.txt").write_text("changed\n")
        calls = self.record_git_calls(lambda: worktree_safety.remove_worktree(wt, self.common, discard_changes=True))
        self.assertFalse(wt.exists())
        self.assertIn("--force", [c for c in calls if "remove" in c][0])

    def record_git_calls(self, action):
        recorded = []
        real_run = subprocess.run

        def spy(argv, **kwargs):
            recorded.append(list(argv))
            return real_run(argv, **kwargs)

        with mock.patch.object(worktree_safety.subprocess, "run", spy):
            action()
        return recorded


class HardenedRunnerTests(WorktreeFixture):
    def run_and_record(self):
        wt = self.add_worktree("t-014")
        recorded = []
        real_run = subprocess.run

        def spy(argv, **kwargs):
            recorded.append((list(argv), kwargs))
            return real_run(argv, **kwargs)

        poisoned = {"GIT_DIR": "/nonexistent", "GIT_WORK_TREE": "/nonexistent", "GIT_INDEX_FILE": "/nonexistent"}
        with mock.patch.dict(os.environ, poisoned), mock.patch.object(worktree_safety.subprocess, "run", spy):
            verdict = worktree_safety.worktree_dirty(wt)
        return verdict, recorded

    def test_every_call_carries_the_overrides_env_and_timeout(self):
        verdict, recorded = self.run_and_record()
        self.assertIsNone(verdict)
        self.assertTrue(recorded)
        for argv, kwargs in recorded:
            self.assertEqual(argv[1], "--no-optional-locks")
            for override in ("core.fsmonitor=false", "core.hooksPath=/dev/null",
                             "core.untrackedCache=false", "protocol.allow=never"):
                self.assertIn(override, argv)
            self.assertFalse([k for k in kwargs["env"] if k.startswith("GIT_") and k not in
                              ("GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS")])
            self.assertEqual(kwargs["env"]["PATH"], worktree_safety.TRUSTED_PATH)
            self.assertGreater(kwargs["timeout"], 0)

    def test_status_asks_for_untracked_files_explicitly(self):
        _, recorded = self.run_and_record()
        self.assertIn("--untracked-files=normal", recorded[0][0])

    def test_timeout_keeps_the_worktree(self):
        wt = self.add_worktree("t-014")
        expired = subprocess.TimeoutExpired("git", 1)
        with mock.patch.object(worktree_safety.subprocess, "run", side_effect=expired):
            self.assertEqual(worktree_safety.worktree_dirty(wt), worktree_safety.TIMEOUT)

    def test_fsmonitor_script_in_repo_config_never_runs(self):
        marker = self.base / "fsmonitor-ran"
        hook = self.base / "fsmonitor.sh"
        hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
        hook.chmod(0o755)
        git("config", "core.fsmonitor", str(hook), cwd=self.repo)
        wt = self.add_worktree("t-014")
        git("status", cwd=wt)
        self.assertTrue(marker.exists(), "control: plain git must run the fixture hook")
        marker.unlink()
        self.assertIsNone(worktree_safety.worktree_dirty(wt))
        self.assertEqual(run_clean(wt, scratch=self.scratch).returncode, 0)
        self.assertFalse(marker.exists())


class RuleSentenceTests(unittest.TestCase):
    def read(self, relative):
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_discard_sentence_in_agents_and_contract(self):
        for relative in ("plugin/agents/test-automation-engineer.md", "plugin/agents/software-developer.md",
                         "plugin/reference/handoff-contract.md"):
            with self.subTest(relative):
                self.assertIn(DISCARD_SENTENCE, self.read(relative))

    def test_mutation_worktree_is_removed_with_discard_changes(self):
        self.assertIn('scratch-clean --discard-changes "$FACTORY_TMP/mut-T-NNN"',
                      self.read("plugin/agents/test-automation-engineer.md"))

    def test_withheld_folder_exemption_stays_in_exploratory_agent(self):
        body = self.read("plugin/agents/exploratory-qa-engineer.md")
        self.assertIn("not scratch and is exempt from cleanup", body)
        self.assertIn("removed before you reply, except the withheld-findings folder", body)


if __name__ == "__main__":
    unittest.main()
