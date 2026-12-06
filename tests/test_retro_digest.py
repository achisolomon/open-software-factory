"""RT-010: the daily digest. No mail is ever sent: the headless claude call is faked."""
import datetime
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "plugin" / "scripts"
DAY, EARLIER = "2026-12-04", "2026-11-27"
ENABLED = {"enabled": True, "to": ["one@example.com", "two@example.com"]}
# build and preview print the digest path; keep it off stdout so CI's last line stays "OK".
_QUIET = mock.patch("sys.stdout", new_callable=io.StringIO)


def setUpModule():
    _QUIET.start()


def tearDownModule():
    _QUIET.stop()


def load(name):
    loader = importlib.machinery.SourceFileLoader(f"{name}_under_test", str(SCRIPTS / name))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def scan(project, attention, questions=2):
    return {"project": project, "headline": {}, "scorecard": {
        "attention_min": {"value": attention}, "questions": {"value": questions},
        "avoidable_share": {"value": None, "why": "no questions"},
        "tokens_per_pr": {"value": {"input": 10, "output": 5}},
        "time_to_done_h": {"value": {"median": 30.0, "p90": 30.0, "n": 1}}}}


class DigestTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        env = mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(self.state),
                                           "CLAUDE_PROJECTS_DIR": str(self.state / "no-sessions")})  # the word list finds no real project
        env.start()
        self.addCleanup(env.stop)
        self.digest = load("retro-digest")
        self.claude_calls, self.guard_lines, self.claude_error = [], ["allowed", "sent"], None
        self.claude = mock.patch.object(self.digest.subprocess, "run", side_effect=self.fake_claude)
        self.run = self.claude.start()
        self.addCleanup(self.claude.stop)
        self.guard = mock.patch.object(self.digest.approval_ledger, "unguarded_folders", return_value=[])  # the owner's denyWrite is set
        self.unguarded = self.guard.start()
        self.addCleanup(self.guard.stop)

    def fake_claude(self, argv, **kwargs):
        """The headless call: records it, and writes the lines the guard hook would write for its run."""
        self.claude_calls.append({"argv": argv, **kwargs})
        if self.claude_error:
            raise self.claude_error
        run_id = kwargs["env"]["RETRO_DIGEST_SEND"]
        if self.guard_lines:
            (self.state / "approvals" / f"digest-send-{run_id}.verdict").write_text("\n".join(self.guard_lines) + "\n")
        return mock.Mock(returncode=0, stdout=json.dumps({"usage": {"input_tokens": 3, "output_tokens": 4}}))

    def put_scan(self, slug, scan_, day=DAY):
        """The scan's KPI record in the store: the digest reads the store only (RT-015)."""
        window = {"since": f"{day}T00:00:00+00:00", "until": f"{day}T10:00:00+00:00"}
        kpi_store = self.digest.kpi_store
        kpi_store.append(kpi_store.make_record(dict(scan_, window=window), "daily"))

    def put_report(self, text, day=DAY):
        folder = self.state / "retros" / day / "cross-project"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "retro.md").write_text(text)

    def put_earlier_digest(self):
        self.put_scan("a", scan("/p/a", 20.0), EARLIER)

    def settings(self, data, mode=0o600):
        """The owner's email file: <state>/approvals/email.json, private to the user like the approvals ledger."""
        folder = self.state / "approvals"
        folder.mkdir(mode=0o700, exist_ok=True)
        (folder / "email.json").write_text(json.dumps(data))
        (folder / "email.json").chmod(mode)

    def page(self):
        self.digest.main(["build", "--day", DAY])
        return (self.state / "digest" / DAY / "digest.html").read_text()

    def log_text(self):
        path = self.state / "retro.log"
        return path.read_text() if path.exists() else ""


