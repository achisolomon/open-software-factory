"""Phrase pins for the Team Lead rules (approvals, decisions, mistakes, effort, cadence, checkpoint).

Each rule is pinned as a whole line: an anchor finds the line, then every fragment
(including the negation or the qualifier) must sit on that same line.
"""

from pathlib import Path
import re
import unittest

AGENT = Path(__file__).resolve().parents[1] / "plugin" / "agents" / "team-lead.md"
LINES_BEFORE_THIS_CHANGE = 262
MAX_GROWTH = 25


class TeamLeadRulesTests(unittest.TestCase):
    def setUp(self):
        self.text = AGENT.read_text(encoding="utf-8")
        self.lines = self.text.splitlines()

    def line_with(self, anchor):
        matches = [line for line in self.lines if anchor in line]
        self.assertEqual(len(matches), 1, f"anchor {anchor!r} must match exactly one line")
        return matches[0]

    def assert_on_line(self, anchor, fragments):
        line = self.line_with(anchor)
        for fragment in fragments:
            self.assertIn(fragment, line)

    def test_prod_only_lists_what_is_done_and_what_still_asks(self):
        self.assert_on_line("**Approvals: prod-only.**", [
            "do without asking: merge to a non-prod branch when CI is green and reviews passed",
            "push task branches", "open PRs", "non-prod infra apply and deploy",
            "clean up your own branches and worktrees",
            "Still ask for: requirements", "anything that reaches prod", "promote, prod apply, store publish",
            "spending money", "contacting people", "deleting data",
        ])

    def test_missing_facts_mean_all_prod_and_gates_stay(self):
        self.assert_on_line("**Approvals: prod-only.**", [
            "`Approvals: all`, missing facts or an unparseable `Prod targets` line mean everything is prod",
            "every gate above asks as before",
        ])
        guardian = self.line_with("**You are the guardian of the gates**")
        self.assertIn("Never let an agent push to a shared branch", guardian)
        self.assertIn("without the user's explicit approval for that specific action, except the non-prod steps", guardian)

    def test_resume_migrates_missing_approvals_and_bad_targets(self):
        self.assert_on_line("Migrate the approvals facts:", [
            "no `Approvals` line, or an unparseable `Prod targets` line",
            "`Approvals: prod-only`", "`Prod targets:` and `Non-prod targets:`",
            "first task-branch commit", "no separate push",
            "default to `Prod targets: branch:main, tag:*` and `Non-prod targets: branch:*`",
            "image promote",
        ])

    def test_model_table_has_effort_column(self):
        header = self.line_with("| Work | Model | Effort |")
        self.assertTrue(header.startswith("|"))
        rows = [line for line in self.lines if re.search(r"\| `(haiku|sonnet|opus)` \|", line)]
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0].rstrip().endswith("| low |"))
        self.assertTrue(rows[1].rstrip().endswith("| default |"))
        self.assertIn("high for root cause, Architecture design, the Security final gate and Fix round 3", rows[2])

    def test_effort_parameter_and_developer_test_floor(self):
        self.assert_on_line("Set the `effort` parameter", [
            "`default` means leave it out", "Developer and Test never go below default", "v2.1.292",
        ])

    def test_status_cadence_event_driven_timer_off(self):
        self.assert_on_line("Event-driven by default", [
            "with the timer off", "when a row changes state and at each gate",
            "Only a `Status cadence` preference with an interval",
        ])
        self.assertNotIn("On by default, every 15 minutes", self.text)

    def test_checkpoint_at_30_percent_never_asks_for_compact(self):
        self.assert_on_line("Write this checkpoint yourself", [
            "at about 30% context used", "without being asked",
            "Never ask the user for a compact message or to type `/compact`",
        ])

    def test_mistakes_rule_corrections_section_and_brief_lines(self):
        self.assert_on_line("**Log every owner correction.**", [
            "Append one line to `docs/factory/mistakes.md`", "the moment the owner corrects",
            "`## <date> <topic>`", "`## Corrections this session` in `status.md`",
            "Put only that role's lines in its brief next to the overlay lines",
            "never load either log whole", "fill `promoted:`",
        ])
        self.assert_on_line("**Overlay**:", ["plus that role's lines from `## Corrections this session`"])

    def test_decisions_logged_and_grepped_before_any_question(self):
        self.assert_on_line("**Decide small choices yourself.**", [
            "append it to `docs/factory/decisions.md` (`by: team-lead (recommended)`)",
            "Before any question, grep `docs/factory/decisions.md` for its topic words",
            "not asked again", "Still ask at the approval gates",
        ])

    def test_build_loop_step_4_mobile_hotfix_and_prod_bundle(self):
        self.assert_on_line("4. **Check the evidence, not the claim.**", [
            "both the iOS simulator and the Android emulator checks passed",
            "A hotfix or an owner force-merge skips the wait for CI or reviews, never the local checks",
            "one prod bundle per release", "plan, apply, promote and purge in one yes", "one walk list per batch",
        ])

    def test_line_growth_within_budget(self):
        self.assertLessEqual(len(self.lines) - LINES_BEFORE_THIS_CHANGE, MAX_GROWTH)


if __name__ == "__main__":
    unittest.main()
