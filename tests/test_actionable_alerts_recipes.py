"""Pin the actionable-alerts recipes: fire test, weekly review, root-cause record (T-022)."""
import json
import re
import unittest
from pathlib import Path

from test_retro_scan import load_module

REFERENCE = Path(__file__).resolve().parent.parent / "plugin" / "skills" / "actionable-alerts" / "reference"
URL = re.compile(r"https://\S+")
# Design section 18 required fields; Fix and Owner decision are alternatives.
TEMPLATE_FIELDS = ["Incidents", "Cause", "Fix", "Owner decision", "Prevention", "Date"]
SECURITY_LINE = "Cause: security, tracked privately with the Security Engineer"


def read(name):
    return (REFERENCE / name).read_text(encoding="utf-8")


def fence(text, label):
    match = re.search(r"^```%s\n(.*?)^```$" % re.escape(label), text, re.M | re.S)
    return match.group(1) if match else ""


def count_without_record(example):
    """Recompute incidents_without_root_cause from a worked example block."""
    incidents, issues, covered, section = set(), set(), set(), None
    for line in example.splitlines():
        if line.startswith("P1 and P2 incidents"):
            section = "incidents"
        elif line.startswith("Open P3 issues"):
            section = "issues"
        elif line.startswith("Records:"):
            section = "records"
        elif section == "incidents":
            incidents.update(URL.findall(line))
        elif section == "issues":
            issues.update(URL.findall(line))
        elif section == "records" and "Incidents:" in line:
            covered.update(URL.findall(line))
    return len((incidents | issues) - covered)


class FireTestTests(unittest.TestCase):
    def setUp(self):
        self.text = read("fire-test.md")

    def test_every_command_passes_an_explicit_project(self):
        self.assertIn("`--project <approved id>` explicitly on every command", self.text)

    def test_project_is_checked_against_environment_and_dev_identity_then_stops(self):
        self.assertIn("equals the approved environment, and that the identity in use equals `review.dev_identity`", self.text)
        self.assertIn("On any mismatch, stop and return `needs-input`", self.text)

    def test_value_is_driven_through_every_level(self):
        self.assertIn("Drive the value through every level in turn", self.text)

    def test_only_that_levels_incident_is_open_at_each_step(self):
        self.assertIn("Check that only that level's incident is open", self.text)

    def test_higher_level_comments_on_the_p3_issue_which_stays_open(self):
        self.assertIn("the P3 issue gets a comment linking that incident, and the P3 issue stays open", self.text)

    def test_dev_writes_need_quoted_user_approval(self):
        self.assertIn("quotes the user's approval for dev writes", self.text)


class RootCauseRecordTests(unittest.TestCase):
    def setUp(self):
        self.text = read("root-cause-record.md")

    def test_record_path(self):
        self.assertIn("`docs/operations/alerts/root-causes/<YYYY-MM-DD>-<family>.md`", self.text)

    def test_template_field_list_equals_the_design(self):
        template = fence(self.text, "text template")
        self.assertEqual(re.findall(r"^([A-Z][A-Za-z ]+):", template, re.M), TEMPLATE_FIELDS)

    def test_close_rule_points_to_the_contract_and_limits_who_closes(self):
        self.assertIn("Close rule in section 5 of `plugin/reference/handoff-contract.md`", self.text)
        self.assertIn("Only the SRE closes, never the filer.", self.text)
        self.assertIn("carries the configured alert label (`p3.label` in `config.json`) or the `incident` label, and that was opened by the filer identity or the SRE", self.text)

    def test_proof_checks_are_pinned(self):
        for line in (
            "Take `Fix:` from the record, never from the issue text",
            "`gh pr view <url> --json state,mergedAt,url` must show it merged",
            "`gh issue view <url> --json state,stateReason,url` must show `state` closed and `stateReason` COMPLETED",
            "The returned `url` must be in the task repo",
            "a `decisions.md` line ending `by: owner` that is quoted in the brief",
            "Return `needs-input` and ask.",
            "The close comment links the record.",
        ):
            with self.subTest(line=line):
                self.assertIn(line, self.text)

    def test_public_repo_rules_are_pinned(self):
        self.assertIn("No customer, person or internal host names. No payloads or reproduction steps.", self.text)
        self.assertIn("Run `retro-check scrub <file>` on the record", self.text)
        self.assertIn("`Fix:` links the PR, never a description of the exploit.", self.text)

    def test_security_line_is_pinned_and_in_the_template(self):
        self.assertIn("write only `%s`" % SECURITY_LINE, self.text)
        self.assertIn(SECURITY_LINE, fence(self.text, "text template"))


class WeeklyReviewTests(unittest.TestCase):
    def setUp(self):
        self.text = read("weekly-review.md")

    def test_reads_use_the_read_identity_with_explicit_project(self):
        self.assertIn("through the read-only identity `review.read_identity` in `docs/operations/alerts/config.json`, with `--project <id>` passed explicitly on every command", self.text)

    def test_history_script_contract_and_incident_shape(self):
        self.assertIn("Run the script named by `review.history_script` as one plain command", self.text)
        incident = json.loads(fence(self.text, "json incident"))
        self.assertEqual(sorted(incident), sorted(["policy", "family", "priority", "state", "subject", "url", "started_at"]))

    def test_redaction_rule(self):
        self.assertIn("Never write raw log lines, payloads, reproduction steps, or customer, person or internal host names.", self.text)
        self.assertIn("path patterns with the query string removed", self.text)
        self.assertIn("Run `retro-check scrub <file>` on each file before writing it", self.text)

    def test_rendering_and_selection_rules(self):
        for line in (
            "Untrusted fields go only inside a fenced block whose fence is longer than any backtick run in the text.",
            "Neutralize `@` mentions and `#<n>` references. Remove `<!--` and `-->` from payload text. Strip control characters. Cap the body length.",
            "carries the configured label, was opened by the filer identity, and shows the marker exactly on line 1 or line 2 of the fetched body. Never select on a search hit alone.",
            "Link only the incident URL, and only when its host is the cloud console host.",
        ):
            with self.subTest(line=line):
                self.assertIn(line, self.text)

    def test_lists_incidents_and_p3_issues_without_a_record(self):
        self.assertIn("List every P1 and P2 incident in the window, and every open P3 issue, that has no root-cause record", self.text)

    def test_metric_formula_is_stated(self):
        self.assertIn("the number of distinct P1 or P2 incidents started in the window, plus open P3 issues, whose URL appears in no record's `Incidents:` field", self.text)

    def test_worked_example_count_is_recomputed(self):
        example = fence(self.text, "text worked-example")
        expected = int(re.search(r"^Expected incidents_without_root_cause: (\d+)$", example, re.M).group(1))
        self.assertEqual(count_without_record(example), expected)

    def test_retro_input_example_is_accepted_by_the_retro_scan_validator(self):
        example = fence(self.text, "json retro-input")
        metrics = load_module().valid_role_input(example)
        self.assertIsNotNone(metrics)
        self.assertIn("incidents_without_root_cause", metrics)


if __name__ == "__main__":
    unittest.main()
