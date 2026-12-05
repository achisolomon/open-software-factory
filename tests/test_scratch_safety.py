"""The session scratch hook never follows a link out of the project and never deletes uncommitted work (T-C02)."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock

from test_worktree_safety import WorktreeFixture, git

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "plugin" / "hooks" / "scratch.py"
SCRIPT = ROOT / "plugin" / "scripts" / "scratch-clean"
sys.path.insert(0, str(ROOT / "plugin" / "hooks"))
import worktree_safety  # noqa: E402

LONG_AGO = (0, 0)
SESSION = "sess"


def age(path):
    """Set every mtime in the tree, links themselves included, to the epoch."""
    for top, dirs, files in os.walk(path, topdown=False):
        for name in (*dirs, *files):
            os.utime(os.path.join(top, name), LONG_AGO, follow_symlinks=False)
    os.utime(path, LONG_AGO, follow_symlinks=False)


class ScratchSafetyTests(WorktreeFixture):
    def setUp(self):
        super().setUp()
        self.tmp_base = self.repo / ".software-factory-tmp"
        self.session = self.tmp_base / SESSION

    def run_hook(self, mode, session=SESSION):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.repo)}
        env.pop("CLAUDE_ENV_FILE", None)
        payload = json.dumps({"session_id": session, "cwd": str(self.repo)})
        result = subprocess.run([sys.executable, str(HOOK), mode], input=payload, env=env,
                                capture_output=True, text=True)
        self.assertEqual(result.stderr, "")
        return result

    def stale_folder(self, name="crashed"):
        folder = self.tmp_base / name
        folder.mkdir(parents=True)
        return folder

    def worktree_in(self, folder, name="wt"):
        return self.add_worktree(name, parent=folder)

    def test_linked_scratch_folder_never_reaches_the_siblings_or_the_project(self):
        (self.repo / ".software-factory-tmp").symlink_to("..")
        git("add", ".software-factory-tmp", cwd=self.repo)
        git("commit", "-q", "-m", "link", cwd=self.repo)
        neighbour = self.base / "neighbour"
        neighbour.mkdir()
        (neighbour / "notes.txt").write_text("keep\n")
        age(neighbour)
        age(self.repo / "app.txt")
        os.utime(self.repo, LONG_AGO)
        self.run_hook("start")
        self.run_hook("end")
        self.assertEqual((neighbour / "notes.txt").read_text(), "keep\n")
        self.assertEqual((self.repo / "app.txt").read_text(), "one\n")
        self.assertTrue(self.scratch.is_dir())

    def test_start_keeps_a_stale_folder_holding_a_dirty_worktree(self):
        stale = self.stale_folder()
        wt = self.worktree_in(stale)
        self.make_dirty(wt)
        age(stale)
        self.run_hook("start")
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_start_removes_a_stale_clean_folder(self):
        stale = self.stale_folder()
        self.worktree_in(stale)
        (stale / "loose.txt").write_text("x")
        age(stale)
        self.run_hook("start")
        self.assertFalse(stale.exists())
        self.assertNotIn("crashed", git("worktree", "list", cwd=self.repo).stdout)

    def test_a_fresh_file_deep_inside_an_old_folder_keeps_the_folder(self):
        stale = self.stale_folder()
        deep = stale / "a" / "b"
        deep.mkdir(parents=True)
        (deep / "new.txt").write_text("busy\n")
        for folder in (deep, deep.parent, stale):
            os.utime(folder, LONG_AGO)
        self.run_hook("start")
        self.assertTrue((deep / "new.txt").exists())

    def test_a_link_to_a_fresh_folder_does_not_make_an_old_folder_fresh(self):
        stale = self.stale_folder()
        fresh = self.base / "fresh"
        fresh.mkdir()
        (fresh / "now.txt").write_text("now\n")
        (stale / "link").symlink_to(fresh)
        age(stale)
        self.run_hook("start")
        self.assertFalse(stale.exists())
        self.assertEqual((fresh / "now.txt").read_text(), "now\n")

    def test_a_link_among_the_session_folders_is_never_judged_or_entered(self):
        outside = self.base / "outside"
        wt = self.worktree_in(outside)
        self.make_dirty(wt)
        age(outside)
        self.tmp_base.mkdir()
        (self.tmp_base / "link").symlink_to(outside)
        age(self.tmp_base / "link")
        self.assertEqual(worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session), [])
        self.assertEqual((wt / "app.txt").read_text(), "changed\n")

    def test_end_keeps_a_dirty_worktree_removes_the_rest_and_names_the_kept_one(self):
        dirty = self.worktree_in(self.session, "dirty")
        clean = self.worktree_in(self.session, "clean")
        self.make_dirty(dirty)
        (self.session / "exports").mkdir()
        (self.session / "exports" / "a.txt").write_text("x")
        (self.session / "loose.txt").write_text("x")
        result = self.run_hook("end")
        self.assertEqual((dirty / "app.txt").read_text(), "changed\n")
        self.assertFalse(clean.exists())
        self.assertFalse((self.session / "exports").exists())
        self.assertFalse((self.session / "loose.txt").exists())
        self.assertEqual(result.stdout.splitlines(), [f"scratch: kept {dirty}, uncommitted changes"])

    def test_end_touches_only_worktrees_inside_its_own_folder(self):
        mine = self.worktree_in(self.session)
        other = self.worktree_in(self.tmp_base / "other-session")
        self.run_hook("end")
        self.assertFalse(mine.exists())
        self.assertTrue(other.exists())

    def test_end_leaves_a_linked_session_folder_alone(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "notes.txt").write_text("keep\n")
        self.tmp_base.mkdir()
        self.session.symlink_to(outside)
        self.run_hook("end")
        self.assertEqual((outside / "notes.txt").read_text(), "keep\n")

    def test_end_names_a_clean_worktree_too_large_to_scan(self):
        wt = self.worktree_in(self.session)
        with mock.patch.object(worktree_safety, "WALK_ENTRY_LIMIT", 1):
            kept = worktree_safety.remove_session_folder(self.session, self.repo)
        self.assertEqual(kept, [(wt, worktree_safety.WALK_LIMIT)])
        self.assertTrue(wt.exists())

    def test_end_deletes_nothing_when_git_times_out(self):
        wt = self.worktree_in(self.session)
        expired = subprocess.TimeoutExpired("git", 1)
        with mock.patch.object(worktree_safety.subprocess, "run", side_effect=expired):
            kept = worktree_safety.remove_session_folder(self.session, self.repo)
        self.assertEqual(kept, [(self.session, worktree_safety.TIMEOUT)])
        self.assertTrue(wt.exists())

    def test_a_name_with_a_newline_cannot_forge_a_printed_line(self):
        dirty = self.worktree_in(self.session, "wt\nscratch: removed everything")
        self.make_dirty(dirty)
        result = self.run_hook("end")
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertIn("wt\\x0ascratch: removed everything", result.stdout)
        cleaner = subprocess.run([sys.executable, str(SCRIPT), str(dirty)], capture_output=True, text=True,
                                 env={**os.environ, "FACTORY_TMP": str(self.tmp_base)})
        self.assertEqual(len(cleaner.stdout.splitlines()), 1, cleaner.stdout)
        self.assertIn("\\x0a", cleaner.stdout)

    def test_printable_escapes_every_control_character(self):
        self.assertEqual(worktree_safety.printable("a\tb\r\x00\x7fc"), "a\\x09b\\x0d\\x00\\x7fc")


if __name__ == "__main__":
    unittest.main()
