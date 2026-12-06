"""Tests for hooks/retro_session.py (SessionStart). Nothing here starts a real retro."""

import contextlib
import datetime
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "plugin"
sys.path.insert(0, str(ROOT / "hooks"))
import retro_session  # noqa: E402

DAY = "2026-12-05"
LAUNCHER = str(ROOT / "scripts" / "retro-daily")


def at(hour, day=DAY, minute=0):
    return datetime.datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}:00")


class RetroSessionHookTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="retro-session-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.state = self.base / "state"
        self.state.mkdir()
        (self.state / "retro-auto").write_text("on\n")
        self.home = self.base / "home"
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(self.state), "HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("RETRO_HEADLESS", None)

    def start(self, cwd, now=None):
        """Run the hook for a session in cwd at a fixed clock (09:00 unless given). Returns the commands it started."""
        with mock.patch.object(retro_session.subprocess, "Popen") as popen, \
                mock.patch.object(retro_session.sys, "stdin", io.StringIO(json.dumps({"cwd": cwd}))), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(retro_session.main(now or at(9)), 0)
        self.assertEqual(out.getvalue(), "")
        return [c.args[0] for c in popen.call_args_list]

    def test_the_first_session_of_a_slot_in_a_folder_starts_its_retro_in_the_background(self):
        folder = str(self.base / "work" / "app")
        started = self.start(folder)
        self.assertEqual(len(started), 1)
        self.assertEqual(started[0][1:], [LAUNCHER, "--under", folder])
        self.assertEqual(self.start(folder), [])  # the second session in the slot starts nothing
        self.assertEqual(len(self.start(str(self.base / "work" / "other"))), 1)  # another folder has its own slot

    def test_a_stamp_for_the_current_slot_blocks_the_start_but_the_same_fixture_starts_without_it(self):
        folder = str(self.base / "work" / "app")
        stamps = self.state / "retro-started"
        stamps.mkdir()
        stamp = stamps / retro_session.stamp_name(folder, DAY, 3)  # 09:00 is slot 3
        stamp.write_text("")
        self.assertEqual(self.start(folder), [])
        stamp.unlink()
        self.assertEqual(len(self.start(folder)), 1)

    def test_a_stamp_only_for_an_earlier_slot_starts_the_launcher_once_more(self):
        folder = str(self.base / "work" / "app")
        self.assertEqual(len(self.start(folder, at(1))), 1)
        self.assertEqual(len(self.start(folder, at(9))), 1)  # a new slot
        self.assertEqual(self.start(folder, at(10)), [])  # same slot as 09:00

    def test_slots_are_three_hours_wide_and_the_next_day_removes_the_old_days_stamps(self):
        folder = str(self.base / "work" / "app")
        self.assertEqual(len(self.start(folder, at(0))), 1)
        self.assertEqual(self.start(folder, at(2)), [])  # hours 0 and 2 share slot 0
        self.assertEqual(len(self.start(folder, at(3))), 1)
        self.assertEqual(len(self.start(folder, at(23))), 1)
        self.assertEqual(len(self.start(folder, at(0, "2026-12-06", 30))), 1)
        names = [p.name for p in (self.state / "retro-started").iterdir()]
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("2026-12-06-s0-"))

    def test_the_launchers_claims_of_today_survive_a_new_slot(self):
        stamps = self.state / "retro-started"
        stamps.mkdir()
        for claim in (f"{DAY}-project-acme-notes", f"{DAY}-meeting"):
            (stamps / claim).write_text("")
        self.assertEqual(len(self.start(str(self.base / "work" / "app"), at(12))), 1)
        self.assertTrue((stamps / f"{DAY}-project-acme-notes").exists())
        self.assertTrue((stamps / f"{DAY}-meeting").exists())

    def test_two_claims_for_the_same_slot_at_once_let_exactly_one_start(self):
        stamps = self.state / "retro-started"
        stamps.mkdir()
        barrier = threading.Barrier(8)
        results = []

        def claim():
            barrier.wait()
            results.append(retro_session.claim_slot(stamps, "/work/app", DAY, 3))

        threads = [threading.Thread(target=claim) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), [False] * 7 + [True])

    def test_the_home_folder_starts_the_launcher_without_under_and_so_does_a_link_to_it(self):
        link = self.base / "home-link"
        link.symlink_to(self.home)
        self.assertEqual(self.start(str(self.home))[0][1:], [LAUNCHER])
        self.assertEqual(self.start(str(link), at(12))[0][1:], [LAUNCHER])

    def test_a_folder_above_home_starts_nothing_while_a_project_folder_gets_its_realpath_under(self):
        project = self.home / "acme-notes"
        project.mkdir()
        self.assertEqual(self.start(str(self.base)), [])  # home's parent
        self.assertEqual(self.start("/"), [])
        self.assertEqual(self.start(str(project))[0][1:], [LAUNCHER, "--under", str(project)])

    def test_an_exception_while_starting_still_returns_zero_and_prints_nothing(self):
        err = io.StringIO()
        with mock.patch.object(retro_session.subprocess, "Popen", side_effect=OSError("boom")) as popen, \
                mock.patch.object(retro_session.sys, "stdin", io.StringIO(json.dumps({"cwd": str(self.base / "work")}))), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(err):
            self.assertEqual(retro_session.main(at(9)), 0)
        popen.assert_called_once()  # the start was reached, then failed
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))

    def test_a_project_that_became_due_after_yesterdays_meeting_is_picked_by_todays_meeting(self):
        loader = importlib.machinery.SourceFileLoader("retro_meeting_under_test", str(ROOT / "scripts" / "retro-meeting"))
        meet = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(meet)
        scan = self.state / "retros" / "2026-12-04" / "acme-notes" / "acme-notes.json"
        scan.parent.mkdir(parents=True)
        scan.write_text("{}")
        self.assertEqual(meet.unlisted_scans(self.state, discussed=set()), [scan])

    def test_nothing_starts_when_the_daily_retro_is_off_or_inside_a_headless_retro(self):
        folder = str(self.base / "work")
        (self.state / "retro-auto").unlink()
        self.assertEqual(self.start(folder), [])
        (self.state / "retro-auto").write_text("on\n")
        with mock.patch.dict(os.environ, {"RETRO_HEADLESS": "1"}):
            self.assertEqual(self.start(folder), [])
        self.assertEqual(len(self.start(folder)), 1)  # the same fixture starts without either block

    def test_stamps_from_earlier_days_are_removed(self):
        stamps = self.state / "retro-started"
        stamps.mkdir()
        (stamps / "2020-01-01-abc").write_text("")
        self.start(str(self.base / "work"))
        self.assertEqual(len(list(stamps.iterdir())), 1)
        self.assertFalse((stamps / "2020-01-01-abc").exists())

    def test_a_link_planted_as_the_stamp_folder_is_not_followed_and_nothing_is_deleted(self):
        target = self.base / "user-files"
        target.mkdir()
        (target / "keep.txt").write_text("keep")
        (self.state / "retro-started").symlink_to(target)
        self.assertEqual(self.start(str(self.base / "work" / "app")), [])
        self.assertEqual([p.name for p in target.iterdir()], ["keep.txt"])

    def test_a_folder_that_cannot_be_compared_with_home_starts_nothing_and_prints_nothing(self):
        import overlay
        with mock.patch.object(overlay, "is_home_or_above", return_value=True), \
                mock.patch("os.path.samestat", side_effect=FileNotFoundError("gone")):
            self.assertEqual(self.start(str(self.home)), [])
        self.assertEqual(len(self.start(str(self.home))), 1)  # same fixture starts once the folder is readable

    def test_a_broken_input_never_blocks_the_session(self):
        r = subprocess.run([sys.executable, str(ROOT / "hooks" / "retro_session.py")], input="not json",
                           capture_output=True, text=True, env=dict(os.environ, SOFTWARE_FACTORY_HOME=str(self.state)))
        self.assertEqual((r.returncode, r.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
