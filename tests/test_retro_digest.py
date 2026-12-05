"""RT-010: the daily digest. No mail is ever sent and no Keychain is read: smtplib and the password read are faked."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "plugin" / "scripts"
DAY, EARLIER = "2026-12-04", "2026-11-27"
ENABLED = {"email": {"enabled": True, "from": "sender.example", "to": ["one.example", "two.example"]}}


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
        env = mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        self.digest = load("retro-digest")
        self.smtp = mock.patch.object(self.digest.smtplib, "SMTP_SSL")
        self.smtp_class = self.smtp.start()
        self.addCleanup(self.smtp.stop)
        self.password = mock.patch.object(self.digest, "keychain_password", return_value="app-pw")
        self.keychain = self.password.start()
        self.addCleanup(self.password.stop)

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

    def settings(self, data):
        (self.state / "retro-settings.json").write_text(json.dumps(data))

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

    def test_preview_writes_one_html_file_and_uses_no_mail_no_keychain_no_subprocess(self):
        out = self.state / "out.html"
        with mock.patch.object(self.digest.subprocess, "run") as run:
            code = self.digest.main(["preview", "--out", str(out)])
        self.assertEqual(code, 0)
        self.assertTrue(out.is_file())
        run.assert_not_called()
        self.smtp_class.assert_not_called()
        self.keychain.assert_not_called()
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


class SendTests(DigestTestCase):
    def setUp(self):
        super().setUp()
        self.put_scan("a", scan("/p/a", 10.0))
        self.put_report("# Report\nAll fine.")

    def test_send_does_nothing_without_an_email_block_or_when_not_enabled(self):
        for data in ({}, {"email": {"from": "x", "to": ["y"]}}, {"email": {"enabled": False, "from": "x", "to": ["y"]}},
                     {"email": {"enabled": "true", "from": "x", "to": ["y"]}}):
            self.settings(data)
            self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.smtp_class.assert_not_called()
        self.keychain.assert_not_called()

    def test_send_refuses_a_report_with_a_home_path_and_logs_the_kind_not_the_text(self):
        self.settings(ENABLED)
        self.put_report("see /Users/someone/secret-project for details")
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.smtp_class.assert_not_called()
        self.assertIn("home path", self.log_text())
        self.assertNotIn("someone", self.log_text())

    def test_send_refuses_a_report_with_a_secret_before_it_reads_the_keychain(self):
        self.settings(ENABLED)
        self.put_report("token ghp_" + "a" * 30)
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.keychain.assert_not_called()
        self.assertIn("token", self.log_text())

    def test_send_refuses_when_the_keychain_has_no_password(self):
        self.settings(ENABLED)
        self.keychain.return_value = None
        self.assertEqual(self.digest.main(["send", "--now"]), 1)
        self.smtp_class.assert_not_called()

    def test_send_builds_one_message_for_both_recipients_with_html_and_plain_text_and_sends_once_a_day(self):
        self.settings(ENABLED)
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        server = self.smtp_class.return_value.__enter__.return_value
        server.login.assert_called_once_with("sender.example", "app-pw")
        msg = server.send_message.call_args[0][0]
        self.assertEqual(msg["To"], "one.example, two.example")
        self.assertEqual({p.get_content_type() for p in msg.iter_parts()}, {"text/plain", "text/html"})
        self.assertEqual(self.digest.main(["send", "--now"]), 0)
        self.assertEqual(server.send_message.call_count, 1)

    def test_send_without_now_waits_for_a_digest_of_today(self):
        self.settings(ENABLED)
        self.assertEqual(self.digest.main(["send"]), 0)
        self.smtp_class.assert_not_called()


class DailyLauncherTests(unittest.TestCase):
    def test_a_digest_failure_leaves_one_log_line_and_raises_nothing(self):
        daily = load("retro-daily")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "retro.log"
            with mock.patch.object(daily.subprocess, "run", side_effect=OSError("no")):
                self.assertIsNone(daily.run_digest(Path(tmp), log))
            self.assertEqual(log.read_text(), "retro: digest build failed: OSError\n")

    def test_a_good_run_appends_its_scan_to_the_kpi_store_and_a_store_failure_changes_no_result(self):
        daily = load("retro-daily")
        with tempfile.TemporaryDirectory() as tmp:
            log, run_dir = Path(tmp) / "retro.log", Path(tmp) / "run"
            failed = mock.Mock(returncode=1)
            with mock.patch.object(daily, "run_agent", return_value=None), \
                    mock.patch.object(daily.subprocess, "run", return_value=failed) as run:
                self.assertIsNone(daily.run_project(Path(tmp), Path(tmp), run_dir, {}, "alpha", log))
            command = run.call_args[0][0]
            self.assertEqual([Path(command[1]).name, *command[2:4]], ["kpi_store.py", "append", "--scan"])
            self.assertIn("kpi store append failed for alpha", log.read_text())

    def test_setup_prints_the_owner_steps_with_placeholders_only(self):
        digest = load("retro-digest")
        self.assertIn("security add-generic-password -a <sender address> -s software-factory-mail -w", digest.SETUP)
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
        self.smtp_class.assert_not_called()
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