class PreviewAndHtmlTests(DigestTestCase):
    def setUp(self):
        super().setUp()
        self.put_earlier_digest()
        self.put_scan("a", scan("/p/a", 10.0))
        self.put_scan("b", scan("/p/b", 5.0))
        self.put_report("# Report\nAll fine.")

    def test_preview_writes_one_html_file_and_uses_no_mail_no_subprocess(self):
        out = self.state / "out.html"
        code = self.digest.main(["preview", "--out", str(out)])
        self.assertEqual(code, 0)
        self.assertTrue(out.is_file())
        self.run.assert_not_called()
        self.assertFalse((self.state / "digest" / DAY).exists(), "a preview must not become the next last period")

    def test_html_has_the_four_group_headings_in_order_for_the_scorecard_and_the_charts(self):
        headings = re.findall(r"<h3>(\w+)</h3>", self.page())
        self.assertEqual(headings, ["Attention", "Quality", "Cost", "Speed"] * 2)

    def test_html_shows_this_period_last_period_arrow_and_why_not_measured(self):
        page = self.page()
        self.assertRegex(page, r"Owner attention \(minutes\)</td><td [^>]*>15</td><td [^>]*>20</td><td [^>]*>down</td>")
        self.assertIn("n/m (no questions)", page)
        self.assertIn("n/m (not measured)", page)

    def test_first_digest_says_so_when_there_is_no_earlier_period(self):
        (self.state / "kpi" / "history.jsonl").write_text("")
        self.put_scan("a", scan("/p/a", 10.0))
        self.assertIn("first digest", self.page())

    def test_html_holds_no_svg_image_script_url_link_or_address(self):
        page = self.page().lower()
        for forbidden in ("<svg", "<img", "<script", "url(", "http://", "https://", "@"):
            self.assertNotIn(forbidden, page)

    def test_html_escapes_the_report_text(self):
        self.put_report("<b>x</b>")
        page = self.page()
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)

    def test_counts_add_up_across_projects_and_ratios_average(self):
        self.put_scan("a", dict(scan("/p/a", 10.0), scorecard=dict(scan("/p/a", 10.0)["scorecard"],
                                                                   avoidable_share={"value": 0.5})))
        self.put_scan("b", dict(scan("/p/b", 5.0), scorecard=dict(scan("/p/b", 5.0)["scorecard"],
                                                                  avoidable_share={"value": 1.0})))
        _earlier, snap = self.digest.load_periods(self.state, DAY)
        self.assertEqual(snap["groups"]["attention"]["attention_min"], 15.0)
        self.assertEqual(snap["groups"]["attention"]["avoidable_share"], 0.75)


    def test_the_first_line_under_the_title_is_the_four_headline_numbers_with_their_arrows(self):
        line = "Attention 15 min (down from 20) | Quality n/m | Cost 15 tokens (same) | Speed 30 h (same)"
        self.assertIn(f"<h1>Retro digest {DAY}</h1><p><b>{line}</b></p>", self.page())
        _snap, _page, plain = self.digest.render(self.state, DAY)
        self.assertEqual(plain.splitlines()[:2], [f"Retro digest {DAY}", line])

    def test_the_headline_says_first_digest_when_there_is_no_earlier_period(self):
        (self.state / "kpi" / "history.jsonl").write_text("")
        self.put_scan("a", scan("/p/a", 10.0))
        self.assertIn("Attention 10 min (first digest)", self.page())

    def test_the_trend_has_one_value_per_day_for_30_days_and_a_day_with_no_data_is_a_gap_not_a_zero(self):
        attention = self.digest.trend_series(DAY)[0]
        self.assertEqual(len(attention["values"]), 30)
        self.assertEqual((attention["dates"][0], attention["dates"][-1]), ("2026-11-05", DAY))
        self.assertEqual((attention["values"][-1], attention["values"][-1 - 7]), (15.0, 20.0))
        self.assertEqual(attention["values"].count(None), 28)
        self.assertNotIn(0, attention["values"])

    def test_the_html_trend_shows_grey_gaps_dated_labels_better_direction_and_the_change_over_7_days(self):
        trend = self.page().split("<h2>Trend")[1]
        self.assertIn("Owner attention (minutes): down is better", trend)
        for date in ("2026-11-05", "2026-11-20", DAY):
            self.assertIn(f">{date}</td>", trend)
        self.assertIn("Today 15 min, 7 days ago 20: down 5", trend)
        self.assertEqual(trend.count("background:#ccc"), 3 * 28)  # attention, cost and speed charts; quality has no data

    def test_the_plain_text_trend_is_a_sparkline_row_with_gaps_dates_and_the_change(self):
        _snap, _page, plain = self.digest.render(self.state, DAY)
        self.assertIn(f"Owner attention (minutes), down is better: 2026-11-05 {'·' * 22}█{'·' * 6}▆ {DAY}", plain)
        self.assertIn("  Today 15 min, 7 days ago 20: down 5", plain)
        self.assertEqual(plain.splitlines()[0], f"Retro digest {DAY}")

    def test_a_zero_is_drawn_as_a_value_and_a_missing_day_as_a_gap(self):
        self.assertEqual(self.digest.sparkline([0, None, 5]), "▁·█")
        self.assertIn("background:#3b7ddd", self.digest.bars([0]))
        self.assertIn("background:#ccc", self.digest.bars([None]))

    def test_the_change_says_not_measured_when_there_is_no_value_7_days_ago_or_today(self):
        self.assertEqual(self.digest.change_text({"unit": "min", "values": [None] * 29 + [6.0]}),
                         "Today 6 min, 7 days ago n/m")
        self.assertEqual(self.digest.change_text({"unit": "min", "values": [4.0] + [None] * 29}), "Today n/m")

    def test_the_trend_skips_a_kpi_whose_values_are_all_not_measured(self):
        trend = self.page().split("<h2>Trend")[1]
        self.assertIn("Owner attention (minutes)", trend)
        self.assertNotIn("Plain accepts", trend)
        self.assertNotIn("Interventions", trend)
        self.assertIn("<h3>Quality</h3><p>n/m</p>", trend)


