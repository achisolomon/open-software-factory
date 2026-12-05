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

    def test_the_command_line_appends_a_scan_and_reports_a_bad_file(self):
        path = self.state / "scan.json"
        path.write_text(json.dumps(scan()))
        self.assertEqual(self.store.main(["append", "--scan", str(path), "--kind", "daily"]), 0)
        self.assertEqual(len(list(self.store.read())), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.store.main(["append", "--scan", str(self.state / "missing.json"), "--kind", "now"]), 1)


if __name__ == "__main__":
    unittest.main()
