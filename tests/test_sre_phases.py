"""Phrase checks for the SRE steps in the phase playbook.

Each rule is pinned as a whole line: an anchor finds the line inside its section, then every
fragment must sit on that same line, and negations are rejected, so a rule that is flipped,
deleted or moved fails.
"""

from pathlib import Path
import unittest

PHASES = Path(__file__).resolve().parents[1] / "plugin" / "reference" / "team-lead-phases.md"
NEGATIONS = (" not ", " never ", " no ", " skip")


def section(body, title, next_title):
    return body.split(title, 1)[1].split(next_title, 1)[0]


def line_with(body, anchor):
    matches = [line for line in body.splitlines() if anchor in line]
    assert len(matches) == 1, f"anchor {anchor!r} must match exactly one line, got {len(matches)}"
    return matches[0]


class SrePhaseTests(unittest.TestCase):
    def setUp(self):
        body = PHASES.read_text(encoding="utf-8")
        self.design = section(body, "# 2b. Design reviews", "# 4. Release readiness")
        self.deploy = section(body, "# 5. Deploy and operate", "# Infrastructure apply gate")
        self.apply_gate = section(body, "# Infrastructure apply gate", "# Status board template")

    def assertPinned(self, block, anchor, fragments):
        line = line_with(block, anchor)
        for fragment in fragments:
            self.assertIn(fragment, line)
        for negation in NEGATIONS:
            self.assertNotIn(negation, line.lower())

    def test_design_review_names_the_sre_and_its_alert_table(self):
        self.assertPinned(self.design, "- **SRE design review**", ["SRE", "Design review mode", "`opus`", "alerts.md", "`proposed`"])

    def test_three_role_review_runs_in_parallel_and_the_sre_consolidates(self):
        self.assertPinned(
            self.design,
            "- **Three-role alert review**",
            [
                "after the SRE design review",
                "Product Manager",
                "Architect",
                "DevOps",
                "in parallel",
                "only its own section of `reviews/AL-NN.md`",
                "SRE consolidates",
                "owner decides every dispute",
            ],
        )

    def test_three_role_review_comes_after_the_sre_design_review(self):
        self.assertLess(self.design.index("**SRE design review**"), self.design.index("**Three-role alert review**"))

    def test_gate_two_summary_includes_alert_table_and_open_disputes(self):
        line = line_with(self.design, "- **Gate 2**")
        for fragment in ("Gate 2 summary also includes the alert table", "every open dispute"):
            self.assertIn(fragment, line)

    def test_alert_changes_are_fire_tested_on_dev_before_the_prod_bundle(self):
        self.assertPinned(
            self.deploy,
            "- **Alert changes go to dev first.**",
            ["applied to dev", "fire-tested on dev", "every level", "before the prod bundle", "fire test link"],
        )

    def test_weekly_review_lists_incidents_without_a_root_cause_and_issue_stays_open(self):
        line = line_with(self.deploy, "- **Operate: weekly review.**")
        for fragment in (
            "lists every P1 or P2 incident without a root-cause record",
            "open P3 issue without one",
            "stays open until the record exists",
        ):
            self.assertIn(fragment, line)

    def test_apply_gate_adds_the_sre_for_alert_plans(self):
        line = line_with(self.apply_gate, "2. Once DevOps has a self-reviewed plan")
        for fragment in ("touches alert policies, log metrics or budgets", "add the **SRE** as a reviewer", "same parallel step"):
            self.assertIn(fragment, line)


if __name__ == "__main__":
    unittest.main()