class LinkTests(DigestTestCase):
    """#454: a link planted in the state folder is never followed by a write or a read."""

    def setUp(self):
        super().setUp()
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        self.outside = Path(outside.name)  # a folder the state folder must never reach through a link
        self.put_scan("a", scan("/p/a", 10.0))
        self.put_report("# Report\nAll fine.")

    def outside_names(self):
        return sorted(p.name for p in self.outside.iterdir())

    def test_the_store_append_refuses_a_linked_file_and_a_linked_folder(self):
        record = self.digest.kpi_store.make_record(dict(scan("/p/b", 1.0), window={"since": "x", "until": DAY}), "daily")
        store = self.state / "kpi" / "history.jsonl"
        store.unlink()
        target = self.outside / "target.jsonl"
        store.symlink_to(target)
        with self.assertRaises(OSError):
            self.digest.kpi_store.append(record)
        store.unlink()
        (self.state / "kpi").rename(self.state / "kpi-real")
        (self.state / "kpi").symlink_to(self.outside)
        with self.assertRaises(OSError):
            self.digest.kpi_store.append(record)
        self.assertEqual(self.outside_names(), [])

    def test_build_refuses_a_linked_day_folder_and_replaces_a_linked_html_file(self):
        (self.state / "digest").mkdir()
        (self.state / "digest" / DAY).symlink_to(self.outside)
        self.assertEqual(self.digest.main(["build", "--day", DAY]), 1)
        self.assertEqual(self.outside_names(), [])
        (self.state / "digest" / DAY).unlink()
        (self.state / "digest" / DAY).mkdir()
        victim = self.outside / "victim.txt"
        victim.write_text("keep")
        (self.state / "digest" / DAY / "digest.html").symlink_to(victim)
        self.assertEqual(self.digest.main(["build", "--day", DAY]), 0)
        self.assertEqual(victim.read_text(), "keep")
        self.assertIn("<html>", (self.state / "digest" / DAY / "digest.html").read_text())

    def test_preview_does_not_write_through_a_linked_preview_file(self):
        (self.state / "digest").mkdir()
        victim = self.outside / "victim.txt"
        victim.write_text("keep")
        (self.state / "digest" / "preview.html").symlink_to(victim)
        self.assertEqual(self.digest.main(["preview", "--day", DAY]), 0)
        self.assertEqual(victim.read_text(), "keep")

    def test_a_planted_sent_marker_is_never_written_through(self):
        self.settings(ENABLED)
        victim = self.outside / "victim.txt"
        (self.state / "digest" / DAY).mkdir(parents=True)
        (self.state / "digest" / DAY / "sent.json").symlink_to(victim)
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertFalse(victim.exists())
        self.run.assert_not_called()

    def test_a_linked_report_is_not_read_into_the_digest(self):
        secret = self.outside / "secret.md"
        secret.write_text("OUTSIDE-FILE-TEXT")
        (self.state / "retros" / DAY / "cross-project" / "retro.md").unlink()
        (self.state / "retros" / DAY / "cross-project" / "retro.md").symlink_to(secret)
        self.assertNotIn("OUTSIDE-FILE-TEXT", self.page())

    def test_a_linked_report_folder_is_not_read_into_the_digest(self):
        (self.outside / "retro.md").write_text("OUTSIDE-FILE-TEXT")
        (self.state / "retros" / DAY / "cross-project" / "retro.md").unlink()
        (self.state / "retros" / DAY / "cross-project").rmdir()
        (self.state / "retros" / DAY / "cross-project").symlink_to(self.outside)
        self.assertNotIn("OUTSIDE-FILE-TEXT", self.page())

    def test_a_linked_meeting_folder_does_not_put_its_minutes_in_the_digest(self):
        (self.outside / "status.json").write_text(json.dumps({"state": "done", "reason": None}))
        (self.outside / "minutes.md").write_text("## What was discussed\nOUTSIDE-FILE-TEXT\n")
        (self.state / "retros" / DAY / "_meeting").symlink_to(self.outside)
        self.assertEqual(self.digest.main(["build", "--day", DAY]), 1)  # reads as running: refused, nothing leaks


