"""RF-04: running `retro-meeting assemble` again, after a crash or at the same time, leaves one set of meeting rows."""
import contextlib
import io
import json
import threading
import unittest
from unittest import mock

import test_retro_meeting as base

DAY = base.DAY


class RerunTests(base.MeetingTestCase):
    def setUp(self):
        super().setUp()
        self.old = self.kpi_store.append_commitment("2026-11-20", "software-developer", "Cut questions", "questions", "down", 20, "brain")
        self.meet.prepare(DAY, [self.scan_file("alpha"), self.scan_file("beta")], self.root, self.meeting, today=base.TODAY)
        (self.meeting / "work").mkdir(exist_ok=True)
        (self.meeting / "work" / "meeting.md").write_text(base.AssembleTests.LEAD)
        for role in ("team-lead", "software-architect", "software-developer"):
            self.meet.validate(self.meeting, role, json.dumps(base.reply()))

    def rows(self):
        return [json.loads(line) for line in (self.state / "kpi" / "meetings.jsonl").read_text().splitlines()]

    def assemble(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = self.meet.assemble(DAY, self.meeting)
        self.assertEqual(out.getvalue(), "")
        return result

    def test_a_second_assemble_adds_no_row_and_no_id_ends_in_2(self):
        self.assertEqual(self.assemble(), ("done", None))
        first = self.rows()
        self.assertEqual({r["type"] for r in first}, {"commitment", "close", "discussed"})
        self.assertEqual(sum(r["type"] == "discussed" for r in first), 2)
        self.assertEqual(self.assemble(), ("done", None))
        self.assertEqual(self.rows(), first)
        self.assertFalse([r for r in first if r["type"] == "commitment" and r["id"].endswith("-2")])

    def test_a_crash_after_the_commitments_then_a_rerun_gives_each_row_once_and_the_discussed_rows(self):
        store = self.state / "kpi" / "meetings.jsonl"
        before = store.read_bytes()
        with mock.patch.object(self.kpi_store, "mark_discussed", side_effect=RuntimeError("crash")):
            with self.assertRaises(RuntimeError):
                self.assemble()
        self.assertEqual(sum(r["type"] == "discussed" for r in self.rows()), 0)
        self.assemble()
        rows = self.rows()
        mine = [r["id"] for r in rows if r["type"] == "commitment" and r["day"] == DAY]
        self.assertEqual(len(mine), len(set(mine)))
        self.assertTrue(mine)
        self.assertFalse([i for i in mine if i.endswith("-2")])
        self.assertEqual(sum(r["type"] == "discussed" for r in rows), 2)
        self.assertEqual(sum(r["type"] == "close" and r["id"] == self.old["id"] for r in rows), 1)
        store.write_bytes(before)
        self.assemble()
        self.assertEqual(rows, self.rows())

    def test_overlapping_appends_of_the_same_commitment_leave_one_row_each_round(self):
        rounds, workers = 25, 4  # many rounds so a missing lock loses the race every run
        barrier = threading.Barrier(workers)
        errors = []

        def go(text):
            try:
                barrier.wait(timeout=10)
                self.kpi_store.append_commitment(DAY, "software-architect", text, "questions", "down", 5, "brain")
            except Exception as err:  # reported by the assertion below
                errors.append(err)

        for n in range(rounds):
            threads = [threading.Thread(target=go, args=(f"Cite section {n}",)) for _ in range(workers)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)
        self.assertEqual(errors, [])
        ids = [r["id"] for r in self.rows() if r["day"] == DAY and r["role"] == "software-architect"
               and r["type"] == "commitment"]
        self.assertEqual(ids, [f"c-20261205-software-architect-{i}" for i in range(1, rounds + 1)])


if __name__ == "__main__":
    unittest.main()
