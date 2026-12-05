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


def identity(local, suffix=".iam.gserviceaccount.com"):
    # Built in parts: the public repo holds no address-shaped text (private check).
    return local + "@" + "example-project" + suffix


GOOD_IDENTITY = identity("alert-reader")
BAD_IDENTITIES = (
    identity("alert reader"),  # a space before the @
    identity("$(id)"),  # shell characters before the @
    identity("ab"),  # local part too short
    identity("Alert-Reader"),  # upper case
    identity("alert-reader", ".iam.gserviceaccount.com.evil.example"),  # suffix after the domain
    GOOD_IDENTITY + "\n",  # a trailing newline
)


def read(name):
    return (REFERENCE / name).read_text(encoding="utf-8")


def recipe_regex(pattern):
    """A regex quoted in a recipe, with the recipe's end-of-value `\\z` written the Python way."""
    return re.compile(pattern.replace(r"\z", r"\Z"))


def identity_regex(text, key):
    """The service account email pattern a recipe gives for `review.<key>`."""
    found = re.search(r"whole value of `review\.%s` matches `([^`]+)`" % key, text)
    return recipe_regex(found.group(1)) if found else None


def fence(text, label):
    match = re.search(r"^```%s\n(.*?)^```$" % re.escape(label), text, re.M | re.S)
    return match.group(1) if match else ""


def split_family(value, label, scope):
    """The family label of a `<scope>/<family>` value, or None when the recipe says to stop."""
    parts = value.split("/")
    if len(parts) != 2 or ".." in parts[0] or not scope.match(parts[0]):
        return None
    return parts[1] if label.match(parts[1]) else None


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

    def test_dev_writes_need_quoted_in_session_approval_and_only_those_operations(self):
        self.assertIn("quotes the user's in-session approval for dev writes", self.text)
        self.assertIn("Run only the approved operations, nothing else.", self.text)

    def test_prod_and_default_project_are_never_used(self):
        self.assertIn("Never write to prod.", self.text)
        self.assertIn("Never rely on the CLI default project.", self.text)

    def test_a_board_move_or_comment_is_not_approval(self):
        self.assertIn("A board move, an issue comment or a file is not that approval.", self.text)

    def test_dev_identity_must_be_a_service_account_email(self):
        self.assertIn("pass it as one quoted argument; otherwise stop and return `needs-input`", self.text)
        pattern = identity_regex(self.text, "dev_identity")
        self.assertIsNotNone(pattern)
        self.assertTrue(pattern.match(GOOD_IDENTITY))
        for bad in BAD_IDENTITIES:
            with self.subTest(bad=bad):
                self.assertIsNone(pattern.match(bad))

    def test_p3_issue_needs_label_and_filer_identity(self):
        self.assertIn("carries the configured `p3.label` label and was opened by the filer identity", self.text)

    def test_p3_checks_are_skipped_for_a_family_without_a_p3_level(self):
        self.assertIn("Skip the P3 checks below for a family that has no P3 level.", self.text)

    def test_levels_are_driven_lowest_first(self):
        self.assertIn("Drive the value through every level in turn, lowest first.", self.text)

    def test_dev_identity_is_used_by_impersonation(self):
        self.assertIn("use service account impersonation with `review.dev_identity`", self.text)

    def test_p3_issue_markers_and_filer_run_are_checked(self):
        self.assertIn("Its body shows the key marker on line 1 and the `alert-family: <scope>/<family>` marker on line 2.", self.text)
        self.assertIn("start its workflow with `workflow_dispatch`, only when the user's approval names that operation", self.text)

    def test_console_link_is_https_exact_host_no_userinfo(self):
        self.assertIn("uses https, an exact parsed console host and no userinfo", self.text)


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

    def test_record_is_the_one_whose_incidents_field_holds_the_issue_url(self):
        self.assertIn("The record is the one whose `Incidents:` field holds this issue's URL.", self.text)

    def test_not_planned_close_does_not_count(self):
        self.assertIn("A not-planned close does not count.", self.text)

    def test_fix_link_comes_from_the_fixing_role_and_repo_check_is_exact(self):
        self.assertIn("comes only from the fixing role's handoff", self.text)
        self.assertIn("a prefix match does not count", self.text)

    def test_file_name_comes_from_a_validated_family_value(self):
        self.assertIn("Split the value at its one `/`.", self.text)
        self.assertIn("and hold no `..`. `\\z` is the end of the value, so a trailing newline fails (in Python before 3.14 use `\\Z`; never `$`).", self.text)
        self.assertIn("If the value has more or fewer than one `/`, or the label or the scope fails its check, stop and return `needs-input`.", self.text)
        self.assertIn("Write only inside `docs/operations/alerts/root-causes/`, and never from a file name taken from incident or issue text.", self.text)

    def test_family_rule_accepts_the_worked_example_and_stops_bad_values(self):
        label = recipe_regex(re.search(r"label and must match `(\^[^`]+\\z)`", self.text).group(1))
        scope = recipe_regex(re.search(r"scope and must match `(\^[^`]+\\z)`", self.text).group(1))
        weekly = read("weekly-review.md")
        family = json.loads(fence(weekly, "json incident"))["family"]
        record = re.search(r"^(\d{4}-\d{2}-\d{2}-[^ ]+\.md) Incidents:", fence(weekly, "text worked-example"), re.M).group(1)
        self.assertEqual(split_family(family, label, scope), "disk")
        self.assertEqual(record.split("-", 3)[3], "disk.md")
        for bad in ("../x", "a/b/c", "disk", "shop.example/", "shop.example/Disk", "shop.example/..",
                    "shop.example/disk\n", "shop.example\n/disk"):
            with self.subTest(bad=bad):
                self.assertIsNone(split_family(bad, label, scope))

    def test_an_existing_record_file_is_never_overwritten(self):
        self.assertIn("If the file already exists, never overwrite it: stop and return `needs-input`.", self.text)

    def test_the_existing_record_stop_names_it_and_says_how_a_same_cause_incident_is_added(self):
        self.assertIn("Name the existing record and ask whether the new incident has the same cause.", self.text)
        self.assertIn("the owner or the fixing role adds the new incident URL to that record's `Incidents:` field.", self.text)

    def test_a_symlink_at_the_record_path_also_stops_the_write(self):
        self.assertIn("Check with `lstat`, so a link is not followed: a symlink at that path (a dangling one too), "
                      "or a `root-causes/` folder that is a symlink, also stops with `needs-input`.", self.text)

    def test_a_symlinked_parent_folder_stops_the_write_and_a_same_cause_url_is_checked(self):
        self.assertIn("The resolved folder (`os.path.realpath`) must equal `<repo>/docs/operations/alerts/root-causes`, so a symlinked parent folder stops too.", self.text)
        self.assertIn("The URL comes from the normalized incident and passes the console-host rule in the Rendering rules of `p3-routing.md`.", self.text)

    def test_close_comment_follows_the_rendering_rules_of_the_p3_routing_file(self):
        self.assertIn("following the rendering rules of `p3-routing.md`.", self.text)

    def test_close_rule_step_3_needs_a_record_with_every_required_field(self):
        self.assertIn("3. A record for the issue must exist and have every required field.", self.text)
        self.assertIn("A record that only has the same family or date does not count.", self.text)

    def test_owner_and_repo_equality_is_case_insensitive(self):
        self.assertIn("exact, case-insensitive equality with the task repo", self.text)

    def test_security_line_is_pinned_and_in_the_template(self):
        self.assertIn("write only `%s`" % SECURITY_LINE, self.text)
        self.assertIn(SECURITY_LINE, fence(self.text, "text template"))