class SendTests(DigestTestCase):
    def setUp(self):
        super().setUp()
        self.put_scan("a", scan("/p/a", 10.0))
        self.put_report("# Report\nAll fine.")

    def test_send_does_nothing_without_an_email_block_or_when_not_enabled(self):
        self.assertEqual(self.digest.main(["send", "--now"]), 0)  # no email.json at all
        for data in ({}, {"to": ["y"]}, {"enabled": False, "to": ["y"]}, {"enabled": "true", "to": ["y"]}):
            self.settings(data)
            self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.run.assert_not_called()

    def test_an_email_block_in_retro_settings_is_ignored_because_a_session_can_write_that_file(self):
        (self.state / "retro-settings.json").write_text(json.dumps({"email": ENABLED}))
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.run.assert_not_called()

    def make_factory_project(self, name, scanned=True):
        """A factory project folder, known to the history; with a scan file in the day's folder when scanned."""
        project = self.state / "work" / name
        (project / "docs" / "factory").mkdir(parents=True)
        (project / "docs" / "factory" / "status.md").write_text("# Status\n")
        with open(self.state / "retro-metrics.jsonl", "a") as history:
            history.write(json.dumps({"project": str(project)}) + "\n")
        if scanned:
            scan_file = self.state / "retros" / DAY / name / f"{name}.json"
            scan_file.parent.mkdir(parents=True)
            scan_file.write_text(json.dumps({"project": str(project)}))
        return project

    def sent(self):
        return len(self.claude_calls)

    def test_the_name_of_a_factory_project_of_the_day_is_allowed_in_the_mail(self):  # 456
        self.make_factory_project("globex-app")
        self.put_report("# Report\nglobex-app had fewer questions.")
        self.settings(ENABLED)
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertEqual(self.sent(), 1)

    def test_a_private_word_a_path_and_a_project_not_in_the_report_still_block_the_send(self):  # 456
        self.make_factory_project("globex-app")
        self.make_factory_project("initech-api", scanned=False)  # known, but not in the day's report
        (self.state / "private-words.txt").write_text("Umbrella\n")
        self.settings(ENABLED)
        cases = {"word": "Umbrella shipped late.", "other project": "initech-api shipped late.",
                 "path": "see /Use" + "rs/jane/work"}  # split: no home path in this file
        for label, text in cases.items():
            with self.subTest(label):
                self.put_report("# Report\nglobex-app fine. " + text)
                self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.assertEqual(self.sent(), 0)
        self.assertIn("project name", self.log_text())

    def test_send_refuses_when_the_sandbox_may_write_the_approvals_folder(self):
        self.settings(ENABLED)
        self.unguarded.return_value = [self.state / "approvals"]
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.run.assert_not_called()
        self.assertIn("denyWrite", self.log_text())

    def test_send_refuses_more_than_three_recipients_and_bad_addresses(self):
        for to in (["a", "b", "c", "d"], [], "one", ["ok", 5], ["x\r\nBcc: y"]):
            with self.subTest(to=to):
                self.settings(dict(ENABLED, to=to))
                self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.run.assert_not_called()
        self.settings(dict(ENABLED, to=["a", "b", "c"]))
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertEqual(self.sent(), 1)

    def test_the_limit_of_three_counts_addresses_not_list_entries(self):
        for to in (["a, b, c, d"], ["a;b", "c,d"], ["a", "b", "c;d"]):
            with self.subTest(to=to):
                self.settings(dict(ENABLED, to=to))
                self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.run.assert_not_called()

    def test_joined_addresses_in_one_entry_are_sent_as_separate_recipients(self):
        self.settings(dict(ENABLED, to=["a@example.com; b@example.com"]))
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertEqual(json.loads(self.claude_calls[0]["input"].split("\n", 1)[1])["to"],
                         ["a@example.com", "b@example.com"])

    def test_send_refuses_an_email_file_that_is_loose_or_a_link(self):
        self.settings(ENABLED, mode=0o666)
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        real = self.state / "real.json"
        real.write_text(json.dumps(ENABLED))
        real.chmod(0o600)
        (self.state / "approvals" / "email.json").unlink()
        (self.state / "approvals" / "email.json").symlink_to(real)
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.run.assert_not_called()

    def test_a_day_claimed_by_another_run_is_not_sent_again(self):
        self.settings(ENABLED)
        with mock.patch.object(self.digest, "claim_day", return_value=False):
            self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.run.assert_not_called()
        self.assertTrue(self.digest.claim_day(self.state / "digest" / DAY))
        self.assertFalse(self.digest.claim_day(self.state / "digest" / DAY))

    def test_the_marker_exists_before_the_call_starts(self):
        self.settings(ENABLED)
        marker = self.state / "digest" / DAY / "sent.json"
        seen = []
        original = self.fake_claude
        self.run.side_effect = lambda argv, **kw: (seen.append(marker.exists()), original(argv, **kw))[1]
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertEqual(seen, [True])
        self.assertTrue(marker.exists())

    def assert_failed_send(self, reason):
        """The send failed: exit 1, the marker released, the HTML kept, `send-failed <reason>` logged, no retry."""
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.assertFalse((self.state / "digest" / DAY / "sent.json").exists())
        self.assertIn("<h1>Retro digest", (self.state / "retros" / DAY / "digest-unsent.html").read_text())
        self.assertIn(f"send-failed {reason}", self.log_text())
        self.assertEqual(self.sent(), 1)
        self.assertEqual(list((self.state / "approvals").glob("digest-send-*")), [], "the run files are removed")

    def test_a_file_planted_during_a_call_that_sent_keeps_the_marker_and_is_not_sent_again(self):
        outside = tempfile.TemporaryDirectory()  # the parent must exist and sit outside the state folder
        self.addCleanup(outside.cleanup)
        parent = Path(os.path.realpath(outside.name))
        patch = mock.patch.object(self.digest.overlay, "HEADLESS_PARENT", str(parent))
        patch.start()
        self.addCleanup(patch.stop)

        def plant_then_answer(argv, **kwargs):
            (parent / ".mcp.json").write_text("{}")
            return self.fake_claude(argv, **kwargs)

        self.run.side_effect = plant_then_answer
        self.settings(ENABLED)
        self.assertEqual(self.digest.main(["send", "--now"]), self.digest.FLAGGED_EXIT)
        self.assertTrue((self.state / "digest" / DAY / "sent.json").exists())
        self.assertIn("sent, then cwd-planted-after", self.log_text())
        self.assertNotIn("send-failed", self.log_text())
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertEqual(self.sent(), 1)

    def test_a_guard_denial_keeps_the_digest_and_releases_the_marker(self):
        self.settings(ENABLED)
        self.guard_lines = ["denied: the recipients are not the owner's list"]
        self.assert_failed_send("denied: the recipients are not the owner's list")

    def test_a_guard_that_never_answered_is_a_failed_send(self):
        self.settings(ENABLED)
        self.guard_lines = []
        self.assert_failed_send("no-answer-from-the-guard")

    def test_a_connector_error_after_the_guard_allowed_is_a_failed_send(self):
        self.settings(ENABLED)
        self.guard_lines = ["allowed", "send-failed"]
        self.assert_failed_send("not-sent")

    def test_a_timeout_and_a_missing_claude_are_failed_sends(self):
        self.settings(ENABLED)
        self.claude_error = self.digest.subprocess.TimeoutExpired("claude", 1)
        self.assert_failed_send("timeout")
        self.claude_error = FileNotFoundError("claude")
        (self.state / "retros" / DAY / "digest-unsent.html").unlink()
        self.claude_calls.clear()
        self.assert_failed_send("no-claude")

    def test_any_other_exception_during_the_send_also_releases_the_marker(self):
        self.settings(ENABLED)
        self.claude_error = RuntimeError("boom")
        self.assert_failed_send("RuntimeError")

    def test_send_refuses_a_report_with_a_home_path_and_logs_the_kind_not_the_text(self):
        self.settings(ENABLED)
        self.put_report("see /Users/someone/secret-project for details")
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.run.assert_not_called()
        self.assertIn("home path", self.log_text())
        self.assertNotIn("someone", self.log_text())

    def test_send_refuses_a_report_with_a_secret_before_it_starts_the_call(self):
        self.settings(ENABLED)
        self.put_report("token ghp_" + "a" * 30)
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.run.assert_not_called()
        self.assertIn("token", self.log_text())

    def test_send_makes_one_argv_call_with_the_send_tool_only_and_the_prepared_mail_on_stdin_once_a_day(self):
        self.settings(ENABLED)
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        call = self.claude_calls[0]
        argv = call["argv"]
        self.assertIsInstance(argv, list)
        self.assertNotIn("shell", call)
        self.assertEqual(argv[argv.index("--allowedTools") + 1], "mcp__claude_ai_Gmail__send_message")
        self.assertTrue({"Bash", "Read", "Write", "Edit", "WebFetch", "WebSearch"} <= set(argv[argv.index("--disallowedTools"):]))
        self.assertGreater(call["timeout"], 0)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "")
        self.assertTrue({"Glob", "Grep", "Agent", "Task", "NotebookEdit"} <= set(argv[argv.index("--disallowedTools"):]))
        # the guard loads as a hook of the plugin, which --plugin-dir brings in even with project-only settings
        plugin = Path(argv[argv.index("--plugin-dir") + 1])
        self.assertIn("gmail_send_guard.py", (plugin / "hooks" / "hooks.json").read_text())
        self.assertNotIn("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", call["env"])
        self.assertNotIn("CLAUDECODE", call["env"])
        self.assertEqual(call["env"]["RETRO_HEADLESS"], "1")  # agent_env of retro-daily
        mail = json.loads(call["input"].split("\n", 1)[1])
        self.assertEqual(mail["to"], ["one@example.com", "two@example.com"])
        self.assertEqual(mail["subject"], f"Retro digest {DAY}")
        self.assertTrue(mail["body"].startswith(f"Retro digest {DAY}\nAttention "), "the KPI line comes first")
        self.assertIn("<h1>Retro digest", mail["htmlBody"])
        self.assertIn("sent, tokens in 3 out 4", self.log_text())
        self.assertFalse((self.state / "retros" / DAY / "digest-unsent.html").exists())
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertEqual(self.sent(), 1)

    def test_the_prepared_hashes_match_the_mail_and_the_run_files_are_private(self):
        self.settings(ENABLED)
        seen = {}
        original = self.fake_claude

        def look(argv, **kwargs):
            run_id = kwargs["env"]["RETRO_DIGEST_SEND"]
            prepared = self.state / "approvals" / f"digest-send-{run_id}.json"
            seen["mode"] = prepared.stat().st_mode & 0o777
            seen["hashes"] = json.loads(prepared.read_text())
            return original(argv, **kwargs)

        self.run.side_effect = look
        self.digest.main(["send", "--now"])
        mail = json.loads(self.claude_calls[0]["input"].split("\n", 1)[1])
        sha = self.digest.gmail_send_guard.sha256
        self.assertEqual(seen["mode"], 0o600)
        self.assertEqual(seen["hashes"], {f: sha(mail[f]) for f in ("subject", "body", "htmlBody")})

    def test_send_without_now_waits_for_a_digest_of_today(self):
        self.settings(ENABLED)
        self.assertEqual(self.digest.main(["send"]), 0)
        self.run.assert_not_called()


