"""RT-015: the KPI history store round-trips, imports once, skips corrupt lines and refuses a newer schema."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "plugin" / "scripts" / "kpi_store.py"


def load():
    loader = importlib.machinery.SourceFileLoader("kpi_store_under_test", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def scan(project="/work/Alpha", until="2026-12-04T10:00:00+00:00"):
    return {"project": project, "window": {"since": "2026-11-27T00:00:00+00:00", "until": until},
            "headline": {"ask_hits": 3, "corrections": 1},
            "scorecard": {"attention_min": {"value": 0.0}, "questions": {"value": 0},
                          "defects_per_pr": {"value": None, "why": "no mistakes.md"}}}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        self.store = load()

    def test_append_then_read_round_trips_with_nulls_kept_and_no_project_path(self):
        record = self.store.make_record(scan(), "daily")
        self.store.append(record)
        [back] = list(self.store.read())
        self.assertEqual(back, record)
        self.assertEqual(back["project_slug"], "alpha")
        self.assertIsNone(back["groups"]["quality"]["defects_per_pr"])
        self.assertEqual(back["groups"]["attention"]["attention_min"], 0.0)
        self.assertNotIn("/work", json.dumps(back))

    def test_read_filters_by_project_and_since(self):
        self.store.append(self.store.make_record(scan("/w/a", "2026-11-27T00:00:00+00:00"), "daily"))
        self.store.append(self.store.make_record(scan("/w/b", "2026-12-04T00:00:00+00:00"), "daily"))
        self.assertEqual([r["project_slug"] for r in self.store.read(project="b")], ["b"])
        self.assertEqual([r["project_slug"] for r in self.store.read(since="2026-12-01")], ["b"])

    def test_a_corrupt_line_is_skipped_with_a_warning_and_the_read_goes_on(self):
        self.store.append(self.store.make_record(scan(), "daily"))
        with open(self.store.store_file(), "a") as out:
            out.write("{not json\n[1]\n")
        self.store.append(self.store.make_record(scan("/w/b"), "daily"))
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            records = list(self.store.read())
        self.assertEqual(len(records), 2)
        self.assertIn("skipped corrupt line 2", err.getvalue())

    def test_a_hostile_line_with_a_wrong_type_is_skipped_not_a_crash(self):
        self.store.append(self.store.make_record(scan(), "daily"))
        hostile = [{"groups": {"attention": {"attention_min": "x"}}}, {"groups": {"attention": [1]}},
                   {"groups": {"attention": "text"}}, {"groups": {"attention": {"attention_min": True}}}]
        with open(self.store.store_file(), "a") as out:
            out.write("".join(json.dumps(h) + "\n" for h in hostile))
            out.write('{"groups": {"attention": {"attention_min": NaN}}}\n{"groups": {"cost": {"x": Infinity}}}\n')
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            records = list(self.store.read())
        self.assertEqual(len(records), 1)
        self.assertEqual(err.getvalue().count("skipped corrupt line"), 6)

    def test_the_read_is_capped_and_a_cut_last_line_is_skipped(self):
        self.store.append(self.store.make_record(scan(), "daily"))
        line = json.dumps(self.store.make_record(scan("/w/b"), "daily")) + "\n"
        with mock.patch.object(self.store.overlay, "READ_CAP", len(line) + 10):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(len(list(self.store.read())), 1)

    def test_a_link_in_place_of_the_store_reads_as_empty_and_is_never_appended_to(self):
        victim = self.state / "elsewhere.jsonl"
        victim.write_text(json.dumps(self.store.make_record(scan(), "daily")) + "\n")
        self.store.store_file().parent.mkdir(parents=True)
        self.store.store_file().symlink_to(victim)
        self.assertEqual(list(self.store.read()), [])
        with self.assertRaises(OSError):
            self.store.append(self.store.make_record(scan(), "daily"))
        self.assertEqual(victim.read_text().count("\n"), 1)

    def test_a_store_written_by_a_newer_schema_is_refused_for_write(self):
        path = self.store.store_file()
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"schema": 2, "groups": {}}) + "\n")
        with self.assertRaises(self.store.StoreError):
            self.store.append(self.store.make_record(scan(), "daily"))
        self.assertEqual(path.read_text().count("\n"), 1)

    def test_import_adds_each_history_row_once(self):
        rows = [dict(scan("/w/a"), since="2026-11-27T00:00:00+00:00", until="2026-12-04T10:00:00+00:00", kind="now"),
                dict(scan("/w/a"), since="x", until="2026-11-27T10:00:00+00:00")]
        for row in rows:
            row.pop("window")
        (self.state / "retro-metrics.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.assertEqual(self.store.import_history(), 2)
        self.assertEqual(self.store.import_history(), 0)
        records = list(self.store.read())
        self.assertEqual([r["kind"] for r in records], ["now", "daily"])
        self.assertEqual(records[0]["groups"]["attention"]["approval_prompts"], 3)

    def commit(self, day="2026-12-05", role="software-developer", text="Cut questions", kpi="questions"):
        return self.store.append_commitment(day, role, text, kpi, "down", 10, "brain")

    def ids(self):
        return [r["id"] for r in self.store.read_meeting_rows() if r["type"] == "commitment"]

    def test_the_same_commitment_twice_is_stored_once_and_returns_the_stored_row(self):
        first = self.commit()
        self.assertEqual(self.commit(), dict(first, schema=1))
        self.assertEqual(self.ids(), ["c-20261205-software-developer-1"])

    def test_a_different_text_for_one_role_and_day_is_a_real_second_commitment(self):
        self.commit()
        self.commit(text="Name the facts file")
        self.assertEqual(self.ids(), ["c-20261205-software-developer-1", "c-20261205-software-developer-2"])

    def test_a_different_kpi_or_day_is_not_a_duplicate(self):
        self.commit()
        self.commit(kpi="attention_min")
        self.commit(day="2026-12-06")
        self.assertEqual(len(self.ids()), 3)

    def test_closing_an_id_twice_and_marking_a_pair_twice_give_one_row_each(self):
        row = self.commit()
        for _ in range(2):
            self.store.close_commitment(row["id"], "kept")
            self.store.mark_discussed("2026-12-05", "alpha")
        types = [r["type"] for r in self.store.read_meeting_rows()]
        self.assertEqual((types.count("close"), types.count("discussed")), (1, 1))
        self.store.mark_discussed("2026-12-05", "beta")
        self.store.mark_discussed("2026-12-06", "alpha")
        self.assertEqual(len(self.store.read_discussed()), 3)

    def test_the_lock_file_is_private_and_stays_out_of_the_stream(self):
        self.commit()
        lock = self.state / "kpi" / "meetings.lock"
        self.assertEqual(lock.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(self.store.read_meeting_rows()), 1)

    def test_the_command_line_appends_a_scan_and_reports_a_bad_file(self):
        path = self.state / "scan.json"
        path.write_text(json.dumps(scan()))
        self.assertEqual(self.store.main(["append", "--scan", str(path), "--kind", "daily"]), 0)
        self.assertEqual(len(list(self.store.read())), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.store.main(["append", "--scan", str(self.state / "missing.json"), "--kind", "now"]), 1)


if __name__ == "__main__":
    unittest.main()
