"""Tests for the P3 issue filer template and its workflow example.

The template runs against a strict fake gh and a fake gcloud (tests/fixtures/p3-issue-filer/bin),
placed first on PATH, with a fake HOME, so no real tool or account is ever reached.
"""

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "plugin" / "skills" / "actionable-alerts" / "templates"
SCRIPT = TEMPLATES / "p3-issue-filer-gcp.sh"
WORKFLOW = TEMPLATES / "p3-issue-filer.workflow.yml"
FIXTURES = ROOT / "tests" / "fixtures" / "p3-issue-filer"
FAKE_GH = FIXTURES / "bin" / "gh"

LOGIN = "app/github-actions"
COMMENT_LOGIN = "github-actions"  # gh writes a comment author without the app/ prefix
LABEL = "p3-alert"
P3_POLICY = "Disk usage high on shop.example"
FAMILY_MARKER = "<!-- alert-family: prod/disk -->"
NEEDS_TOOLS = unittest.skipUnless(shutil.which("jq") and shutil.which("bash"), "jq and bash are required")


def payload(name):
    return json.loads((FIXTURES / "payloads" / name).read_text(encoding="utf-8"))


def incident(base="incident-p3-open.json", **changes):
    data = payload(base)
    data["incident"].update(changes)
    return data


def key_marker(source):
    return "<!-- alert-key: %s -->" % hashlib.sha256(source.encode()).hexdigest()[:16]


def seeded_issue(number, body, login=LOGIN, label=LABEL):
    return {"number": number, "body": body, "author": {"login": login},
            "labels": [{"name": label}] if label else []}


def p3_issue(number=7, policy=P3_POLICY, **kwargs):
    return seeded_issue(number, "\n".join([key_marker(policy), FAMILY_MARKER, "older text"]), **kwargs)


def free_text(data):
    """Every free-text string a payload carries, for the 'never on a command line' check."""
    fields = ("policy_name", "condition_name", "resource_display_name", "summary", "budgetDisplayName")
    found = []
    for source in (data.get("incident", {}), data):
        found += [source[name] for name in fields if isinstance(source.get(name), str)]
    return found