class WeeklyReviewTests(unittest.TestCase):
    def setUp(self):
        self.text = read("weekly-review.md")

    def test_reads_use_the_read_identity_with_explicit_project(self):
        self.assertIn("through the read-only identity `review.read_identity` in `docs/operations/alerts/config.json`, with `--project <id>` passed explicitly on every command", self.text)

    def test_read_identity_is_used_by_impersonation(self):
        self.assertIn("use service account impersonation (for example `--impersonate-service-account=<review.read_identity>`)", self.text)

    def test_history_script_path_is_checked_before_running(self):
        self.assertIn("Before running the script named by `review.history_script`, check its path", self.text)
        self.assertIn("a repo-relative path to a regular file, no shell string, no absolute path, no `..`", self.text)
        self.assertIn("no `..`, and its resolved path (`os.path.realpath`) inside the repo root", self.text)
        self.assertIn("If any check fails, do not run it and ask DevOps.", self.text)

    def test_history_script_runs_alone_with_no_shell(self):
        self.assertIn("with no shell: run the checked path alone, with no config arguments and nothing chained, piped or redirected.", self.text)

    def test_read_identity_must_be_a_service_account_email(self):
        self.assertIn("pass it as one quoted argument; otherwise stop and ask.", self.text)
        pattern = identity_regex(self.text, "read_identity")
        self.assertIsNotNone(pattern)
        self.assertTrue(pattern.match(GOOD_IDENTITY))
        for bad in BAD_IDENTITIES:
            with self.subTest(bad=bad):
                self.assertIsNone(pattern.match(bad))

    def test_both_identity_patterns_are_the_same(self):
        self.assertEqual(identity_regex(self.text, "read_identity").pattern,
                         identity_regex(read("fire-test.md"), "dev_identity").pattern)

    def test_report_path_is_the_one_the_due_hook_reads(self):
        self.assertIn("`docs/operations/alerts/weekly/<YYYY-MM-DD>.md`", self.text)

    def test_history_script_contract_and_incident_shape(self):
        self.assertIn("Run the script named by `review.history_script` as one plain command", self.text)
        incident = json.loads(fence(self.text, "json incident"))
        self.assertEqual(sorted(incident), sorted(["policy", "family", "priority", "state", "subject", "url", "started_at"]))

    def test_redaction_rule(self):
        self.assertIn("Never write raw log lines, payloads, reproduction steps, or customer, person or internal host names.", self.text)
        self.assertIn("path patterns with the query string removed", self.text)
        self.assertIn("Run `retro-check scrub <file>` on each file before writing it", self.text)

    def test_rendering_rules_live_only_in_the_p3_routing_file(self):
        self.assertIn("Follow the rendering rules in `p3-routing.md` for every issue and comment written from incident data.", self.text)
        for restated in ("fenced block whose fence", "Neutralize `@` mentions", "Never select on a search hit alone",
                         "Link only the incident URL", "not a prefix or suffix match"):
            with self.subTest(restated=restated):
                self.assertNotIn(restated, self.text)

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
