"""Tests for hooks/worktree_safety.py and the worktree rules of scripts/scratch-clean (T-C01)."""

from __future__ import annotations

from contextlib import contextmanager, redirect_stdout
import importlib.machinery
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "plugin" / "scripts" / "scratch-clean"
sys.path.insert(0, str(ROOT / "plugin" / "hooks"))
import worktree_safety  # noqa: E402

DISCARD_SENTENCE = (
    "scratch-clean keeps a worktree with uncommitted changes, and any folder it cannot fully check "
    "(exit 3, the reason is printed); pass `--discard-changes` only for a throwaway worktree or folder "
    "you made in this run"
)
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


def load_scratch_clean():
    loader = importlib.machinery.SourceFileLoader("scratch_clean_under_test", str(SCRIPT))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


@contextmanager
def spied_git_runs():
    """Yield the list of (argv, kwargs) of every subprocess.run the safety module makes."""
    recorded = []
    real_run = subprocess.run

    def spy(argv, **kwargs):
        recorded.append((list(argv), kwargs))
        return real_run(argv, **kwargs)

    with mock.patch.object(worktree_safety.subprocess, "run", spy):
        yield recorded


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

    def make_dirty(self, worktree):
        (worktree / "app.txt").write_text("changed\n")


class ScratchCleanWorktreeTests(WorktreeFixture):
    def test_modified_tracked_file_keeps_worktree(self):
        wt = self.add_worktree("t-014")
        self.make_dirty(wt)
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
        self.make_dirty(wt)
        result = run_clean(wt, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_REFUSED)
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_discard_changes_removes_dirty_worktree(self):
        wt = self.add_worktree("t-014")
        self.make_dirty(wt)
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

    def test_plain_folder_under_worktree_of_is_removed_not_judged_by_the_repo(self):
        self.make_dirty(self.repo)
        plain = self.scratch / "exports"
        plain.mkdir()
        (plain / "a.txt").write_text("x")
        result = run_clean("--worktree-of", self.repo, plain, scratch=self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(plain.exists())
        self.assertEqual((self.repo / "app.txt").read_text(), "changed\n")


class UnreadableGitStateTests(WorktreeFixture):
    def test_orphan_worktree_is_kept(self):
        wt = self.add_worktree("t-014")
        self.make_dirty(wt)
        shutil.rmtree(self.repo / ".git" / "worktrees")
        result = run_clean(wt, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT, result.stderr)
        self.assertIn("kept", result.stdout)
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_worktree_of_a_moved_repository_is_kept(self):
        wt = self.add_worktree("t-014")
        self.make_dirty(wt)
        self.repo.rename(self.base / "demo-shop-moved")
        result = run_clean(wt, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT, result.stderr)
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_git_timeout_keeps_the_worktree(self):
        wt = self.add_worktree("t-014")
        self.make_dirty(wt)
        module = load_scratch_clean()
        output = io.StringIO()
        expired = subprocess.TimeoutExpired("git", 1)
        with mock.patch.dict(os.environ, {"FACTORY_TMP": str(self.scratch)}), \
                mock.patch.object(module.worktree_safety.subprocess, "run", side_effect=expired), \
                redirect_stdout(output):
            code = module.main([str(wt)])
        self.assertEqual(code, EXIT_KEPT)
        self.assertIn("timeout", output.getvalue())
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_discard_changes_removes_an_unreadable_worktree_folder(self):
        wt = self.add_worktree("t-014")
        shutil.rmtree(self.repo / ".git" / "worktrees")
        result = run_clean("--discard-changes", wt, scratch=self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(wt.exists())

    def test_status_failure_is_its_own_reason_with_git_stderr(self):
        wt = self.add_worktree("t-014")
        shutil.rmtree(self.repo / ".git" / "worktrees")
        reason = worktree_safety.worktree_dirty(wt)
        self.assertTrue(reason.startswith("git rev-parse failed"), reason)
        # git's own text differs by version ("not a git repository" or "gitfile does not point to a valid repository").
        self.assertIn("git rev-parse failed: fatal:", reason)
        self.assertNotIn("\n", reason)

    def test_failing_status_with_empty_output_is_not_read_as_clean(self):
        wt = self.add_worktree("t-014")
        real_git = worktree_safety.git
        broken = subprocess.CompletedProcess([], 128, "", "fatal: index is corrupt")

        def git_with_broken_status(args, **kwargs):
            return broken if "status" in args else real_git(args, **kwargs)

        with mock.patch.object(worktree_safety, "git", git_with_broken_status):
            reason = worktree_safety.worktree_dirty(wt)
        self.assertEqual(reason, "git status failed: fatal: index is corrupt")

    def test_folder_that_is_not_a_worktree_top_is_not_judged_by_its_parent(self):
        subfolder = self.repo / "sub"
        subfolder.mkdir()
        reason = worktree_safety.worktree_dirty(subfolder)
        self.assertIn("is not the top of a git work tree", reason)


class NestedWorktreeTests(WorktreeFixture):
    def test_parent_folder_holding_a_dirty_worktree_is_kept(self):
        parent = self.scratch / "tmpabc"
        parent.mkdir()
        inner = self.add_worktree("mut", parent=parent)
        self.make_dirty(inner)
        result = run_clean(parent, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT, result.stderr)
        self.assertIn("nested in", result.stdout)
        self.assertEqual((inner / "app.txt").read_text(), "changed\n")

    def test_parent_folder_holding_only_clean_worktrees_is_removed(self):
        parent = self.scratch / "tmpabc"
        parent.mkdir()
        self.add_worktree("mut", parent=parent)
        result = run_clean(parent, scratch=self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(parent.exists())

    def test_clean_worktree_with_an_ignored_dirty_worktree_inside_is_kept(self):
        (self.repo / ".git" / "info" / "exclude").write_text(".software-factory-tmp/\n")
        outer = self.add_worktree("t-014")
        inner = self.add_worktree("inner", parent=outer / ".software-factory-tmp")
        self.make_dirty(inner)
        result = run_clean(outer, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT, result.stderr)
        self.assertEqual((inner / "app.txt").read_text(), "changed\n")

    def test_remove_worktree_called_directly_keeps_a_nested_dirty_worktree(self):
        (self.repo / ".git" / "info" / "exclude").write_text(".software-factory-tmp/\n")
        outer = self.add_worktree("t-014")
        inner = self.add_worktree("inner", parent=outer / ".software-factory-tmp")
        self.make_dirty(inner)
        removed, reason = worktree_safety.remove_worktree(outer, self.common)
        self.assertFalse(removed)
        self.assertIn("nested in", reason)
        self.assertTrue(outer.exists())

    def test_walk_over_the_entry_budget_keeps_the_folder_with_its_own_reason(self):
        parent = self.scratch / "tmpabc"
        (parent / "a").mkdir(parents=True)
        (parent / "a" / "f.txt").write_text("x")
        with mock.patch.object(worktree_safety, "WALK_ENTRY_LIMIT", 1):
            reason = worktree_safety.kept_reason(parent)
        self.assertEqual(reason, worktree_safety.WALK_LIMIT)
        self.assertNotEqual(reason, worktree_safety.TIMEOUT)

    def test_walk_over_the_time_budget_keeps_the_folder(self):
        parent = self.scratch / "tmpabc"
        parent.mkdir()
        (parent / "f.txt").write_text("x")
        clock = iter([0.0, worktree_safety.WALK_SECONDS + 1.0])
        with mock.patch.object(worktree_safety.time, "monotonic", lambda: next(clock)):
            self.assertEqual(worktree_safety.kept_reason(parent), worktree_safety.TIMEOUT)

    def test_walk_inside_the_time_budget_finishes(self):
        parent = self.scratch / "tmpabc"
        parent.mkdir()
        with mock.patch.object(worktree_safety.time, "monotonic", lambda: 0.0):
            self.assertIsNone(worktree_safety.kept_reason(parent))

    def test_scratch_clean_names_the_entry_limit_and_keeps_the_folder(self):
        parent = self.scratch / "tmpabc"
        (parent / "a").mkdir(parents=True)
        (parent / "a" / "f.txt").write_text("x")
        module = load_scratch_clean()
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"FACTORY_TMP": str(self.scratch)}), \
                mock.patch.object(worktree_safety, "WALK_ENTRY_LIMIT", 1), redirect_stdout(output):
            code = module.main([str(parent)])
        self.assertEqual(code, EXIT_KEPT)
        self.assertIn(f"kept {parent}, {worktree_safety.WALK_LIMIT}", output.getvalue())
        self.assertTrue(parent.exists())

    def test_clean_registered_worktree_over_the_entry_limit_is_kept_not_removed(self):
        # Accepted trade-off of the nested scan: a worktree too large to scan is kept (exit 3), never guessed clean.
        wt = self.add_worktree("t-014")
        with mock.patch.object(worktree_safety, "WALK_ENTRY_LIMIT", 1):
            self.assertEqual(worktree_safety.remove_worktree(wt, self.common), (False, worktree_safety.WALK_LIMIT))
        self.assertTrue(wt.exists())
        self.assertEqual(worktree_safety.remove_worktree(wt, self.common, discard_changes=True)[0], True)

    def test_dirty_nested_standalone_clone_is_kept(self):
        parent = self.scratch / "tmpabc"
        parent.mkdir()
        clone = parent / "clone"
        git("clone", "-q", str(self.repo), str(clone), cwd=self.base)
        (clone / "notes.txt").write_text("keep\n")
        result = run_clean(parent, scratch=self.scratch)
        self.assertEqual(result.returncode, EXIT_KEPT, result.stderr)
        self.assertTrue((clone / "notes.txt").exists())

    def test_link_to_a_dirty_repository_outside_the_target_is_not_followed(self):
        self.make_dirty(self.repo)
        parent = self.scratch / "tmpabc"
        parent.mkdir()
        (parent / "link").symlink_to(self.repo)
        result = run_clean(parent, scratch=self.scratch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(parent.exists())
        self.assertEqual((self.repo / "app.txt").read_text(), "changed\n")

    def test_upper_case_git_entry_marks_a_nested_git_folder(self):
        parent = self.scratch / "tmpabc"
        (parent / "odd").mkdir(parents=True)
        (parent / "odd" / ".GIT").write_text("gitdir: /nonexistent\n")
        roots, problem = worktree_safety.git_roots(parent)
        self.assertEqual((roots, problem), ([parent / "odd"], None))
        self.assertTrue(worktree_safety.kept_reason(parent))

    def test_upper_case_git_folder_is_pruned_and_its_files_are_not_counted(self):
        parent = self.scratch / "tmpabc"
        git_folder = parent / "odd" / ".GIT"
        git_folder.mkdir(parents=True)
        for number in range(10):
            (git_folder / f"object-{number}").write_text("x")
        with mock.patch.object(worktree_safety, "WALK_ENTRY_LIMIT", 5):
            roots, problem = worktree_safety.git_roots(parent)
        self.assertEqual((roots, problem), ([parent / "odd"], None))

    def test_unreadable_subfolder_keeps_the_folder(self):
        parent = self.scratch / "tmpabc"
        (parent / "locked").mkdir(parents=True)
        walk_error = OSError("denied")

        def failing_walk(path, onerror=None, **kwargs):
            onerror(walk_error)
            return iter([])

        with mock.patch.object(worktree_safety.os, "walk", failing_walk):
            self.assertEqual(worktree_safety.kept_reason(parent), worktree_safety.SCAN_INCOMPLETE)


class RemoveWorktreeTests(WorktreeFixture):
    def test_dirty_worktree_is_kept_without_the_flag(self):
        wt = self.add_worktree("t-014")
        self.make_dirty(wt)
        self.assertEqual(worktree_safety.remove_worktree(wt, self.common), (False, "uncommitted"))
        self.assertTrue(wt.exists())

    def test_clean_worktree_removal_runs_git_without_force(self):
        wt = self.add_worktree("t-014")
        with spied_git_runs() as recorded:
            worktree_safety.remove_worktree(wt, self.common)
        self.assertFalse(wt.exists())
        removal = [argv for argv, _ in recorded if "remove" in argv][0]
        self.assertNotIn("--force", removal)

    def refused_removal(self, stderr):
        wt = self.add_worktree("t-014")
        real_git = worktree_safety.git
        refusal = subprocess.CompletedProcess([], 128, "", stderr)

        def git_refusing_removal(args, **kwargs):
            return refusal if "remove" in args else real_git(args, **kwargs)

        with mock.patch.object(worktree_safety, "git", git_refusing_removal):
            return worktree_safety.remove_worktree(wt, self.common)

    def test_refused_removal_names_only_the_first_line_of_git_stderr(self):
        result = self.refused_removal("fatal: is locked\nhint: second line\n")
        self.assertEqual(result, (False, "git worktree remove failed: fatal: is locked"))

    def test_refused_removal_without_a_message_still_has_a_reason(self):
        result = self.refused_removal("")
        self.assertEqual(result, (False, "git worktree remove failed: no message"))

    def test_discard_changes_runs_git_with_force(self):
        wt = self.add_worktree("t-014")
        self.make_dirty(wt)
        with spied_git_runs() as recorded:
            worktree_safety.remove_worktree(wt, self.common, discard_changes=True)
        self.assertFalse(wt.exists())
        self.assertIn("--force", [argv for argv, _ in recorded if "remove" in argv][0])


class HardenedRunnerTests(WorktreeFixture):
    def test_every_call_carries_the_overrides_env_and_timeout(self):
        wt = self.add_worktree("t-014")
        poisoned = {"GIT_DIR": "/nonexistent", "GIT_WORK_TREE": "/nonexistent", "GIT_INDEX_FILE": "/nonexistent"}
        with mock.patch.dict(os.environ, poisoned), spied_git_runs() as recorded:
            verdict = worktree_safety.worktree_dirty(wt)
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
        wt = self.add_worktree("t-014")
        with spied_git_runs() as recorded:
            worktree_safety.worktree_dirty(wt)
        status = [argv for argv, _ in recorded if "status" in argv][0]
        self.assertIn("--untracked-files=normal", status)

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


class FilterDriverTests(WorktreeFixture):
    def setUp(self):
        super().setUp()
        self.marker = self.base / "filter-ran"
        script = self.base / "filter.sh"
        script.write_text(f"#!/bin/sh\ntouch '{self.marker}'\ncat\n")
        script.chmod(0o755)
        (self.repo / ".gitattributes").write_text("*.txt filter=demo\n")
        git("add", ".gitattributes", cwd=self.repo)
        git("commit", "-q", "-m", "attributes", cwd=self.repo)
        self.script = str(script)

    def configure(self, *settings, **extra):
        """Set `filter.demo.<setting>` to the marker script for each setting, in the main repository config."""
        for setting in settings:
            git("config", f"filter.demo.{setting}", self.script, cwd=self.repo)
        for key, value in extra.items():
            git("config", f"filter.demo.{key}", value, cwd=self.repo)

    def touched_worktree(self, name="t-014", branch=None):
        args = ["-b", branch] if branch else ["--detach"]
        wt = self.scratch / name
        git("worktree", "add", "-q", *args, str(wt), "HEAD", cwd=self.repo)
        self.marker.unlink(missing_ok=True)  # the checkout itself may have run a filter
        os.utime(wt / "app.txt", (1, 1))  # stat differs from the index, so git re-hashes the file
        return wt

    def assert_no_driver_runs(self, wt):
        self.assertIsNone(worktree_safety.worktree_dirty(wt))
        self.assertFalse(self.marker.exists(), "dirty check ran a filter driver")
        removed, reason = worktree_safety.remove_worktree(wt, self.common)
        self.assertTrue(removed, reason)
        self.assertFalse(self.marker.exists(), "removal ran a filter driver")

    def test_control_plain_git_runs_the_filter(self):
        self.configure("clean")
        wt = self.touched_worktree()
        git("status", cwd=wt)
        self.assertTrue(self.marker.exists())

    def test_clean_driver_alone_never_runs(self):
        self.configure("clean")
        self.assert_no_driver_runs(self.touched_worktree())

    def test_process_driver_alone_never_runs(self):
        self.configure("process")
        self.assert_no_driver_runs(self.touched_worktree())

    def test_required_driver_never_runs_and_does_not_fail_the_check(self):
        wt = self.touched_worktree()  # created first: a required driver without smudge would fail the checkout
        self.configure("clean", required="true")
        self.assert_no_driver_runs(wt)

    def test_forced_removal_never_runs_a_filter_driver(self):
        self.configure("clean", "process")
        wt = self.touched_worktree()
        removed, _ = worktree_safety.remove_worktree(wt, self.common, discard_changes=True)
        self.assertTrue(removed)
        self.assertFalse(self.marker.exists())

    def test_overrides_blank_every_setting_of_every_configured_driver(self):
        git("config", "filter.demo.smudge", "x", cwd=self.repo)
        git("config", "filter.My.Dr.required", "true", cwd=self.repo)
        overrides, failure = worktree_safety.filter_overrides(([], str(self.repo)))
        self.assertIsNone(failure)
        expected = {f"filter.{name}.{setting}={value}" for name in ("My.Dr", "demo")
                    for setting, value in (("clean", ""), ("smudge", ""), ("process", ""), ("required", "false"))}
        self.assertLessEqual(expected, set(overrides[1::2]))  # the user's own config may define more drivers

    def test_driver_in_the_per_worktree_config_never_runs(self):
        git("config", "extensions.worktreeConfig", "true", cwd=self.repo)
        wt = self.touched_worktree()
        git("config", "--worktree", "filter.demo.clean", self.script, cwd=wt)
        git("status", cwd=wt)
        self.assertTrue(self.marker.exists(), "control: plain git must run the per-worktree driver")
        for discard in (False, True):
            with self.subTest(discard_changes=discard):
                wt = self.touched_worktree(name=f"t-015-{discard}")
                git("config", "--worktree", "filter.demo.clean", self.script, cwd=wt)
                os.utime(wt / "app.txt", (1, 1))
                self.marker.unlink(missing_ok=True)
                removed, reason = worktree_safety.remove_worktree(wt, self.common, discard_changes=discard)
                self.assertTrue(removed, reason)
                self.assertFalse(self.marker.exists())

    def test_driver_from_an_include_that_matches_the_worktree_branch_never_runs(self):
        included = self.base / "branch-filter.cfg"
        included.write_text(f"[filter \"demo\"]\n\tclean = {self.script}\n")
        git("config", "includeIf.onbranch:topic-*.path", str(included), cwd=self.repo)
        for discard in (False, True):
            with self.subTest(discard_changes=discard):
                wt = self.touched_worktree(name=f"t-016-{discard}", branch=f"topic-{discard}")
                git("status", cwd=wt)
                self.assertTrue(self.marker.exists(), "control: plain git must run the included driver")
                os.utime(wt / "app.txt", (2, 2))  # the control status refreshed the index for mtime 1
                self.marker.unlink()
                removed, reason = worktree_safety.remove_worktree(wt, self.common, discard_changes=discard)
                self.assertTrue(removed, reason)
                self.assertFalse(self.marker.exists())

    def test_unreadable_worktree_config_keeps_the_worktree_even_when_discarding(self):
        wt = self.add_worktree("t-014")
        real_git = worktree_safety.git
        failed = subprocess.CompletedProcess([], 128, "", "fatal: bad config\nsecond line")

        def failing_in_the_worktree(args, **kwargs):
            if "config" in args and kwargs.get("cwd") == str(wt):
                return failed
            return real_git(args, **kwargs)

        with mock.patch.object(worktree_safety, "git", failing_in_the_worktree):
            result = worktree_safety.remove_worktree(wt, self.common, discard_changes=True)
        self.assertEqual(result, (False, "git config failed: fatal: bad config"))
        self.assertTrue(wt.exists())

    def test_unreadable_config_keeps_the_worktree(self):
        wt = self.add_worktree("t-014")
        failed = subprocess.CompletedProcess([], 128, "", "fatal: bad config")
        with mock.patch.object(worktree_safety, "git", return_value=failed):
            self.assertEqual(worktree_safety.filter_overrides(([], str(wt)))[1], "git config failed: fatal: bad config")

    def test_failed_filter_listing_keeps_the_worktree_in_the_dirty_check_and_in_removal(self):
        wt = self.add_worktree("t-014")
        with mock.patch.object(worktree_safety, "filter_overrides", return_value=([], "config boom")):
            self.assertEqual(worktree_safety.worktree_dirty(wt), "config boom")
            self.assertEqual(worktree_safety.remove_worktree(wt, self.common), (False, "config boom"))
            self.assertEqual(worktree_safety.remove_worktree(wt, self.common, True), (False, "config boom"))
        self.assertTrue(wt.exists())

    def test_filter_name_that_cannot_be_overridden_keeps_the_worktree(self):
        wt = self.add_worktree("t-014")
        listing = subprocess.CompletedProcess([], 0, "filter.a=b.clean\0", "")
        with mock.patch.object(worktree_safety, "git", return_value=listing):
            self.assertEqual(worktree_safety.filter_overrides(([], str(wt)))[1], "unsafe filter name in git config")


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
