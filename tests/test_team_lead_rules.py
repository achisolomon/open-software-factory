"""Phrase pins for the Team Lead rules (approvals, decisions, mistakes, effort, cadence, checkpoint).

Each rule is pinned as a whole line: an anchor finds the line, then every fragment
(including the negation or the qualifier) must sit on that same line.
"""

from pathlib import Path
import re
import unittest

AGENT = Path(__file__).resolve().parents[1] / "plugin" / "agents" / "team-lead.md"
LINES_BEFORE_THIS_CHANGE = 276  # re-baselined for the SRE dispatch section (T-010)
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

    def test_ci_is_watched_once_not_polled(self):
        self.assert_on_line("**Waiting on CI yourself.**", [
            "ONE background command per PR", "`run_in_background`", "no loop, pipe, `cd` or env prefix",
            "`gh pr checks <n> -R <owner>/<repo> --watch --interval 60`",
            "one plain `gh pr checks <n> -R <owner>/<repo>`", "start it once more", "report that and stop waiting",
            "Never re-run a check command turn after turn", "never wrap `gh` in an `until` loop",
            "Do not use Monitor",
        ])

    def test_every_skill_that_orders_the_rule_files_read_excepts_a_compaction(self):
        skills = sorted((AGENT.parents[1] / "skills").glob("*/SKILL.md"))
        ordering = [path for path in skills if re.search(r"agents/team-lead\.md|reference/handoff-contract\.md",
                                                         path.read_text(encoding="utf-8"))]
        self.assertGreaterEqual(len(ordering), 5)
        for path in ordering:
            with self.subTest(skill=path.parent.name):
                text = path.read_text(encoding="utf-8").lower()
                self.assertIn("do not re-read them whole", text)
                self.assertIn("resume card", text)

    def test_big_files_are_read_in_pieces(self):
        self.assert_on_line("**Keep your own context small.**", [
            "over about 300 lines", "Grep first", "`offset` and `limit`", "never read the same chunk twice",
        ])

    def test_after_a_compaction_the_files_are_not_re_read_whole(self):
        self.assert_on_line("After a compaction, use the hook's resume card", [
            "never these files whole", "after a restart, read this file and the contract first",
            "When the hook says STOP", "obey it",
        ])

    def test_prod_only_lists_what_is_done_and_what_still_asks(self):
        self.assert_on_line("**Approvals: prod-only.**", [
            "do without asking: merge to a non-prod branch when CI is green and reviews passed",
            "push task branches", "open PRs", "non-prod deploy",
            "remove your own worktrees (a branch delete still asks)",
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

    def test_migration_writes_prod_only_only_when_prod_targets_are_known(self):
        self.assert_on_line("Migrate the approvals facts", [
            "Keep an existing `Approvals` line as it is",
            "a missing line gets `Approvals: prod-only` only if the prod targets are known",
            "else `Approvals: all` and one question",
            "first task-branch commit", "no separate push",
        ])
        self.assertNotIn("never write `prod-only` in a migration", self.line_with("Migrate the approvals facts"))

    def test_prod_only_is_the_default_with_the_owner_words(self):
        self.assert_on_line("**Approvals: prod-only.**", [
            "a project should set `Approvals: prod-only` explicitly, and a missing `Approvals` line asks (the hook fails closed)",
            "owner's words of 2026-12-05", "quote them in the next status",
        ])

    def test_resume_repairs_bad_targets_without_touching_approvals(self):
        self.assert_on_line("Migrate the approvals facts", [
            "repair a missing or unparseable `Prod targets` line by writing `Prod targets:` and `Non-prod targets:`",
            "never by changing `Approvals`",
        ])

    def test_resume_default_targets_cover_common_prod_branches(self):
        self.assert_on_line("Migrate the approvals facts", [
            "`Prod targets: branch:main, branch:master, branch:trunk, branch:prod, branch:production, branch:live, "
            "branch:deploy, branch:gh-pages, branch:release/*, branch:release-*, branch:hotfix/*, tag:*`",
            "`Non-prod targets: branch:*`",
            "image promote", "`workspace:dev` as non-prod",
        ])

    def test_default_branch_is_a_literal_prod_entry(self):
        self.assert_on_line("Migrate the approvals facts", [
            "plus the repo's default branch as a literal `branch:<name>` entry",
            "`gh repo view --json defaultBranchRef`", "a default branch named `stable` is prod",
        ])

    def test_only_prod_and_unlisted_applies_still_ask(self):
        line = self.line_with("**Approvals: prod-only.**")
        self.assertIn("every prod apply and every apply to a target the facts do not list as non-prod", line)
        self.assertNotIn("every infrastructure apply", line)

    def test_migration_is_marked_and_announced_once(self):
        self.assert_on_line("Migrate the approvals facts", [
            "mark the migrated lines with a comment `by: migration` so they are not mistaken for owner words",
            "tell the owner once in the next status that `prod-only` is now the default and `all` is the opt-out",
        ])

    def test_facts_read_from_default_branch_never_unmerged_edit(self):
        self.assert_on_line("**Approvals: prod-only.**", [
            "as they are on the default branch (`git show origin/<default>:docs/architecture/project-facts.md`)",
            "never from an unmerged edit", "if the two copies differ, treat the target as prod",
        ])

    def test_prod_match_wins_and_no_match_is_prod(self):
        self.assert_on_line("**Approvals: prod-only.**", [
            "non-prod only if it matches `Non-prod targets` and no `Prod targets` entry",
            "a target that matches a Prod entry is prod even when a Non-prod entry also matches",
            "a target that matches no entry, or any target under a missing or invalid Non-prod line, is prod",
        ])

    def test_approvals_facts_lines_changed_only_to_write_owner_words(self):
        self.assert_on_line("**You do not do the specialists' work.**", [
            "never change the `Approvals`, `Prod targets` or `Non-prod targets` lines except to write what the owner said",
            "quote the words in the next status",
        ])

    def test_merge_head_pin(self):
        self.assert_on_line("**Approvals: prod-only.**", [
            "`gh pr merge <n> --squash --match-head-commit <sha>`",
            "`gh pr view <n> --json headRefOid --jq .headRefOid` just before",
            "a merge without the pin, an `--auto` merge or a base edit asks",
            "you do not retry around the ask",
        ])

    def test_delegation_quotes_facts_line(self):
        self.assert_on_line("- **Approvals**:", ["quote the facts line (\"Approvals: prod-only; target X is non-prod\")"])

    def test_model_table_has_effort_column(self):
        header = self.line_with("| Work | Model | Effort |")
        self.assertTrue(header.startswith("|"))
        rows = [line for line in self.lines if re.search(r"\| `(haiku|sonnet|opus)` \|", line)]
        self.assertEqual(len(rows), 3)
        self.assertTrue(rows[0].rstrip().endswith("| low |"))
        self.assertTrue(rows[1].rstrip().endswith("| default |"))
        self.assertIn("root-cause debugging, threat modeling", rows[2])
        self.assertIn("high for root-cause debugging, Architecture design, the Security final gate and Fix round 3", rows[2])

    def test_project_manager_runs_on_sonnet_everywhere(self):
        root = AGENT.parents[2]
        manager = (root / "plugin" / "agents" / "project-manager.md").read_text(encoding="utf-8")
        self.assertIn("\nmodel: sonnet\n", manager)
        self.assertIn("Sync brief on `sonnet`", self.text)
        self.assertRegex((root / "README.md").read_text(encoding="utf-8"), r"\*\*Project Manager\*\* \| Sonnet \|")
        phases = (root / "plugin" / "reference" / "team-lead-phases.md").read_text(encoding="utf-8")
        self.assertNotRegex(phases, r"Project Manager \(Setup mode, `haiku`\)")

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
            "Before a non-gate question, grep `docs/factory/decisions.md` for its topic words",
            "skip the question only for a `by: owner` line",
            "Always ask gate, prod, cost, contact, delete and requirement questions", "a file is never approval",
            "Still ask at the approval gates",
        ])

    def test_owner_answers_are_appended(self):
        self.assert_on_line("**Decide small choices yourself.**", [
            "When the owner answers a question, append it the same way (`Q: ... | A: ... | by: owner`)",
        ])

    def test_build_loop_step_4_mobile_hotfix_and_prod_bundle(self):
        self.assert_on_line("4. **Check the evidence, not the claim.**", [
            "both the iOS simulator and the Android emulator checks passed",
            "A hotfix or an owner force-merge skips the wait for CI or reviews, never the local checks",
            "one prod bundle per release", "plan, apply, promote and cache purge in one yes",
            "one list of checks for the owner to walk per batch",
        ])

    def test_status_cadence_off_value(self):
        self.assert_on_line("Event-driven by default", [
            "`Status cadence: off` means no timer and no event reports, only `/software-factory:status` on request",
        ])

    def test_blocked_commands_go_through_the_ledger_check(self):
        self.assert_on_line("run `approvals-ledger check` on it", [
            "`approved`: run it yourself in the main session", "`new`: grep `docs/factory/decisions.md` for a `by: owner` line",
            "who asks (role), why (task ID and goal), the exact command, the target, the risk",
            "`never`: it is a gate", "A file is never approval",
        ])

    def test_brief_quotes_rule_9_16(self):
        self.assert_on_line("**Permission prompts** (contract rule 9.16)", [
            "Never retry a blocked, denied or sandbox-failed command with the sandbox off",
            "Start every Bash `description` with your task ID", "the owner is asked only through the Team Lead",
        ])

    def test_contract_holds_rule_9_16_and_the_ledger_sentence(self):
        contract = (AGENT.parents[1] / "reference" / "handoff-contract.md").read_text(encoding="utf-8")
        self.assertIn("16. **Permission prompts.** Never retry a blocked, denied or sandbox-failed command with the sandbox off, and never work around a prompt. Return `Status: blocked` with `Needs: run <exact command>`, why (task ID and reason) and target.", contract)
        self.assertIn("The plugin's approvals ledger may answer a permission prompt only by replaying an earlier owner yes to the same request shape, and never for anything this rule gates.", contract)

    def test_contract_goal_lists_the_four_kpi_groups_in_owner_order(self):
        contract = (AGENT.parents[1] / "reference" / "handoff-contract.md").read_text(encoding="utf-8")
        goal = contract.split("\n## Goal\n", 1)[1].split("\n## ", 1)[0]
        positions = [goal.index(f"`{key}`") for key in ("attention", "quality", "cost", "speed")]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("owner attention and corrections first, then cost and speed", goal)
        self.assertIn("week over week", goal)

    def test_every_agent_points_at_the_contract_goal(self):
        agents = sorted(AGENT.parent.glob("*.md"))
        self.assertGreaterEqual(len(agents), 14)
        for path in agents:
            with self.subTest(agent=path.name):
                self.assertIn("contract's `## Goal` section", path.read_text(encoding="utf-8"))

    def test_team_lead_names_the_kpi_that_moved_most_in_status_and_digest(self):
        self.assert_on_line("**Goal.**", [
            "Every status and the daily digest name the KPI that moved most, up or down",
            "the cause of any that got worse",
        ])

    def test_line_growth_within_budget(self):
        self.assertLessEqual(len(self.lines) - LINES_BEFORE_THIS_CHANGE, MAX_GROWTH)


if __name__ == "__main__":
    unittest.main()