class DailyLauncherTests(unittest.TestCase):
    def test_a_digest_failure_leaves_one_log_line_and_raises_nothing(self):
        daily = load("retro-daily")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "retro.log"
            with mock.patch.object(daily.subprocess, "run", side_effect=OSError("no")):
                self.assertIsNone(daily.run_digest(Path(tmp), log))
            self.assertEqual(log.read_text(), "retro: digest build failed: OSError\n")

    def test_a_mail_sent_with_a_planted_file_returns_a_word_for_retro_failed(self):
        daily = load("retro-daily")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "retro.log"
            with mock.patch.object(daily.subprocess, "run", side_effect=[mock.Mock(returncode=0), mock.Mock(returncode=3)]):
                self.assertEqual(daily.run_digest(Path(tmp), log), "digest-cwd-planted")

    def test_a_good_run_appends_its_scan_to_the_kpi_store_and_a_store_failure_changes_no_result(self):
        daily = load("retro-daily")
        with tempfile.TemporaryDirectory() as tmp:
            log, run_dir = Path(tmp) / "retro.log", Path(tmp) / "run"
            failed = mock.Mock(returncode=1)
            run_dir.mkdir()
            (run_dir / "alpha.json").write_text("{}")  # RF-09: the row is stored whenever the scan file exists
            with mock.patch.object(daily, "run_agent", return_value=None), \
                    mock.patch.object(daily.subprocess, "run", return_value=failed) as run:
                self.assertIsNone(daily.run_project(Path(tmp), Path(tmp), run_dir, {}, "alpha", log))
            command = run.call_args[0][0]
            self.assertEqual([Path(command[1]).name, *command[2:4]], ["kpi_store.py", "append", "--scan"])
            self.assertIn("kpi store append failed for alpha", log.read_text())

    def test_setup_prints_the_owner_steps_with_placeholders_only(self):
        digest = load("retro-digest")
        self.assertIn("Gmail connector", digest.SETUP)
        for gone in ("app password", "Keychain", "security add", "smtp", '"from"'):
            self.assertNotIn(gone, digest.SETUP.replace("No password and no app password", ""))
        self.assertIn("approvals/email.json", digest.SETUP)
        self.assertIn("denyWrite", digest.SETUP)
        self.assertNotRegex(digest.SETUP, r"[\w.+-]+@[\w-]+\.")


