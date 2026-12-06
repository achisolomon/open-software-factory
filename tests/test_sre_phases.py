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


class SrePhaseTests(unittest.TestCase):
    def setUp(self):
        body = PHASES.read_text(encoding="utf-8")
        self.design = section(body, "# 2b. Design reviews", "# 4. Release readiness")
        self.deploy = section(body, "# 5. Deploy and operate", "# Infrastructure apply gate")
        self.apply_gate = section(body, "# Infrastructure apply gate", "# Status board template")

    def line_with(self, block, anchor):
        matches = [line for line in block.splitlines() if anchor in line]
        if len(matches) != 1:
            self.fail(f"anchor {anchor!r} must match exactly one line, got {len(matches)}")
        return matches[0]

    def assertPinned(self, block, anchor, fragments, allow_negation=False):
        line = self.line_with(block, anchor)
        for fragment in fragments:
            self.assertIn(fragment, line)
        if not allow_negation:
            for negation in NEGATIONS:
                self.assertNotIn(negation, line.lower())

    def test_design_review_names_the_sre_and_its_alert_table(self):
        self.assertPinned(
            self.design,
            "- **SRE design review**",
            ["SRE", "Design review mode", "`opus`", "`docs/operations/alerts/alerts.md`", "`proposed`"],
        )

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
                "only its own section of `docs/operations/alerts/reviews/AL-NN.md`",
                "SRE consolidates",
                "owner decides every dispute",
            ],
        )

    def test_three_role_review_comes_after_the_sre_design_review(self):
        self.assertLess(self.design.index("**SRE design review**"), self.design.index("**Three-role alert review**"))

    def test_gate_two_summary_includes_alert_table_and_open_disputes(self):
        self.assertPinned(
            self.design,
            "- **Gate 2**",
            ["Gate 2 summary also includes the alert table", "every open dispute"],
        )

    def test_alert_changes_are_fire_tested_on_dev_before_the_prod_bundle(self):
        self.assertPinned(
            self.deploy,
            "- **Alert changes go to dev first.**",
            [
                "applied to dev",
                "fire-tested on dev",
                "every level",
                "before the prod bundle",
                "needs the user's approval naming the environment, the operations and the date",
                "contract section 11",
                "even under `Approvals: prod-only`",
                "fire test link",
            ],
        )

    def test_fire_test_bullet_sits_after_the_bundle_and_smoke_bullets_it_follows(self):
        bundle = self.deploy.index("**One prod bundle per release.**")
        smoke = self.deploy.index("**Post-deploy smoke.**")
        fire = self.deploy.index("**Alert changes go to dev first.**")
        self.assertLess(bundle, smoke)
        self.assertLess(smoke, fire)
        self.assertEqual(self.deploy[bundle:smoke].count("\n- "), 1)  # only the smoke bullet's own marker sits between them

    def test_weekly_review_lists_incidents_without_a_root_cause_and_points_to_the_close_rule(self):
        self.assertPinned(
            self.deploy,
            "- **Operate: weekly review.**",
            [
                "lists every P1 or P2 incident in the window without a root-cause record",
                "open P3 issue without one",
                "stays open under the Close rule in contract section 5",
                "only the SRE closes it",
            ],
        )

    def test_apply_gate_adds_the_sre_for_alert_plans(self):
        self.assertPinned(
            self.apply_gate,
            "2. Once DevOps has a self-reviewed plan",
            ["touches alert policies, log metrics or budgets", "add the **SRE** as a reviewer", "same parallel step"],
        )

    def test_apply_gate_collects_every_verdict_and_re_reviews_with_every_reviewer(self):
        collect = self.line_with(self.apply_gate, "3. Collect every verdict")
        for fragment in ("and the SRE when step 2 added it", "If any reviewer requests changes", "re-run **every** review"):
            self.assertIn(fragment, collect)
        for stale in ("three verdicts", "either reviewer", "both"):
            self.assertNotIn(stale, collect)

    def test_apply_gate_presents_every_verdict_once_every_reviewer_approves(self):
        present = self.line_with(self.apply_gate, "4. Once every reviewer approves")
        self.assertIn("every verdict", present)
        self.assertNotIn("three verdicts", present)


if __name__ == "__main__":
    unittest.main()
