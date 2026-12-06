"""The session scratch hook never follows a link out of the project and never deletes uncommitted work (T-C02)."""

from contextlib import redirect_stdout
import errno
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest import mock

from test_worktree_safety import WorktreeFixture, git, spied_git_runs

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "plugin" / "hooks" / "scratch.py"
SCRIPT = ROOT / "plugin" / "scripts" / "scratch-clean"
sys.path.insert(0, str(ROOT / "plugin" / "hooks"))
import scratch  # noqa: E402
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

    def test_printable_escapes_a_lone_surrogate(self):
        self.assertEqual(worktree_safety.printable("a\ud800b"), "a\\ud800b")

    def test_printable_escapes_c1_format_and_separator_characters(self):
        self.assertEqual(worktree_safety.printable("a\x85b‮c d e\U000e0001f"),
                         "a\\x85b\\u202ec\\u2028d\\u2029e\\U000e0001f")

    def swap_for_link(self, path, outside):
        """Replace the folder path with a link to outside, as a racing process could."""
        os.rename(path, f"{path}-moved")
        os.symlink(outside, path)

    def outside_folder(self, name):
        folder = self.base / "outside" / name
        folder.mkdir(parents=True)
        (folder / "notes.txt").write_text("keep\n")
        age(folder)
        return folder

    def test_sweep_never_deletes_through_a_base_swapped_for_a_link_mid_run(self):
        survivor = self.outside_folder("crashed")
        stale = self.stale_folder()
        age(stale)

        def swap_after_the_age_check(folder, deadline):
            self.swap_for_link(self.tmp_base, survivor.parent)
            return 0.0, None

        with mock.patch.object(worktree_safety, "newest_mtime", swap_after_the_age_check):
            worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session)
        self.assertEqual((survivor / "notes.txt").read_text(), "keep\n")

    def test_sweep_refuses_a_folder_swapped_for_a_link_between_the_check_and_the_delete(self):
        survivor = self.outside_folder("elsewhere")
        stale = self.stale_folder()
        age(stale)

        def swap_after_the_age_check(folder, deadline):
            self.swap_for_link(folder, survivor)
            return 0.0, None

        with mock.patch.object(worktree_safety, "newest_mtime", swap_after_the_age_check):
            kept = worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session)
        self.assertEqual([folder for folder, _ in kept], [stale])
        self.assertEqual((survivor / "notes.txt").read_text(), "keep\n")

    def test_sweep_refuses_a_folder_replaced_by_another_folder_between_the_check_and_the_delete(self):
        stale = self.stale_folder()
        age(stale)

        def replace_after_the_age_check(folder, deadline):
            os.rename(folder, f"{folder}-moved")
            folder.mkdir()
            (folder / "new.txt").write_text("live\n")
            return 0.0, None

        with mock.patch.object(worktree_safety, "newest_mtime", replace_after_the_age_check):
            kept = worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session)
        self.assertEqual([folder for folder, _ in kept], [stale])
        self.assertEqual((stale / "new.txt").read_text(), "live\n")

    def test_end_never_deletes_through_a_base_swapped_for_a_link_after_the_worktree_listing(self):
        survivor = self.outside_folder(SESSION)
        self.session.mkdir(parents=True)
        (self.session / "loose.txt").write_text("x")
        real_git = worktree_safety.git

        def swapping_git(args, **kwargs):
            if "list" in args:
                self.swap_for_link(self.tmp_base, survivor.parent)
            return real_git(args, **kwargs)

        with mock.patch.object(worktree_safety, "git", swapping_git):
            worktree_safety.remove_session_folder(self.session, self.repo)
        self.assertEqual((survivor / "notes.txt").read_text(), "keep\n")

    def test_end_with_a_linked_scratch_base_deletes_nothing(self):
        survivor = self.outside_folder(SESSION)
        self.tmp_base.symlink_to(survivor.parent)
        result = self.run_hook("end")
        self.assertEqual((survivor / "notes.txt").read_text(), "keep\n")
        self.assertIn(f"scratch: kept {self.session}", result.stdout)

    def test_end_deletes_nothing_when_the_worktree_listing_fails_and_says_why(self):
        dirty = self.worktree_in(self.session)
        self.make_dirty(dirty)
        real_git = worktree_safety.git
        refused = subprocess.CompletedProcess([], 129, "", "usage: git worktree list\nunknown option -z")

        def git_refusing_the_listing(args, **kwargs):
            return refused if "list" in args else real_git(args, **kwargs)

        output = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.repo)}), \
                mock.patch.object(worktree_safety, "git", git_refusing_the_listing), redirect_stdout(output):
            scratch.end({"session_id": SESSION})
        self.assertEqual(output.getvalue().splitlines(),
                         [f"scratch: kept {self.session}, git worktree list failed: usage: git worktree list"])
        self.assertEqual((dirty / "app.txt").read_text(), "changed\n")

    def test_end_in_a_project_that_is_not_a_repository_removes_the_folder(self):
        project = self.base / "plain"
        folder = project / ".software-factory-tmp" / SESSION
        folder.mkdir(parents=True)
        (folder / "loose.txt").write_text("x")
        self.assertEqual(worktree_safety.remove_session_folder(folder, project), [])
        self.assertFalse(folder.exists())

    def test_a_live_folder_is_skipped_on_its_own_mtime_without_a_deep_walk(self):
        live = self.stale_folder("running")
        (live / "a").mkdir()
        with mock.patch.object(worktree_safety, "newest_mtime") as walk:
            self.assertEqual(worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session), [])
        walk.assert_not_called()
        self.assertTrue(live.exists())

    def clone_into(self, folder, name="clone"):
        clone = folder / name
        folder.mkdir(parents=True, exist_ok=True)
        git("clone", "-q", str(self.repo), str(clone), cwd=self.base)
        return clone

    def test_end_keeps_a_dirty_unregistered_clone_and_names_it(self):
        clone = self.clone_into(self.session)
        (clone / "notes.txt").write_text("keep me\n")
        (self.session / "loose.txt").write_text("x")
        result = self.run_hook("end")
        self.assertEqual((clone / "notes.txt").read_text(), "keep me\n")
        self.assertFalse((self.session / "loose.txt").exists())
        self.assertEqual(len(result.stdout.splitlines()), 1)
        self.assertIn(f"scratch: kept {clone}, uncommitted", result.stdout)

    def test_end_keeps_a_session_folder_that_is_itself_a_dirty_worktree(self):
        git("worktree", "add", "-q", "--detach", str(self.session), "HEAD", cwd=self.repo)
        self.make_dirty(self.session)
        result = self.run_hook("end")
        self.assertEqual((self.session / "app.txt").read_text(), "changed\n")
        self.assertTrue((self.session / ".git").exists())
        self.assertEqual(result.stdout.splitlines(), [f"scratch: kept {self.session}, uncommitted changes"])

    def test_end_keeps_a_session_folder_that_is_itself_a_dirty_repository(self):
        self.session.mkdir(parents=True)
        git("init", "-q", cwd=self.session)
        (self.session / "notes.txt").write_text("keep me\n")
        result = self.run_hook("end")
        self.assertEqual((self.session / "notes.txt").read_text(), "keep me\n")
        self.assertEqual(result.stdout.splitlines(), [f"scratch: kept {self.session}, uncommitted changes"])

    def test_end_keeps_a_dirty_clone_that_holds_a_kept_worktree(self):
        clone = self.clone_into(self.session)
        (clone / "notes.txt").write_text("keep me\n")
        inner = self.worktree_in(clone, "wt")
        self.make_dirty(inner)
        result = self.run_hook("end")
        self.assertEqual((clone / "notes.txt").read_text(), "keep me\n")
        self.assertTrue((clone / ".git").exists())
        self.assertEqual((inner / "app.txt").read_text(), "changed\n")
        self.assertIn(f"scratch: kept {clone}, uncommitted changes", result.stdout.splitlines())

    def test_end_with_a_past_deadline_deletes_nothing_and_names_the_folder(self):
        (self.session).mkdir(parents=True)
        (self.session / "loose.txt").write_text("x")
        kept = worktree_safety.remove_session_folder(self.session, self.repo, seconds=-1)
        self.assertEqual(kept, [(self.session, worktree_safety.TIMEOUT)])
        self.assertTrue((self.session / "loose.txt").exists())

    def test_kept_reason_hands_the_deadline_to_every_git_call(self):
        self.worktree_in(self.session)
        with spied_git_runs() as recorded:
            self.assertIsNone(worktree_safety.kept_reason(self.session, time.monotonic() + 2))
        self.assertTrue(recorded)
        self.assertTrue(all(kwargs["timeout"] <= 2 for _, kwargs in recorded))

    def test_remove_worktree_hands_its_deadline_to_the_keep_check(self):
        deadline = time.monotonic() + 2
        with mock.patch.object(worktree_safety, "kept_reason", return_value=worktree_safety.TIMEOUT) as judged:
            removed, reason = worktree_safety.remove_worktree(self.session, self.repo, deadline=deadline)
        judged.assert_called_once_with(self.session, deadline)
        self.assertEqual((removed, reason), (False, worktree_safety.TIMEOUT))

    def test_a_folder_too_deep_to_check_is_kept_by_the_sweep(self):
        stale = self.stale_folder()
        age(stale)
        with mock.patch.object(worktree_safety, "sweep_folder", side_effect=RecursionError):
            kept = worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session)
        self.assertEqual(kept, [(stale, "too deep to check")])

    def test_a_session_folder_too_deep_to_check_is_kept_by_end(self):
        self.session.mkdir(parents=True)
        with mock.patch.object(worktree_safety, "worktrees_inside", side_effect=RecursionError):
            kept = worktree_safety.remove_session_folder(self.session, self.repo)
        self.assertEqual(kept, [(self.session, "too deep to check")])
        self.assertTrue(self.session.exists())

    def test_describe_names_a_recursion_error_and_an_os_error(self):
        self.assertEqual(worktree_safety.describe(RecursionError()), "too deep to check")
        self.assertEqual(worktree_safety.describe(OSError(errno.ENOENT, "gone")), "gone")

    def test_git_output_that_is_not_utf8_is_kept_not_a_crash(self):
        result = worktree_safety.git(["-c", "alias.bad=!printf '\\377'", "bad"])
        self.assertEqual(result.stdout, "\udcff")
        self.assertEqual(worktree_safety.printable(result.stdout), "\\udcff")

    def test_the_kept_sentence_is_the_same_in_the_contract_and_the_start_context(self):
        sentence = "except a git folder with uncommitted changes, or a folder it cannot fully check, which is kept and named"
        self.assertIn(sentence, (ROOT / "plugin" / "reference" / "handoff-contract.md").read_text(encoding="utf-8"))
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.repo)}), redirect_stdout(output):
            scratch.start({"session_id": SESSION})
        self.assertIn(sentence, json.loads(output.getvalue())["hookSpecificOutput"]["additionalContext"])

    def test_end_removes_a_clean_unregistered_clone(self):
        clone = self.clone_into(self.session)
        self.run_hook("end")
        self.assertFalse(clone.exists())

    def test_end_keeps_a_dirty_worktree_of_another_repository(self):
        other = self.base / "other-shop"
        other.mkdir()
        git("init", "-q", "-b", "main", cwd=other)
        (other / "app.txt").write_text("one\n")
        git("add", "app.txt", cwd=other)
        git("commit", "-q", "-m", "first", cwd=other)
        foreign = self.session / "foreign"
        git("worktree", "add", "-q", "--detach", str(foreign), "HEAD", cwd=other)
        self.make_dirty(foreign)
        result = self.run_hook("end")
        self.assertEqual((foreign / "app.txt").read_text(), "changed\n")
        self.assertIn(f"scratch: kept {foreign}", result.stdout)

    def test_end_keeps_a_dirty_worktree_when_git_calls_the_project_not_a_repository(self):
        dirty = self.worktree_in(self.session)
        self.make_dirty(dirty)
        plain = self.base / "plain"
        plain.mkdir()
        kept = worktree_safety.remove_session_folder(self.session, plain)
        self.assertEqual([path for path, _ in kept], [dirty])
        self.assertEqual((dirty / "app.txt").read_text(), "changed\n")

    def test_end_keeps_a_folder_it_cannot_judge(self):
        broken = self.session / "broken"
        broken.mkdir(parents=True)
        (broken / ".git").write_text("gitdir: /nonexistent\n")
        kept = worktree_safety.remove_session_folder(self.session, self.repo)
        self.assertEqual([path for path, _ in kept], [broken])
        self.assertTrue(broken.exists())

    def test_end_keeps_a_folder_whose_check_runs_too_deep(self):
        deep = self.session / "deep"
        deep.mkdir(parents=True)
        (self.session / "loose.txt").write_text("x")
        real_kept_reason = worktree_safety.kept_reason

        def too_deep_for_one_folder(path, deadline=None):
            if Path(path).name == "deep":
                raise RecursionError
            return real_kept_reason(path, deadline)

        with mock.patch.object(worktree_safety, "kept_reason", too_deep_for_one_folder):
            kept = worktree_safety.remove_session_folder(self.session, self.repo)
        self.assertEqual([path for path, _ in kept], [deep])
        self.assertFalse((self.session / "loose.txt").exists())

    def test_a_walk_that_recurses_too_deep_is_an_incomplete_scan(self):
        with mock.patch.object(worktree_safety.os, "walk", side_effect=RecursionError):
            self.assertEqual(worktree_safety.kept_reason(self.base), worktree_safety.SCAN_INCOMPLETE)

    def test_end_keeps_a_child_on_another_filesystem(self):
        mount = self.session / "mount"
        mount.mkdir(parents=True)
        (mount / "data.txt").write_text("x")
        (self.session / "loose.txt").write_text("x")
        real_stat = os.stat

        def stat_on_another_device(name, **kwargs):
            info = real_stat(name, **kwargs)
            if name != "mount":
                return info
            fields = list(tuple(info))
            fields[2] += 1  # st_dev
            return os.stat_result(fields)

        with mock.patch.object(worktree_safety.os, "stat", stat_on_another_device):
            kept = worktree_safety.remove_session_folder(self.session, self.repo)
        self.assertEqual(kept, [(mount, "other filesystem")])
        self.assertTrue((mount / "data.txt").exists())
        self.assertFalse((self.session / "loose.txt").exists())

    def test_end_keeps_everything_when_the_folder_opened_is_not_the_folder_resolved(self):
        outside = self.base / "outside"
        outside.mkdir()
        elsewhere = self.worktree_in(outside)
        self.session.mkdir(parents=True)
        real_realpath = os.path.realpath

        def resolving_the_session_to_a_link_target(path, *args, **kwargs):
            return str(outside) if str(path) == str(self.session) else real_realpath(path, *args, **kwargs)

        output = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.repo)}), \
                mock.patch.object(worktree_safety.os.path, "realpath", resolving_the_session_to_a_link_target), \
                redirect_stdout(output):
            scratch.end({"session_id": SESSION})
        self.assertTrue(elsewhere.exists())
        self.assertEqual(output.getvalue().splitlines(), [f"scratch: kept {self.session}, folder changed"])

    def test_every_per_folder_check_gets_the_sweep_deadline(self):
        stale = self.stale_folder()
        age(stale)
        seen = []

        def slow_check(path, deadline=None):
            seen.append(deadline)
            return worktree_safety.TIMEOUT

        before = time.monotonic()
        with mock.patch.object(worktree_safety, "kept_reason", slow_check):
            kept = worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session, seconds=3)
        self.assertEqual(kept, [(stale, worktree_safety.TIMEOUT)])
        self.assertTrue(before < seen[0] <= time.monotonic() + 3)

    def test_a_walk_and_git_past_the_deadline_keep_the_folder(self):
        wt = self.worktree_in(self.session)
        past = time.monotonic() - 1
        self.assertEqual(worktree_safety.kept_reason(self.session, past), worktree_safety.TIMEOUT)
        with spied_git_runs() as recorded:
            self.assertEqual(worktree_safety.worktree_dirty(wt, past), worktree_safety.TIMEOUT)
        self.assertEqual(recorded, [], "no git process may start after the deadline")
        self.assertEqual(worktree_safety.newest_mtime(self.session, past)[1], worktree_safety.TIMEOUT)

    def test_git_calls_in_a_sweep_never_wait_longer_than_the_time_left(self):
        wt = self.worktree_in(self.session)
        with spied_git_runs() as recorded:
            worktree_safety.worktree_dirty(wt, time.monotonic() + 2)
        self.assertTrue(recorded)
        self.assertTrue(all(kwargs["timeout"] <= 2 for _, kwargs in recorded))

    def test_start_prints_the_scratch_line_when_the_sweep_is_slow(self):
        stale = self.stale_folder()
        age(stale)
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.repo)}), \
                mock.patch.object(worktree_safety, "kept_reason", return_value=worktree_safety.TIMEOUT), \
                redirect_stdout(output):
            scratch.start({"session_id": SESSION})
        self.assertIn(str(self.session), json.loads(output.getvalue())["hookSpecificOutput"]["additionalContext"])
        self.assertTrue(stale.exists())

    def test_a_folder_that_vanishes_mid_sweep_does_not_stop_the_others(self):
        gone = self.stale_folder("gone")
        other = self.stale_folder("other")
        age(gone)
        age(other)
        real_sweep_folder = worktree_safety.sweep_folder

        def vanishing(base_fd, folder, now, deadline):
            if folder.name == "gone":
                raise FileNotFoundError(folder)
            return real_sweep_folder(base_fd, folder, now, deadline)

        with mock.patch.object(worktree_safety, "sweep_folder", vanishing):
            self.assertEqual(worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session), [])
        self.assertFalse(other.exists())

    def test_a_sweep_out_of_time_leaves_the_rest_for_the_next_start(self):
        stale = self.stale_folder()
        age(stale)
        worktree_safety.sweep_stale(self.tmp_base, self.repo, self.session, seconds=-1)
        self.assertTrue(stale.exists())

    def test_start_still_exports_the_scratch_folder_when_the_sweep_fails(self):
        env_file = self.base / "env"
        output = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_PROJECT_DIR": str(self.repo), "CLAUDE_ENV_FILE": str(env_file)}), \
                mock.patch.object(scratch, "sweep_stale", side_effect=RuntimeError("boom")), \
                redirect_stdout(output), self.assertRaises(RuntimeError):
            scratch.start({"session_id": SESSION})
        self.assertIn(f"export FACTORY_TMP={self.session}", env_file.read_text())
        self.assertIn("kept and named", output.getvalue())


if __name__ == "__main__":
    unittest.main()