MINUTES = """# Retro meeting 2026-12-04
Heard: team-lead, software-developer. Not heard: none. Projects discussed: 2.
## What was discussed
The developer saw fewer questions. Attention fell most.

Last commitments: kept 1, missed 0, no data 0.

| Agent | Commitment | KPI | Then | Now | Outcome |
|---|---|---|---|---|---|
| software-developer | Name the facts file | questions | 4 | 2 | kept |
## What issues were found
1. Briefs miss the facts file.
## How the agents will improve for the next iteration
| Agent | Improvement | KPI | Expected move | Carrier (overlay id, brain note, owner) | Status |
|---|---|---|---|---|---|
| software-developer | Name the facts file in every brief. | questions | down | brain | commitment only |
"""


class ScorecardRowsTests(DigestTestCase):
    """Daily rows only in the day scorecard, the newest row as a fallback, and a week section (F-1, RF-15)."""
    NEXT = "2026-12-05"

    def put_week(self, project, attention, until=DAY):
        end = datetime.date.fromisoformat(until)
        window = {"since": f"{end - datetime.timedelta(days=7)}T10:00:00+00:00", "until": f"{until}T10:00:00+00:00"}
        store = self.digest.kpi_store
        store.append(store.make_record(dict(scan(project, attention), window=window), "week"))

    def put_bad_week(self):
        """A week row whose `until` is not a date."""
        store = self.digest.kpi_store
        bad = store.make_record(dict(scan("/p/a", 99.0), window={"since": "x", "until": "garbage"}), "week")
        bad["until"] = "garbage"
        store.append(bad)

    def attention_cell(self, page, section="Scorecard"):
        body = page.split(f"<h2>{section}</h2>")[1]
        return re.search(r"Owner attention \(minutes\)</td><td [^>]*>([^<]*)</td><td [^>]*>([^<]*)</td>", body).groups()

    def test_a_week_row_on_the_same_day_does_not_replace_the_daily_numbers_in_the_scorecard(self):
        self.put_scan("a", scan("/p/a", 10.0))
        self.put_week("/p/a", 70.0)
        self.assertEqual(self.attention_cell(self.page())[0], "10")

    def test_last_period_of_the_meeting_reads_the_daily_numbers_not_the_week_row(self):
        self.put_scan("a", scan("/p/a", 10.0))
        self.put_week("/p/a", 70.0)
        last = load("retro-meeting").last_period(list(self.digest.kpi_store.read()), self.NEXT)
        self.assertEqual(last["attention"]["attention_min"], 10.0)

    def test_a_day_with_no_row_falls_back_to_the_projects_newest_row_labelled_as_of(self):
        self.put_scan("a", scan("/p/a", 10.0), "2026-12-05")
        self.digest.main(["build", "--day", "2026-12-06"])
        page = (self.state / "digest" / "2026-12-06" / "digest.html").read_text()
        self.assertIn("<p>1 project(s) this period.</p>", page)
        self.assertIn("<p>as of 2026-12-05</p>", page)
        self.assertEqual(self.attention_cell(page)[0], "10")
        for label in (r"Tokens per PR", r"Time to done \(hours\)"):
            self.assertNotRegex(page.split("<h2>Scorecard</h2>")[1], label + r"</td><td [^>]*>n/m")
        self.assertRegex(page, r"Questions asked</td><td [^>]*>2</td>")

    def test_a_row_older_than_the_lookback_is_not_used(self):
        self.put_scan("a", scan("/p/a", 10.0), "2026-11-20")
        self.digest.main(["build", "--day", "2026-12-06"])
        page = (self.state / "digest" / "2026-12-06" / "digest.html").read_text()
        self.assertIn("<p>0 project(s) this period.</p>", page)

    def test_a_week_row_alone_gives_no_daily_number_and_fills_the_week_section(self):
        self.put_week("/p/a", 70.0)
        page = self.page()
        self.assertIn("<p>0 project(s) this period.</p>", page)
        self.assertTrue(self.attention_cell(page)[0].startswith("n/m"))
        self.assertEqual(self.attention_cell(page, "This week"), ("70", "no earlier week"))

    def test_the_week_section_compares_with_last_weeks_row(self):
        self.put_week("/p/a", 50.0, "2026-11-27")
        self.put_week("/p/a", 70.0)
        self.put_scan("a", scan("/p/a", 10.0))
        self.assertEqual(self.attention_cell(self.page(), "This week"), ("70", "50"))

    def test_no_week_row_means_no_week_section(self):
        self.put_scan("a", scan("/p/a", 10.0))
        self.assertNotIn("This week", self.page())

    def test_a_row_dated_after_the_digest_day_is_never_used(self):
        self.put_scan("a", scan("/p/a", 4.0), "2026-12-05")
        self.put_scan("a", scan("/p/a", 9.0), "2026-12-08")
        rows = self.digest.retro_kpi.newest_rows(list(self.digest.kpi_store.read()), "2026-12-06")
        self.assertEqual([d for d, _r in rows], ["2026-12-05"])

    def test_the_lookback_keeps_a_row_exactly_7_days_old_and_drops_one_8_days_old(self):
        self.put_scan("a", scan("/p/a", 4.0), "2026-11-29")
        self.put_scan("b", scan("/p/b", 5.0), "2026-11-28")
        rows = self.digest.retro_kpi.newest_rows(list(self.digest.kpi_store.read()), "2026-12-06")
        self.assertEqual([d for d, _r in rows], ["2026-11-29"])

    def test_the_text_body_has_the_as_of_lines_and_the_week_scorecard(self):
        self.put_scan("a", scan("/p/a", 10.0), "2026-12-05")
        self.put_week("/p/a", 70.0, "2026-12-05")
        _snap, _page, plain = self.digest.render(self.state, "2026-12-06")
        lines = plain.splitlines()
        self.assertIn("as of 2026-12-05", lines)
        self.assertIn("This week: Attention", lines)
        self.assertIn("  Owner attention (minutes): 70 | no earlier week | n/m", lines)

    def test_a_week_row_with_an_unreadable_end_is_ignored_not_fatal(self):
        self.put_scan("a", scan("/p/a", 10.0))
        self.put_week("/p/a", 70.0)
        self.put_bad_week()
        self.assertEqual(self.attention_cell(self.page(), "This week"), ("70", "no earlier week"))

    def test_a_week_row_alone_with_an_unreadable_end_gives_no_week_section(self):
        self.put_bad_week()
        self.assertNotIn("This week", self.page())

    def test_another_projects_exact_point_stays_on_a_day_one_project_used_as_fallback(self):
        self.put_scan("a", scan("/p/a", 4.0), "2026-12-05")
        self.put_scan("b", scan("/p/b", 5.0), "2026-12-05")
        self.put_scan("b", scan("/p/b", 6.0), "2026-12-06")
        earlier, snap = self.digest.load_periods(self.state, "2026-12-06")
        self.assertEqual([(s["day"], s["projects"]) for s in earlier], [("2026-12-05", 1)])
        self.assertEqual(snap["as_of"], ["2026-12-05"])

    def test_tokens_against_a_row_made_before_the_cache_read_change_say_n_m_not_an_arrow(self):
        window = {"since": "2026-12-05T00:00:00+00:00", "until": "2026-12-05T10:00:00+00:00"}
        old = self.digest.kpi_store.make_record(dict(scan("/p/a", 4.0), window=window), "daily")
        del old["supporting"]["tokens_per_pr_with_cache_reads"]
        self.digest.kpi_store.append(old)
        self.put_scan("a", scan("/p/a", 5.0), "2026-12-06")
        earlier, snap = self.digest.load_periods(self.state, "2026-12-06")
        cost = dict((label, rest) for title, rows in self.digest.kpi_rows(snap, earlier[-1]) if title == "Cost"
                    for label, *rest in rows)["Tokens per PR (no cache reads)"]
        self.assertEqual(cost[:3], ["15", "n/m", "n/m"])
        self.assertIn("Cost 15 tokens (last period n/m)", self.digest.headline(snap, earlier[-1]))

    def test_tokens_from_a_pre_change_row_reached_by_the_newest_row_fallback_say_n_m(self):
        window = {"since": "2026-12-05T00:00:00+00:00", "until": "2026-12-05T10:00:00+00:00"}
        old = self.digest.kpi_store.make_record(dict(scan("/p/a", 4.0), window=window), "daily")
        del old["supporting"]["tokens_per_pr_with_cache_reads"]
        self.digest.kpi_store.append(old)
        _earlier, snap = self.digest.load_periods(self.state, "2026-12-06")
        cost = dict((label, rest) for title, rows in self.digest.kpi_rows(snap, None) if title == "Cost"
                    for label, *rest in rows)["Tokens per PR (no cache reads)"]
        self.assertEqual(snap["as_of"], ["2026-12-05"])
        self.assertEqual(cost[0], "n/m")

    def test_build_prints_only_the_digest_path_and_render_prints_nothing(self):
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.digest.render(self.state, DAY)
            self.assertEqual(out.getvalue(), "")
            self.digest.main(["build", "--day", DAY])
        self.assertEqual(out.getvalue(), f"{self.state / 'digest' / DAY / 'digest.html'}\n")

    def test_rows_for_two_days_give_one_chart_point_per_day_and_no_repeat(self):
        self.put_scan("a", scan("/p/a", 4.0), "2026-12-04")
        self.put_scan("a", scan("/p/a", 5.0), "2026-12-05")
        earlier, _snap = self.digest.load_periods(self.state, "2026-12-06")
        self.assertEqual([s["day"] for s in earlier], ["2026-12-04"])
        values = self.digest.trend_series("2026-12-06")[0]["values"]
        self.assertEqual(values[-3:], [4.0, 5.0, None])

    def test_newest_rows_returns_each_projects_newest_non_week_row_with_its_day(self):
        self.put_scan("a", scan("/p/a", 4.0), "2026-12-03")
        self.put_scan("a", scan("/p/a", 5.0), "2026-12-05")
        self.put_week("/p/a", 70.0, "2026-12-05")
        rows = self.digest.retro_kpi.newest_rows(list(self.digest.kpi_store.read()), "2026-12-06")
        self.assertEqual([(d, r["groups"]["attention"]["attention_min"]) for d, r in rows], [("2026-12-05", 5.0)])


