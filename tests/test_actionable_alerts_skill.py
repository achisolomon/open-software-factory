"""Pin the actionable-alerts reference text: standard, text template, review checklist."""
import re
import unittest
from pathlib import Path

REFERENCE = Path(__file__).resolve().parent.parent / "plugin" / "skills" / "actionable-alerts" / "reference"

# Every check id of the lint port plan (design section 7); T-003 reuses this list as CHECKS.
CHECK_IDS = [
    "AS-1a", "AS-1b", "AS-1c", "AS-2a", "AS-2b", "AS-2c", "AS-2d", "AS-3a", "AS-3b", "AS-3c",
    "AS-4a", "AS-5a", "AS-5b", "AS-5c", "AS-5d", "AS-6a", "AS-7a", "AS-8a", "AS-11a", "AS-11b",
    "GCP-1", "GCP-2", "GCP-3", "GCP-4", "GCP-5", "GCP-6", "GCP-7", "TF-1",
]
HEADINGS = ["Customer impact", "What happens if not handled", "Priority", "Do now", "Investigate"]
SUBJECT = re.compile(r"^\[P[123]\] .+ \((dev|prod)\)$")
FENCE = re.compile(r"^```text (\S+)\n(.*?)^```$", re.M | re.S)


def read(name):
    return (REFERENCE / name).read_text(encoding="utf-8")


def fences(name):
    return {label: body for label, body in FENCE.findall(read(name))}


def section(text, heading):
    match = re.search(r"^## %s\n(.*?)(?=^## |\Z)" % re.escape(heading), text, re.M | re.S)
    return match.group(1) if match else ""


def do_now_steps(lines):
    start = lines.index("Do now") + 1
    steps = []
    for line in lines[start:]:
        if line in HEADINGS:
            break
        if re.match(r"\d+\. ", line):
            steps.append(line)
    return steps


def failed_rules(alert_text):
    """Rules an alert text breaks: AS-2 subject, AS-3 body, rule-3 actionable."""
    lines = [line for line in alert_text.splitlines() if line.strip()]
    failed = set()
    if not SUBJECT.match(lines[0]):
        failed.add("AS-2")
    present = [line for line in lines if line in HEADINGS]
    if present != HEADINGS or not any(l.startswith("1. ") for l in do_now_steps(lines)):
        failed.add("AS-3")
    elif any(re.search(r"nothing to do|no action", s, re.I) for s in do_now_steps(lines)):
        failed.add("rule-3")
    return failed


class StandardTest(unittest.TestCase):
    def setUp(self):
        self.text = read("standard.md")

    def test_five_rules_present(self):
        rules = section(self.text, "The five rules")
        self.assertEqual(len(re.findall(r"^[1-5]\. ", rules, re.M)), 5)

    def test_every_as_rule_has_a_heading(self):
        for n in range(1, 14):
            self.assertRegex(self.text, r"(?m)^### AS-%d " % n)

    def test_every_check_id_is_listed(self):
        for check_id in CHECK_IDS:
            self.assertRegex(self.text, r"(?m)^- %s: " % re.escape(check_id), check_id)

    def test_cloud_specific_ids_sit_in_the_appendix(self):
        appendix = self.text.split("## Appendix")[1]
        for check_id in (i for i in CHECK_IDS if i.startswith(("GCP-", "TF-"))):
            self.assertIn("- %s:" % check_id, appendix)

    def test_levels_mechanisms_in_preference_order(self):
        levels = section(self.text, "Levels per family")
        names = ["Code-computed level marker", "Floor and ceiling band",
                 "Query lower unless higher", "Budget thresholds"]
        for number, name in enumerate(names, 1):
            self.assertRegex(levels, r"(?m)^%d\. %s\." % (number, name))

    def test_marker_rule_is_equality_on_a_structured_field(self):
        marker = re.search(r"^1\. Code-computed.*$", self.text, re.M).group(0)
        for phrase in ("structured field", "field equality", "never message text", "no request data"):
            self.assertIn(phrase, marker)

    def test_disk_example_and_only_highest_open(self):
        levels = section(self.text, "Levels per family")
        self.assertIn("disk 80% P3, 90% P2, 95% P1", levels)
        self.assertIn("Only the highest open level counts", levels)


class TextTemplateTest(unittest.TestCase):
    def setUp(self):
        self.fences = fences("text-template.md")
        self.good = {k: v for k, v in self.fences.items() if k.startswith("good:")}
        self.bad = {k: v for k, v in self.fences.items() if k.startswith("bad:")}

    def test_two_good_and_two_bad_fences(self):
        self.assertEqual(sorted(self.good), ["good:probe-p2", "good:ttl-tile"])
        self.assertEqual(sorted(self.bad), ["bad:static-4xx-p1", "bad:ttl-alert"])
        self.assertEqual(len(self.fences), 4)

    def test_probe_p2_passes_every_alert_rule(self):
        body = self.good["good:probe-p2"]
        self.assertEqual(failed_rules(body), set())
        self.assertRegex(body.splitlines()[0], r"^\[P2\] ")

    def test_ttl_tile_is_a_decision_with_a_reason(self):
        body = self.good["good:ttl-tile"]
        self.assertRegex(body, r"(?m)^Decision: tile$")
        self.assertRegex(body, r"(?m)^Reason: .+")

    def test_each_bad_fence_fails_exactly_the_rule_it_names(self):
        named = []
        text = read("text-template.md")
        for label, body in self.bad.items():
            after = text.split(body, 1)[1]
            rule = re.search(r"Fails: (\S+)", after).group(1)
            named.append(rule)
            self.assertEqual(failed_rules(body), {rule}, label)
        self.assertEqual(len(set(named)), 2)


class ReviewChecklistTest(unittest.TestCase):
    def setUp(self):
        self.text = read("review-checklist.md")

    def test_sections_in_order(self):
        headings = re.findall(r"^## (.+)$", self.text, re.M)
        self.assertEqual(headings[:4], ["Product", "Architect", "DevOps", "SRE consolidation"])

    def test_every_role_line_cites_a_standard_item(self):
        cite = re.compile(r"AS-\d+|rule [1-5]|§17")
        for role in ("Product", "Architect", "DevOps"):
            lines = [l for l in section(self.text, role).splitlines() if l.startswith("- ")]
            self.assertTrue(lines, role)
            for line in lines:
                self.assertRegex(line, cite)

    def test_review_form_has_exactly_three_marked_sections(self):
        form = fences("review-checklist.md")["review-form"]
        markers = re.findall(r"^<!-- alert-review: (\w+) AL-NN -->$", form, re.M)
        self.assertEqual(markers, ["product", "architect", "devops"])

    def test_alert_issue_form_exists(self):
        form = fences("review-checklist.md")["issue-form"]
        self.assertIn("Title: AL-NN: <subject>", form)
        self.assertIn("Label: alert-review", form)

    def test_consolidation_rules(self):
        consolidation = section(self.text, "SRE consolidation")
        for phrase in ("`approved`", "`in-review`", "The owner decides disputes",
                       "Read only the marked role sections",
                       "Issue comments", "never count as a review"):
            self.assertIn(phrase, consolidation)


if __name__ == "__main__":
    unittest.main()