class FilerHarness(unittest.TestCase):
    def setUp(self):
        self.fresh_state()

    def fresh_state(self):
        """A new temp dir with an empty issue list, for the setUp and for subTest loops."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.state = self.base / "state"
        self.state.mkdir()
        (self.base / "home").mkdir()
        (self.state / "issues.json").write_text("[]", encoding="utf-8")

    def run_filer(self, messages, issues=None, env=None):
        """messages: dicts (JSON payloads) or str/bytes (raw data). Returns the finished process."""
        if issues is not None:
            (self.state / "issues.json").write_text(json.dumps(issues), encoding="utf-8")
        pulled = []
        for index, message in enumerate(messages):
            raw = json.dumps(message).encode() if isinstance(message, dict) else (
                message.encode() if isinstance(message, str) else message)
            pulled.append({"ackId": "ack-%d" % index,
                           "message": {"data": base64.b64encode(raw).decode(), "messageId": str(index)}})
        (self.state / "pull.json").write_text(json.dumps(pulled), encoding="utf-8")
        tool_dirs = {str(Path(shutil.which(tool)).parent) for tool in ("jq", "bash") if shutil.which(tool)}
        tool_dirs.add(str(Path(sys.executable).parent))
        run_env = {
            "PATH": os.pathsep.join([str(FIXTURES / "bin"), *sorted(tool_dirs), "/usr/bin", "/bin"]),
            "HOME": str(self.base / "home"), "TMPDIR": str(self.base),
            "FAKE_STATE": str(self.state), "FAKE_LOGIN": LOGIN, "FAKE_LABELS": LABEL,
            "P3_REPO": "example-org/example-project", "P3_SUBSCRIPTION": "example-p3-sub",
            "P3_FILER_LOGIN": LOGIN, "ALERT_SCOPE_SUFFIX": "prod", "P3_LABEL": LABEL,
            "P3_TODAY": "2026-12-05",
        }
        run_env.update(env or {})
        run_env = {name: value for name, value in run_env.items() if value is not None}
        result = subprocess.run([shutil.which("bash"), str(SCRIPT)], capture_output=True, text=True, env=run_env)
        self.assertFalse((self.state / "violations.txt").exists(), "the strict fake gh refused a call")
        return result

    def records(self, name):
        path = self.state / name
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def gh_calls(self, verb):
        return [call for call in self.records("gh.jsonl") if call["argv"][:2] == verb]

    def creates(self):
        return [call for call in self.gh_calls(["issue", "create"])]

    def comments(self):
        return self.gh_calls(["issue", "comment"])

    def acks(self):
        return [arg.split("=", 1)[1] for call in self.records("gcloud.jsonl") for arg in call["argv"]
                if arg.startswith("--ack-ids=")]

    def argv_text(self):
        return "\n".join(json.dumps(call["argv"]) for name in ("gh.jsonl", "gcloud.jsonl") for call in self.records(name))

    def only_create_body(self):
        creates = self.creates()
        self.assertEqual(len(creates), 1, creates)
        return creates[0]["body"]


@NEEDS_TOOLS
class IncidentRoutingTests(FilerHarness):
    def test_open_p3_incident_files_one_issue_with_both_markers(self):
        result = self.run_filer([payload("incident-p3-open.json")])

        self.assertEqual(result.returncode, 0, result.stderr)
        body_lines = self.only_create_body().splitlines()
        self.assertEqual(body_lines[0], key_marker(P3_POLICY))
        self.assertEqual(body_lines[1], FAMILY_MARKER)
        call = self.creates()[0]["argv"]
        self.assertIn(LABEL, call)
        self.assertIn("[P3] disk alert (prod)", call)
        self.assertEqual(self.acks(), ["ack-0"])

    def test_repeat_of_the_same_incident_comments_on_the_existing_issue(self):
        self.run_filer([payload("incident-p3-open.json")], issues=[p3_issue(7)])

        self.assertEqual(self.creates(), [])
        self.assertEqual(self.comments()[0]["argv"][2], "7")
        self.assertIn("fired again", self.comments()[0]["body"])

    def test_closed_incident_comments_and_the_issue_stays_open(self):
        result = self.run_filer([incident(state="closed")], issues=[p3_issue(7)])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.creates(), [])
        self.assertIn("stays open", self.comments()[0]["body"])
        self.assertEqual(self.acks(), ["ack-0"])

    def test_closed_incident_without_an_issue_files_nothing(self):
        self.run_filer([incident(state="closed")])

        self.assertEqual(self.gh_calls(["issue", "create"]) + self.comments(), [])
        self.assertEqual(self.acks(), ["ack-0"])

    def test_open_p2_comments_on_the_p3_issue_of_the_family_and_never_files(self):
        self.run_filer([payload("incident-p2-open.json")], issues=[p3_issue(7)])

        self.assertEqual(self.creates(), [])
        comment = self.comments()[0]
        self.assertEqual(comment["argv"][2], "7")
        self.assertIn("incidents/0.example2", comment["body"])
        self.assertIn("stays open", comment["body"])

    def test_open_p1_without_a_p3_issue_files_nothing(self):
        self.run_filer([incident("incident-p2-open.json", policy_user_labels={"family": "disk", "priority": "p1"})])

        self.assertEqual(self.creates() + self.comments(), [])
        self.assertEqual(self.acks(), ["ack-0"])

    def test_p2_earlier_in_the_batch_stops_the_p3_filing(self):
        self.run_filer([payload("incident-p2-open.json"), payload("incident-p3-open.json")])

        self.assertEqual(self.creates(), [])
        self.assertEqual(self.acks(), ["ack-0", "ack-1"])

    def test_p3_of_another_family_is_filed_after_a_p2(self):
        other = incident(policy_user_labels={"family": "latency", "priority": "p3"})
        self.run_filer([payload("incident-p2-open.json"), other])

        self.assertEqual(len(self.creates()), 1)

    def test_two_messages_of_one_policy_in_a_batch_file_one_issue_and_one_comment(self):
        self.run_filer([payload("incident-p3-open.json"), payload("incident-p3-open.json")])

        self.assertEqual(len(self.creates()), 1)
        self.assertEqual(len(self.comments()), 1)

    def test_a_failed_github_call_leaves_the_message_unacked_and_fails_the_run(self):
        result = self.run_filer([payload("incident-p3-open.json")], env={"FAKE_GH_FAIL": "issue create"})

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.acks(), [])

    def test_a_failed_comment_on_a_repeat_leaves_the_message_unacked_and_fails_the_run(self):
        result = self.run_filer([payload("incident-p3-open.json")], issues=[p3_issue(7)],
                                env={"FAKE_GH_FAIL": "issue comment"})

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.acks(), [])

    def test_a_family_with_a_trailing_newline_is_unreadable_not_filed(self):
        self.run_filer([incident(policy_user_labels={"family": "disk\n", "priority": "p3"})])

        titles = [call["argv"][call["argv"].index("--title") + 1] for call in self.creates()]
        self.assertEqual(titles, ["[P3] filer could not read messages (2026-12-05)"])

    def test_the_default_label_is_p3_alert(self):
        self.run_filer([payload("incident-p3-open.json")], env={"P3_LABEL": None})

        call = self.creates()[0]["argv"]
        self.assertEqual(call[call.index("--label") + 1], "p3-alert")


@NEEDS_TOOLS
class BudgetRoutingTests(FilerHarness):
    MONTH_KEY = key_marker("budget:2026-12")
    MONTH_FAMILY = "<!-- alert-family: prod/_budget -->"

    def month_issue(self, posted="a80", comments=()):
        body = "\n".join([self.MONTH_KEY, self.MONTH_FAMILY, "<!-- budget-threshold: %s -->" % posted, "text"])
        return dict(seeded_issue(9, body), comments=list(comments))

    def budget(self, actual=None, forecast=None):
        message = payload("budget-80.json")
        message.pop("alertThresholdExceeded")
        if actual is not None:
            message["alertThresholdExceeded"] = actual
        if forecast is not None:
            message["forecastThresholdExceeded"] = forecast
        return message

    def test_budget_80_percent_files_the_month_issue(self):
        self.run_filer([payload("budget-80.json")])

        body_lines = self.only_create_body().splitlines()
        self.assertEqual(body_lines[:3], [self.MONTH_KEY, self.MONTH_FAMILY, "<!-- budget-threshold: a80 -->"])
        self.assertIn("[P3] budget 2026-12 (prod)", self.creates()[0]["argv"])

    def test_budget_100_percent_comments_when_the_threshold_is_higher_than_posted(self):
        self.run_filer([payload("budget-100.json")], issues=[self.month_issue("a80")])

        self.assertEqual(self.creates(), [])
        self.assertEqual(self.comments()[0]["argv"][2], "9")
        self.assertEqual(self.comments()[0]["body"].splitlines()[0], "<!-- budget-threshold: a100 -->")
        self.assertIn("100 percent", self.comments()[0]["body"])

    def test_budget_forecast_comments_when_no_forecast_was_posted(self):
        self.run_filer([payload("budget-forecast.json")], issues=[self.month_issue("a80")])

        self.assertEqual(self.creates(), [])
        self.assertEqual(self.comments()[0]["body"].splitlines()[0], "<!-- budget-threshold: f100 -->")

    def test_a_repeat_at_the_same_threshold_is_acked_without_a_comment(self):
        self.run_filer([payload("budget-80.json")], issues=[self.month_issue("a80")])

        self.assertEqual(self.creates() + self.comments(), [])
        self.assertEqual(self.acks(), ["ack-0"])

    def test_a_lower_threshold_than_the_posted_one_is_acked_without_a_comment(self):
        posted = [{"author": {"login": COMMENT_LOGIN}, "body": "<!-- budget-threshold: a100 -->\ntext"}]
        self.run_filer([payload("budget-80.json")], issues=[self.month_issue("a80", posted)])

        self.assertEqual(self.comments(), [])
        self.assertEqual(self.acks(), ["ack-0"])

    def test_the_filers_own_comment_marker_suppresses_a_repeat_of_that_threshold(self):
        self.run_filer([payload("budget-100.json")], issues=[self.month_issue("a80")])
        self.run_filer([payload("budget-100.json")])

        self.assertEqual(len(self.comments()), 1)

    def test_actual_and_forecast_thresholds_are_tracked_separately(self):
        self.run_filer([self.budget(forecast=0.8)], issues=[self.month_issue("a100")])
        self.assertEqual(self.comments()[0]["body"].splitlines()[0], "<!-- budget-threshold: f80 -->")

        self.run_filer([self.budget(actual=0.8)], issues=[self.month_issue("f100")])
        self.assertEqual(self.comments()[1]["body"].splitlines()[0], "<!-- budget-threshold: a80 -->")

    def test_a_forecast_of_zero_percent_beats_no_posted_forecast(self):
        self.run_filer([self.budget(forecast=0.0)], issues=[self.month_issue("a80")])

        self.assertEqual(self.comments()[0]["body"].splitlines()[0], "<!-- budget-threshold: f0 -->")

    def test_a_failed_issue_view_leaves_the_budget_message_unacked_and_fails_the_run(self):
        result = self.run_filer([payload("budget-100.json")], issues=[self.month_issue("a80")],
                                env={"FAKE_GH_FAIL": "issue view"})

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.acks(), [])

    def test_a_threshold_marker_in_someone_elses_comment_does_not_count(self):
        forged = [{"author": {"login": "someone-else"}, "body": "<!-- budget-threshold: a100 -->"}]
        self.run_filer([payload("budget-100.json")], issues=[self.month_issue("a80", forged)])

        self.assertEqual(len(self.comments()), 1)

    def test_a_batch_of_repeats_files_one_issue_and_no_comment(self):
        self.run_filer([payload("budget-80.json")] * 3)

        self.assertEqual(len(self.creates()), 1)
        self.assertEqual(self.comments(), [])
        self.assertEqual(self.acks(), ["ack-0", "ack-1", "ack-2"])

    def test_a_status_message_without_a_threshold_is_acked_and_is_not_garbage(self):
        result = self.run_filer([self.budget(), self.budget()])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.creates() + self.comments(), [])
        self.assertEqual(self.acks(), ["ack-0", "ack-1"])

    def test_a_crossed_forecast_files_even_when_the_actual_value_is_under_80_percent(self):
        self.run_filer([self.budget(actual=0.5, forecast=1.0)])

        self.assertIn("<!-- budget-threshold: f100 -->", self.only_create_body())

    def test_budget_100_percent_with_no_month_issue_creates_it(self):
        self.run_filer([payload("budget-100.json")])

        self.assertIn("<!-- budget-threshold: a100 -->", self.only_create_body())

    def test_budget_forecast_with_no_month_issue_creates_it(self):
        self.run_filer([payload("budget-forecast.json")])

        self.assertIn("<!-- budget-threshold: f100 -->", self.only_create_body())

    def test_actual_under_80_percent_and_no_forecast_files_nothing(self):
        self.run_filer([self.budget(actual=0.5)])

        self.assertEqual(self.creates() + self.comments(), [])
        self.assertEqual(self.acks(), ["ack-0"])

    def test_a_huge_ratio_is_clamped_and_never_reaches_bash_arithmetic(self):
        result = self.run_filer([self.budget(actual=1e20)])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("too great", result.stderr)
        self.assertIn("<!-- budget-threshold: a1000 -->", self.only_create_body())

    def test_a_p2_incident_of_family_budget_never_touches_the_month_issue(self):
        other = incident("incident-p2-open.json", policy_user_labels={"family": "budget", "priority": "p2"})
        self.run_filer([other], issues=[self.month_issue("a80")])

        self.assertEqual(self.creates() + self.comments(), [])


@NEEDS_TOOLS
class CapAndGarbageTests(FilerHarness):
    def test_past_max_issues_messages_stay_unacked_and_one_summary_issue_is_filed(self):
        batch = [incident(policy_name="Disk %d" % n) for n in range(4)]

        result = self.run_filer(batch, env={"MAX_ISSUES": "2"})

        self.assertEqual(result.returncode, 0, result.stderr)
        titles = [call["argv"][call["argv"].index("--title") + 1] for call in self.creates()]
        self.assertEqual(titles, ["[P3] disk alert (prod)"] * 2 + ["[P3] filer hit its cap (2026-12-05)"])
        self.assertEqual(self.acks(), ["ack-0", "ack-1"])
        self.assertIn("2 message(s) stay unacked", self.creates()[2]["body"])

    def test_garbage_files_one_could_not_read_issue_per_day(self):
        batch = [(FIXTURES / "payloads" / "garbage-not-json.txt").read_text(),
                 payload("garbage-wrong-shape.json"), "", payload("incident-p3-open.json")]

        self.run_filer(batch)
        daily = [c for c in self.creates() if "could not read" in c["argv"][c["argv"].index("--title") + 1]]

        self.assertEqual(len(daily), 1)
        self.assertIn("3 message(s)", daily[0]["body"])
        self.assertNotIn("GARBAGE", daily[0]["body"])
        self.assertEqual(daily[0]["body"].splitlines()[1], "<!-- alert-family: prod/_filer -->")
        self.assertEqual(sorted(self.acks()), ["ack-0", "ack-1", "ack-2", "ack-3"])

    def test_garbage_on_the_same_day_comments_and_the_next_day_files_again(self):
        self.run_filer(["not json"])
        self.run_filer(["still not json"])
        self.assertEqual(len(self.creates()), 1)
        self.assertEqual(len(self.comments()), 1)

        self.run_filer(["next day"], env={"P3_TODAY": "2026-12-06"})

        self.assertEqual(len(self.creates()), 2)

    def test_garbage_is_not_acked_when_the_notice_cannot_be_filed(self):
        result = self.run_filer(["not json"], env={"FAKE_GH_FAIL": "issue create"})

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.acks(), [])


@NEEDS_TOOLS
class UntrustedPayloadTests(FilerHarness):
    HOSTILE = ["hostile-backticks.json", "hostile-mentions.json", "hostile-comments.json",
               "hostile-control.json", "hostile-url.json"]

    def test_no_payload_string_reaches_a_command_line(self):
        for name in ["incident-p3-open.json", "incident-p2-open.json", "budget-80.json", *self.HOSTILE]:
            with self.subTest(name):
                self.fresh_state()
                data = payload(name)
                self.run_filer([data], issues=[p3_issue(7)] if name == "incident-p2-open.json" else None)

                self.assertNotEqual(self.argv_text(), "")
                for text in free_text(data):
                    self.assertNotIn(text, self.argv_text())
                for marker in ("HOSTILE", "shop.example", "pwned"):
                    self.assertNotIn(marker, self.argv_text())

    def test_triple_backtick_run_stays_inside_a_longer_fence(self):
        self.run_filer([payload("hostile-backticks.json")])

        lines = self.only_create_body().splitlines()
        fences = [i for i, line in enumerate(lines) if re.fullmatch(r"`{3,}", line)]
        inner = "\n".join(lines[fences[0] + 1:fences[-1]])
        longest = max(len(run) for run in re.findall(r"`+", inner))
        self.assertEqual(len(fences), 2)
        self.assertGreater(len(lines[fences[0]]), longest)
        self.assertEqual(lines[fences[0]], lines[fences[1]])

    def test_mentions_and_issue_references_are_neutralized(self):
        self.run_filer([payload("hostile-mentions.json")])

        body = self.only_create_body()
        self.assertNotIn("@someone", body)
        self.assertNotIn("@org", body)
        self.assertNotIn("#12", body)
        self.assertIn("someone", body)

    def test_comment_markers_are_removed_even_when_removal_rebuilds_one(self):
        self.run_filer([payload("hostile-comments.json")])

        lines = self.only_create_body().splitlines()
        self.assertEqual(lines[0], key_marker("HOSTILE-COMMENTS policy <!-- hide"))
        rest = "\n".join(lines[2:])
        self.assertNotIn("<!--", rest)
        self.assertNotIn("-->", rest)

    def test_control_characters_are_stripped(self):
        self.run_filer([payload("hostile-control.json")])

        body = self.only_create_body()
        for char in "\x00\x07\x08\x0b\x0d\x1b\x7f‮​":
            self.assertNotIn(char, body)
        self.assertIn("HOSTILE-CONTROL summary", body)

    def test_over_long_body_is_capped(self):
        self.run_filer([incident(summary="A" * 20000)])

        self.assertLess(len(self.only_create_body()), 3500)

    def test_the_cap_holds_after_escaping(self):
        self.run_filer([incident(summary="@" * 5000)])

        self.assertLess(len(self.only_create_body()), 3500)

    def test_a_message_of_many_documents_is_unreadable_and_never_rendered(self):
        one = json.dumps(payload("incident-p3-open.json"))
        self.run_filer([(one + "\n") * 30])

        titles = [call["argv"][call["argv"].index("--title") + 1] for call in self.creates()]
        self.assertEqual(titles, ["[P3] filer could not read messages (2026-12-05)"])
        self.assertEqual(self.acks(), ["ack-0"])

    def test_line_and_paragraph_separators_and_soft_invisibles_are_stripped(self):
        self.run_filer([incident(summary="a b c﻿d­e؜f")])

        body = self.only_create_body()
        for char in "  ﻿­؜":
            self.assertNotIn(char, body)
        self.assertIn("abcdef", body)

    def test_non_console_incident_url_is_not_linked(self):
        self.run_filer([payload("hostile-url.json")])

        body = self.only_create_body()
        self.assertNotIn("evil.example", body)
        self.assertNotIn("Incident link", body)

    def test_console_incident_url_is_linked(self):
        self.run_filer([payload("incident-p3-open.json")])

        self.assertIn("Incident link: https://console.cloud.google.com/monitoring/alerting/incidents/0.example1",
                      self.only_create_body())

    def test_issues_that_do_not_qualify_are_never_selected(self):
        marker_body = "\n".join([key_marker(P3_POLICY), FAMILY_MARKER, "text"])
        cases = {
            "another author": p3_issue(7, login="someone-else"),
            "no label": p3_issue(7, label=None),
            "marker only in a comment": seeded_issue(7, "unrelated body"),
            "marker on line 3": seeded_issue(7, "first\nsecond\n" + marker_body),
        }
        for name, issue in cases.items():
            with self.subTest(name):
                self.fresh_state()
                self.run_filer([payload("incident-p3-open.json")], issues=[issue])

                self.assertEqual(len(self.creates()), 1)
                self.assertEqual(self.comments(), [])

    def test_a_qualifying_issue_is_selected_among_the_others(self):
        others = [p3_issue(3, login="someone-else"), p3_issue(5, label=None), p3_issue(7)]
        self.run_filer([payload("incident-p3-open.json")], issues=others)

        self.assertEqual(self.creates(), [])
        self.assertEqual(self.comments()[0]["argv"][2], "7")


class StrictFakeGhTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)
        (self.state / "issues.json").write_text("[]", encoding="utf-8")

    def gh(self, *args):
        env = {"PATH": os.environ.get("PATH", ""), "FAKE_STATE": str(self.state), "FAKE_LOGIN": LOGIN}
        return subprocess.run([sys.executable, str(FAKE_GH), *args], capture_output=True, text=True, env=env)

    def test_refuses_every_verb_outside_the_allowed_set(self):
        for args in (("issue", "close", "1"), ("issue", "edit", "1"), ("api", "repos/example-org/x"),
                     ("pr", "create"), ("issue", "delete", "1")):
            with self.subTest(args):
                self.assertEqual(self.gh(*args).returncode, 99)

    def test_refuses_close_closed_and_patch_anywhere_in_argv(self):
        for args in (("issue", "comment", "1", "closed"), ("issue", "create", "close"),
                     ("issue", "comment", "1", "--method", "PATCH")):
            with self.subTest(args):
                self.assertEqual(self.gh(*args).returncode, 99)

    def test_refuses_state_except_issue_list_state_open(self):
        for args in (("issue", "list", "--state", "closed"), ("issue", "list", "--state=open"),
                     ("issue", "list", "--state", "all"), ("issue", "comment", "1", "--state", "open"),
                     ("issue", "list", "-s", "all"), ("issue", "list", "-sall"), ("issue", "list", "-s", "open")):
            with self.subTest(args):
                self.assertEqual(self.gh(*args).returncode, 99)

    def test_refuses_flags_that_change_an_existing_comment(self):
        for flag in ("--edit-last", "--delete-last"):
            with self.subTest(flag):
                self.assertEqual(self.gh("issue", "comment", "1", flag).returncode, 99)

    def test_allows_issue_view_and_label_calls(self):
        (self.state / "issues.json").write_text(json.dumps([seeded_issue(1, "text")]), encoding="utf-8")

        self.assertEqual(self.gh("issue", "view", "1", "--json", "body,comments").returncode, 0)
        self.assertEqual(self.gh("label", "list", "--search", "x").returncode, 0)

    def test_allows_issue_list_state_open(self):
        self.assertEqual(self.gh("issue", "list", "--state", "open").returncode, 0)


class TemplateTextTests(unittest.TestCase):
    ALLOWED_GH = {("issue", "create"), ("issue", "comment"), ("issue", "list"), ("issue", "view"),
                  ("label", "list"), ("label", "create")}

    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")
        self.code = [line for line in self.text.splitlines() if not line.lstrip().startswith("#")]

    def test_template_has_no_gh_api_and_no_issue_edit_or_close(self):
        for forbidden in ("gh api", "issue edit", "issue close", "PATCH", "--method", " -X ",
                          "--edit-last", "--delete-last"):
            self.assertNotIn(forbidden, self.text)

    def test_template_never_uses_the_short_state_flag_on_gh(self):
        gh_lines = [line for line in self.code if re.search(r"\bgh ", line)]

        self.assertTrue(gh_lines)
        for line in gh_lines:
            self.assertNotRegex(line, r"\s-s(\s|$)")

    def test_template_holds_no_raw_invisible_characters(self):
        for char in ("​", "‌", "‍", "﻿", " ", " "):
            self.assertNotIn(char, self.text)

    def test_template_default_label_is_p3_alert(self):
        self.assertIn('P3_LABEL="${P3_LABEL:-p3-alert}"', self.text)

    def test_template_calls_only_the_allowed_gh_verbs(self):
        used = {(m.group(1), m.group(2)) for line in self.code for m in re.finditer(r"\bgh (\w+) (\w+)", line)}

        self.assertTrue(used)
        self.assertLessEqual(used, self.ALLOWED_GH)

    def test_template_uses_state_only_as_state_open(self):
        states = [m.group(0) for line in self.code for m in re.finditer(r"--state\S*(\s+\S+)?", line)]

        self.assertEqual([s.split()[-1] for s in states], ["open"])

    def test_template_header_lists_the_iam_rules(self):
        header_lines = []
        for line in self.text.splitlines()[1:]:
            if not line.startswith("#"):
                break
            header_lines.append(line)
        header = "\n".join(header_lines)

        for rule in ("Topic publisher", "roles/pubsub.publisher", "allUsers", "allAuthenticatedUsers",
                     "Subscriber", "roles/pubsub.subscriber", "Workload identity federation",
                     "attribute condition", "never a key file", "issues: write and contents: read",
                     "assertion.repository", "assertion.ref", "600 seconds", "oldest unacked",
                     "shares the filer's GitHub", "gh issue list --app github-actions"):
            self.assertIn(rule, header)

    def test_template_has_no_ids_and_reads_its_settings_from_the_environment(self):
        for name in ("P3_REPO", "P3_SUBSCRIPTION", "P3_LABEL", "ALERT_SCOPE_SUFFIX", "P3_FILER_LOGIN"):
            self.assertIn(name, self.text)
        self.assertNotRegex(self.text, r"[\w.-]+@[\w-]+\.[a-z]{2,}")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.lines = [re.sub(r"\s+#.*$", "", line).rstrip() for line in text.splitlines()
                      if line.strip() and not line.lstrip().startswith("#")]
        self.code = "\n".join(self.lines)

    def block(self, key, indent=0):
        """Entries one level under `key:` at the given indent."""
        found = []
        for i, line in enumerate(self.lines):
            if line == " " * indent + key + ":":
                for entry in self.lines[i + 1:]:
                    if len(entry) - len(entry.lstrip()) <= indent:
                        break
                    found.append(entry.strip())
                break
        return found

    def test_triggers_are_only_schedule_and_workflow_dispatch(self):
        keys = {line.strip().rstrip(":") for line in self.top_block_lines("on")
                if re.match(r"^  [a-z_]+:\s*$", line)}

        self.assertEqual(keys, {"schedule", "workflow_dispatch"})

    def top_block_lines(self, key):
        start = self.lines.index(key + ":")
        end = next((i for i in range(start + 1, len(self.lines)) if not self.lines[i].startswith(" ")), len(self.lines))
        return self.lines[start + 1:end]

    def test_no_pull_request_trigger(self):
        self.assertNotIn("pull_request", self.code)

    def test_workflow_permissions_are_exactly_issues_write_and_contents_read(self):
        self.assertEqual(sorted(self.block("permissions")), ["contents: read", "issues: write"])

    def test_job_adds_only_the_id_token_permission_for_workload_identity(self):
        self.assertEqual(sorted(self.block("permissions", indent=4)),
                         ["contents: read", "id-token: write", "issues: write"])

    def test_has_a_concurrency_group_that_does_not_cancel_a_running_filer(self):
        self.assertEqual(sorted(self.block("concurrency")), ["cancel-in-progress: false", "group: p3-issue-filer"])

    def test_every_action_is_pinned_to_a_full_commit_sha(self):
        raw = WORKFLOW.read_text(encoding="utf-8")
        uses = re.findall(r"^\s*- uses: (\S+)(.*)$", raw, re.MULTILINE)

        self.assertGreaterEqual(len(uses), 2)
        for reference, rest in uses:
            with self.subTest(reference):
                self.assertRegex(reference, r"@[0-9a-f]{40}$")
                self.assertRegex(rest, r"#\s*v\d")

    def test_runner_is_pinned_and_checkout_keeps_no_credentials(self):
        self.assertIn("runs-on: ubuntu-24.04", self.code)
        self.assertIn("persist-credentials: false", self.code)

    def test_no_key_file_secret_and_no_personal_token(self):
        for forbidden in ("credentials_json", "GOOGLE_APPLICATION_CREDENTIALS", "secrets.", "PAT", "pull_request_target"):
            self.assertNotIn(forbidden, self.code)
        self.assertIn("workload_identity_provider", self.code)


if __name__ == "__main__":
    unittest.main()