class MeetingBlockTests(DigestTestCase):
    def setUp(self):
        super().setUp()
        self.put_earlier_digest()
        self.put_scan("a", scan("/p/a", 10.0))

    def put_meeting(self, state, reason=None, minutes=MINUTES, folder="_meeting"):
        path = self.state / "retros" / DAY / folder
        path.mkdir(parents=True, exist_ok=True)
        (path / "status.json").write_text(json.dumps({"state": state, "reason": reason}))
        if minutes is not None:
            (path / "minutes.md").write_text(minutes)

    def test_a_done_meeting_shows_the_three_sections_right_after_the_scorecard_and_before_any_chart(self):
        self.put_meeting("done")
        page = self.page()
        for heading in ("What was discussed", "What issues were found", "How the agents will improve for the next iteration"):
            self.assertIn(f"<h4>{heading}</h4>", page)
        order = [page.index(x) for x in ("<h2>Scorecard</h2>", "<h2>Retro meeting</h2>", "<h4>What was discussed</h4>",
                                          "<h4>What issues were found</h4>", "<h4>How the agents", "<h2>Trend", "<h2>Full report</h2>")]
        self.assertEqual(order, sorted(order))
        self.assertIn("Name the facts file in every brief.", page)

    def test_every_state_renders_its_own_words(self):
        cases = {("failed", "scrub", None): "Meeting failed: scrub", ("not-held", "no-projects", None): "Meeting not held: no-projects",
                 ("off", "disabled", None): "Meeting off", ("failed", "lead-failed", None): "Meeting failed: lead-failed"}
        for (state, reason, minutes), words in cases.items():
            with self.subTest(state=state, reason=reason):
                self.put_meeting(state, reason, minutes)
                page = self.page()
                self.assertIn(words, page)
                self.assertNotIn("What was discussed", page)

    def test_a_partial_meeting_shows_its_minutes_and_a_partial_note(self):
        self.put_meeting("partial", minutes=MINUTES.replace("Not heard: none", "Not heard: software-architect (timeout)"))
        page = self.page()
        self.assertIn("software-architect (timeout)", page)
        self.assertIn("Partial meeting", page)

    def test_a_day_with_no_meeting_folder_says_not_held_and_the_digest_is_still_built(self):
        self.assertIn("Meeting not held", self.page())

    def test_a_meeting_still_running_is_refused_by_build_preview_and_send(self):
        self.put_meeting("running", minutes=None)
        self.settings(ENABLED)
        self.assertEqual(self.digest.main(["build", "--day", DAY]), 1)
        self.assertEqual(self.digest.main(["preview", "--day", DAY, "--out", str(self.state / "p.html")]), 1)
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.assertFalse((self.state / "digest" / DAY / "digest.html").exists())
        self.assertFalse((self.state / "p.html").exists())
        self.run.assert_not_called()
        self.assertIn("not final", self.log_text())

    def test_a_status_file_that_is_missing_or_damaged_counts_as_running(self):
        self.put_meeting("done")
        (self.state / "retros" / DAY / "_meeting" / "status.json").write_text("{broken")
        self.assertEqual(self.digest.main(["build", "--day", DAY]), 1)

    def test_a_done_meeting_with_no_minutes_shows_as_failed(self):
        self.put_meeting("done", minutes=None)
        self.assertIn("Meeting failed: no-minutes", self.page())

    def test_the_minutes_are_escaped_and_a_status_reason_that_is_not_a_fixed_word_is_not_shown(self):
        self.put_meeting("done", minutes=MINUTES.replace("Briefs miss", "<script>x</script> <a href=\"u\">l</a> Briefs miss"))
        page = self.page()
        self.assertNotIn("<script", page.lower())
        self.assertIn("&lt;script&gt;", page)
        self.put_meeting("failed", reason="SECRET text here!", minutes=None)
        page = self.page()
        self.assertIn("Meeting failed</b>", page)
        self.assertNotIn("SECRET", page)

    def test_the_html_with_minutes_holds_no_svg_image_script_url_link_or_address(self):
        self.put_meeting("done")
        page = self.page().lower()
        for forbidden in ("<svg", "<img", "<script", "<a ", "url(", "http://", "https://", "@"):
            self.assertNotIn(forbidden, page)

    def test_the_meeting_work_file_is_not_repeated_in_the_full_report(self):
        self.put_meeting("done")
        work = self.state / "retros" / DAY / "_meeting" / "work"
        work.mkdir()
        (work / "meeting.md").write_text("LEAD-DRAFT-ONLY")
        self.assertNotIn("LEAD-DRAFT-ONLY", self.page())

    def test_the_report_only_meeting_gets_its_own_short_block_under_the_factory_block(self):
        self.put_meeting("done")
        self.put_meeting("done", folder="_meeting-report-only", minutes="## What was discussed\nA plain repo had noisy hooks.\n")
        page = self.page()
        self.assertLess(page.index("Name the facts file in every brief."), page.index("Other repos (report only)"))
        self.assertIn("A plain repo had noisy hooks.", page)
        self.put_meeting("failed", "scrub", None, folder="_meeting-report-only")
        self.assertIn("Meeting failed: scrub", self.page())

    def test_the_plain_text_part_carries_the_minutes_too(self):
        self.put_meeting("done")
        _snap, _page, plain = self.digest.render(self.state, DAY)
        self.assertIn("Retro meeting", plain)
        self.assertIn("Briefs miss the facts file.", plain)


if __name__ == "__main__":
    unittest.main()
