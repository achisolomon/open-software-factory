"""Tests for scripts/session-kpis and hooks/session_kpis.py: one KPI row per session and day, from every session."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1] / "plugin"
SCRIPT = ROOT / "scripts" / "session-kpis"
sys.path.insert(0, str(ROOT / "hooks"))
import session_kpis as hook  # noqa: E402

NOW = 1796601600  # 2026-12-07T00:00:00Z
SESSION = "11111111-2222-3333-4444-555555555555"


def load():
    loader = importlib.machinery.SourceFileLoader("session_kpis_under_test", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def user(ts, text):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": text}}


def reply(ts, key, text, tokens, *tools):
    content = [{"type": "text", "text": text}, *tools]
    return {"type": "assistant", "timestamp": ts,
            "message": {"id": key, "content": content, "usage": {"input_tokens": tokens, "cache_read_input_tokens": 999}}}


def version(ts, number):
    return {"type": "attachment", "timestamp": ts, "attachment": {
        "type": "hook_success", "hookEvent": "SessionStart", "stdout": f"Software Factory plugin v{number} is loaded."}}


class SessionKpisTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="session-kpis-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(os.path.realpath(tmp.name))
        self.state, home = self.base / "state", self.base / "home"
        self.project = home / "acme-notes"
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("# Status\n")
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        self.state.mkdir()
        self.logs = home / ".claude" / "projects" / "acme"
        self.logs.mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(self.state), "HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        os.environ.pop("RETRO_HEADLESS", None)
        self.tool = load()

    def write(self, records, modified=NOW):
        path = self.logs / f"{SESSION}.jsonl"
        path.write_text("".join(json.dumps(dict(r, cwd=str(self.project))) + "\n" for r in records))
        os.utime(path, (modified, modified))

    def two_days(self):
        bash = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}
        return [version("2026-12-05T10:00:00Z", "0.12.2"), user("2026-12-05T10:00:01Z", "build the page"),
                reply("2026-12-05T10:30:00Z", "m1", "done", 100, bash),
                version("2026-12-06T09:00:00Z", "0.14.2"), user("2026-12-06T09:00:01Z", "no, that is wrong"),
                reply("2026-12-06T09:10:00Z", "m2", "fixed", 40)]

    def test_a_session_gets_one_row_per_day_with_that_days_version_and_values(self):
        self.write(self.two_days())
        log = self.state / "attention" / "prompts.jsonl"
        log.parent.mkdir()
        log.write_text("".join(json.dumps({"ts": "2026-12-06T09:05:00Z", "session_id": SESSION, "decision": d}) + "\n"
                               for d in ("owner", "cos-allow")))
        self.assertEqual(self.tool.sweep(NOW), 2)
        first, second = self.tool.read_rows()
        self.assertEqual([(r["day"], r["version"]) for r in (first, second)],
                         [("2026-12-05", "0.12.2"), ("2026-12-06", "0.14.2")])
        self.assertEqual((first["kpis"]["tokens"], first["kpis"]["tool_calls"], first["kpis"]["corrections"]), (100, 1, 0))
        self.assertIsNone(first["kpis"]["approval_prompts"])  # 0.12.2 kept no dialog log
        self.assertEqual((second["kpis"]["tokens"], second["kpis"]["corrections"], second["kpis"]["approval_prompts"]), (40, 1, 1))
        text = self.tool.rows_file().read_text()
        self.assertNotIn(str(self.base), text)
        self.assertNotIn("wrong", text)

    def test_an_unchanged_session_adds_nothing_and_a_longer_one_replaces_its_open_day(self):
        self.write(self.two_days())
        self.tool.sweep(NOW)
        self.assertEqual(self.tool.sweep(NOW), 0)
        self.write(self.two_days() + [reply("2026-12-06T23:00:00Z", "m3", "more", 5)], modified=NOW + 60)
        (self.state / "kpi" / "sessions.mark").write_text(str(NOW - 3600))  # the last sweep ran at 23:00 that day
        self.assertEqual(self.tool.sweep(NOW + 60), 1)
        self.assertEqual([r["kpis"]["tokens"] for r in self.tool.read_rows()], [100, 45])

    def test_a_second_sweep_at_the_same_time_leaves_the_work_to_the_first(self):
        import fcntl
        import overlay
        with overlay.open_append_safe(self.state / "kpi" / "sessions.lock") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            self.assertIsNone(self.tool.sweep(NOW))

    def test_csv_prints_one_line_per_row_under_a_header(self):
        self.write(self.two_days())
        self.tool.sweep(NOW)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.tool.main(["--csv"]), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0].split(",")[:5], ["day", "project_slug", "project_key", "session", "version"])
        self.assertEqual(len(lines), 3)

    def test_the_hook_starts_the_script_only_when_the_retro_is_on_and_not_inside_a_retro(self):
        def started():
            with mock.patch.object(hook.subprocess, "Popen") as popen:
                self.assertEqual(hook.main(), 0)
            return [c.args[0][1] for c in popen.call_args_list]
        self.assertEqual(started(), [])
        (self.state / "retro-auto").write_text("on\n")
        self.assertEqual(started(), [str(SCRIPT)])
        with mock.patch.dict(os.environ, {"RETRO_HEADLESS": "1"}):
            self.assertEqual(started(), [])
        with mock.patch.object(hook.subprocess, "Popen", side_effect=OSError("boom")):
            self.assertEqual(hook.main(), 0)


if __name__ == "__main__":
    unittest.main()
