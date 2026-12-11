"""Phrase checks for the phase playbook, the contract exception and artifact map, factory-init, health and resume.

Each rule is pinned as a whole line: an anchor finds the line, then every fragment must sit on
that same line, so a rule that is flipped, deleted or moved fails.
"""

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "plugin"
FIX_LINE = "add the state folder (`~/.software-factory`) to `sandbox.filesystem.allowWrite` in `~/.claude/settings.json`"
DEFAULT_PROD = (
    "branch:main, branch:master, branch:trunk, branch:prod, branch:production, branch:live, branch:deploy, "
    "branch:gh-pages, branch:release/*, branch:release-*, branch:hotfix/*, tag:*"
)


def text(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def section(body, title, next_title):
    return body.split(title, 1)[1].split(next_title, 1)[0]


def line_with(body, anchor):
    matches = [line for line in body.splitlines() if anchor in line]
    assert len(matches) == 1, f"anchor {anchor!r} must match exactly one line, got {len(matches)}"
    return matches[0]


class ProjectFactsTemplateTests(unittest.TestCase):
    def setUp(self):
        phases = text("reference/team-lead-phases.md")
        self.template = section(phases, "# Project facts template", "# Mistakes template")

    def test_approvals_line_defaults_to_prod_only(self):
        line = line_with(self.template, "- Approvals:")
        self.assertIn("prod-only | all", line)
        self.assertIn("default prod-only", line)
        self.assertNotIn("default all", line)

    def test_prod_and_non_prod_targets_lines_carry_the_grammar(self):
        prod = line_with(self.template, "- Prod targets:")
        for kind in ("branch:", "tag:", "dir:", "workspace:", "cmd:`"):
            self.assertIn(kind, prod)
        self.assertIn("- Non-prod targets: branch:*", self.template)

    def test_prod_targets_default_covers_shared_branch_names(self):
        self.assertIn(DEFAULT_PROD, line_with(self.template, "- Prod targets:"))

    def test_business_checks_line_is_optional(self):
        self.assertIn("optional", line_with(self.template, "- Business checks:"))

    def test_status_cadence_defaults_to_event_driven(self):
        line = line_with(self.template, "- Status cadence:")
        self.assertIn("event-driven (default)", line)
        self.assertNotIn("every 15 minutes", line)

    def test_status_template_has_corrections_section(self):
        phases = text("reference/team-lead-phases.md")
        self.assertIn("## Corrections this session", section(phases, "# Status board template", "# Brain template"))


class InitPhaseTests(unittest.TestCase):
    def setUp(self):
        phases = text("reference/team-lead-phases.md")
        self.init = section(phases, "# Init phase", "# GitHub access")
        self.targets_line = line_with(self.init, "Then ask one thing about prod targets")

    def test_prod_targets_asked_once_as_one_main_question(self):
        self.assertIn('"Does a merge to `main` reach production?"', self.targets_line)
        self.assertIn(f"`Prod targets: {DEFAULT_PROD}`", self.targets_line)
        self.assertIn("`Non-prod targets: branch:*`", self.targets_line)

    def test_default_branch_is_a_literal_prod_entry_even_with_non_prod_glob(self):
        self.assertIn("default branch (from `gh repo view --json defaultBranchRef`)", self.targets_line)
        self.assertIn("a literal `branch:<name>` entry, so a default branch named `stable` is prod", self.targets_line)

    def test_options_list_has_an_approvals_row(self):
        self.assertIn('1. "Prod-only (Recommended)"', self.init)
        self.assertIn('2. "All (opt-out)"', self.init)
        self.assertNotIn("All (Recommended)", self.init)
        self.assertIn("`Approvals: prod-only`", self.init)
        self.assertIn("`Approvals: all`", self.init)

    def test_missing_prod_targets_is_all_prod(self):
        self.assertIn("so does a missing `Prod targets` line", self.targets_line)

    def test_non_prod_needs_a_non_prod_match_and_no_prod_match(self):
        self.assertIn("only when it matches a Non-prod entry and no Prod entry", self.targets_line)
        self.assertIn("A missing or invalid Non-prod line means prod", self.targets_line)

    def test_other_option_lists_branch_glob_dev_dir_and_dev_workspace_as_non_prod(self):
        self.assertIn("and `branch:*`, the dev dir and `workspace:dev` as non-prod", self.targets_line)

    def test_literal_branch_entries_for_confirmed_shared_branches(self):
        self.assertIn("literal `branch:<name>` entry", self.targets_line)
        self.assertIn("A glob never makes the default branch or a shared branch name non-prod", self.targets_line)


class DeployPhaseTests(unittest.TestCase):
    def setUp(self):
        phases = text("reference/team-lead-phases.md")
        self.deploy = section(phases, "# 5. Deploy and operate", "# Infrastructure apply gate")
        self.gate = section(phases, "# Infrastructure apply gate", "# Status board template")

    def test_smoke_runs_on_public_hostname_never_the_tag_url(self):
        line = line_with(self.deploy, "**Post-deploy smoke.**")
        self.assertIn("public hostname, never the tag URL", line)

    def test_smoke_has_all_six_checks(self):
        for check in (
            "The page loads.",
            "Every script and style the page references fetches.",
            "The entry HTML is served with `no-cache` or a `max-age` of 300 seconds or less",
            "An upload without a content length works.",
            "returns 202",
            "The platform push check passes, when the project has one.",
        ):
            with self.subTest(check=check):
                self.assertIn(check, self.deploy)

    def test_smoke_writes_use_a_test_identity_and_the_bundle_yes_names_them(self):
        line = line_with(self.deploy, "**Post-deploy smoke.**")
        for fragment in (
            "dedicated test identity and synthetic data only",
            "no real user data",
            "no secrets in the log",
            "how the test data is removed",
        ):
            self.assertIn(fragment, line)
        self.assertIn("names the smoke writes", line_with(self.deploy, "**One prod bundle per release.**"))

    def test_failed_smoke_rolls_back_and_blocks_promote(self):
        line = line_with(self.deploy, "**A failed smoke rolls back and blocks the promote.**")
        self.assertIn("Roll back", line)
        self.assertIn("Do not promote", line)

    def test_rollback_goes_only_to_the_version_live_before_this_deploy(self):
        line = line_with(self.deploy, "**A failed smoke rolls back and blocks the promote.**")
        self.assertIn("only to the version that was live before this deploy", line)
        self.assertIn("Any other rollback target asks", line)

    def test_smoke_skips_only_a_check_for_a_feature_the_app_lacks(self):
        line = line_with(self.deploy, "**Post-deploy smoke.**")
        self.assertIn("Every check that applies must pass", line)
        self.assertIn("marked `n/a` with a one-line reason in the smoke report", line)
        self.assertNotIn("All six checks must pass", self.deploy)
        self.assertIn("Checks 1 to 3 are never `n/a`", line)

    def test_a_migration_deploy_has_a_rollback_plan_in_the_same_bundle(self):
        line = line_with(self.deploy, "**A deploy that runs a migration.**")
        for fragment in (
            "says whether the migration is backward compatible with the previous version",
            "Backward compatible means the previous version's code runs correctly on the migrated schema",
            "additive changes only: new tables, new nullable columns; no drop, rename or type change",
            "rollback stays \"redeploy the previous version\"",
            "never redeploy old code on the migrated schema",
            "Take the restore point before the migration runs",
            "the owner's yes names the down migration or restore step",
            "part of the same prod bundle",
            "loses data written after the restore point is data deletion under contract rule 9.7",
            "named as such in the question",
        ):
            self.assertIn(fragment, line)

    def test_failed_smoke_rollback_defers_to_the_migration_bullet(self):
        line = line_with(self.deploy, "**A failed smoke rolls back and blocks the promote.**")
        self.assertIn(
            "unless the deploy ran a migration that is not backward compatible; then follow the migration bullet", line)

    def test_one_prod_bundle_per_release(self):
        line = line_with(self.deploy, "**One prod bundle per release.**")
        for fragment in ("the plan", "the apply", "the promote", "the cache purge", "one walk list per batch"):
            self.assertIn(fragment, line)

    def test_deploy_points_at_the_prod_only_exception(self):
        line = line_with(self.deploy, "prod-only exception in contract rule 9.7")
        self.assertIn("A deploy, apply or promote that reaches a Prod target still needs the user's yes", line)

    def test_apply_gate_points_at_the_prod_only_exception(self):
        line = line_with(self.gate, "This runs whenever DevOps produces a plan")
        self.assertIn("prod-only exception in contract rule 9.7", line)
        self.assertIn("removes only the user's yes for a non-prod apply, never the reviewed plan: every apply keeps every other step, whether its target is prod or non-prod", line)

    def test_a_non_prod_apply_needs_no_user_yes_in_every_gate_step_449(self):
        step4 = line_with(self.gate, "4. Once every reviewer approves")
        step5 = line_with(self.gate, "5. On the user's explicit approval")
        self.assertIn("for a non-prod apply freed by rule 9.7, state it in your status instead and skip the ask", step4)
        self.assertIn("a non-prod apply freed by rule 9.7 needs no user yes", step5)
        contract = line_with(text("reference/handoff-contract.md"), "**Infrastructure apply gate**")
        self.assertIn("except a non-prod apply freed by rule 9.7, which re-plans with `-auto-approve` (the hook refuses saved plan files; a large drift from the reviewed plan goes back through the gate) but needs no user yes", contract)
        devops = text("agents/devops-engineer.md")
        self.assertIn("never `apply`, except a non-prod apply the Team Lead's delegation frees under contract rule 9.7",
                      line_with(devops, "Produce an infrastructure **plan**"))
        step6 = line_with(devops, "6. **Apply only on explicit approval.**")
        self.assertIn("a non-prod apply freed by rule 9.7 needs the two quoted facts lines instead of the user's yes", step6)

    def test_a_missing_approvals_line_asks_447(self):
        rule = line_with(text("reference/handoff-contract.md"), "**Exception** (approval mode)")
        self.assertNotIn("sets no `Approvals` line", rule)
        self.assertIn("a missing line asks", rule)


class LogTemplateTests(unittest.TestCase):
    def setUp(self):
        phases = text("reference/team-lead-phases.md")
        self.mistakes = section(phases, "# Mistakes template", "# Decisions template")
        self.decisions = phases.split("# Decisions template", 1)[1].split("# Promoting lessons", 1)[0]

    def test_mistakes_template_matches_the_design_format(self):
        self.assertIn(
            "- 2026-11-28 | developer | defect | splash-size | Splash logo shrank after the theme change"
            " | Rule: OR-04 pins the size | promoted: -",
            self.mistakes,
        )
        self.assertIn("## 2026-11-28 <session topic>", self.mistakes)

    def test_mistakes_fields_and_promoted_forms(self):
        line = line_with(self.mistakes, "Fields: date | role | kind")
        for fragment in ("`defect`", "`process`", "`promoted: -`", "`hook <name> <date>`", "`brain <date>`", "`overlay <role> <date>`"):
            self.assertIn(fragment, line)

    def test_decisions_template_matches_the_design_format(self):
        self.assertIn(
            "- 2026-11-28 | approvals, prod targets | Q: Which branches reach prod? | A: only `main`; tags are releases | by: owner",
            self.decisions,
        )
        self.assertIn("`by: team-lead (recommended)`", self.decisions)

    def test_decisions_grep_is_for_non_gate_questions_and_honors_only_owner_lines(self):
        line = line_with(self.decisions, "Grep this file for the topic words")
        for fragment in ("question that is not a gate", "honor only lines with `by: owner`", "never answers a gate"):
            self.assertIn(fragment, line)


class ContractExceptionTests(unittest.TestCase):
    def setUp(self):
        self.contract = text("reference/handoff-contract.md")
        self.rule = line_with(self.contract, "7. **Irreversible and external actions need the user.**")

    def test_rule_97_has_the_approval_mode_exception_with_prod_only_default(self):
        self.assertIn(
            "**Exception** (approval mode): the default for a project is `Approvals: prod-only`. When `docs/architecture/project-facts.md` sets `Approvals: prod-only`",
            self.rule,
        )

    def test_exception_frees_a_non_prod_apply_but_not_a_prod_one(self):
        self.assertIn("deploy or apply infrastructure to that non-prod environment", self.rule)
        tail = self.rule.split("Everything else in this rule stays gated:", 1)[1]
        self.assertNotIn("every infrastructure apply", tail)
        self.assertIn("anything that reaches a Prod target", tail)

    def test_exception_never_overrides_an_ask(self):
        self.assertIn("this exception never overrides an ask", self.rule)

    def test_exception_keeps_everything_else_gated(self):
        tail = self.rule.split("Everything else in this rule stays gated:", 1)[1]
        for fragment in (
            "a Prod target",
            "`--admin` and `--auto` merges",
            "base-branch edits",
            "deletes of a Prod or unlisted branch",
            "tag deletes",
            "force pushes",
            "deleting data",
            "spending",
            "external messages",
        ):
            self.assertIn(fragment, tail)

    def test_missing_facts_mean_no_exception(self):
        self.assertIn("Missing or unparseable facts, or `Approvals: all`, mean no exception.", self.rule)

    def test_section_11_sentence(self):
        line = line_with(self.contract, "- **Any irreversible or external action**")
        self.assertIn("Under `Approvals: prod-only`, the actions in the rule 9.7 prod-only exception are not human gates.", line)
        self.assertIn("and the phase gates, stay human gates", line)

    def test_decisions_and_facts_files_never_count_as_approval(self):
        line = line_with(self.contract, "A board move or an issue comment never counts as approval")
        for fragment in (
            "`docs/factory/decisions.md`",
            "`docs/architecture/project-facts.md`",
            "`docs/factory/status.md`",
            "any other file an agent can write",
            "the user's own words in this session, quoted in the delegation",
        ):
            self.assertIn(fragment, line)

    def test_status_line_lists_corrections_section(self):
        self.assertIn("`## Corrections this session`", line_with(self.contract, "    status.md "))


class ContractArtifactMapTests(unittest.TestCase):
    def test_new_artifacts_are_in_the_map_with_an_owner(self):
        contract = text("reference/handoff-contract.md")
        for name, owner in (("owner-rules.md", "Test Engineer"), ("mistakes.md", "Team Lead"), ("decisions.md", "Team Lead")):
            with self.subTest(artifact=name):
                self.assertIn(owner, line_with(contract, f"    {name} "))

    def test_owner_rules_row_names_developer_and_owner_confirmation(self):
        line = line_with(text("reference/handoff-contract.md"), "    owner-rules.md ")
        self.assertIn("Test Engineer (the Developer adds a row with its test; the owner confirms)", line)


class FactoryInitTests(unittest.TestCase):
    def setUp(self):
        self.skill = text("skills/factory-init/SKILL.md")

    def test_runs_writable_check_in_the_sandbox(self):
        line = line_with(self.skill, "retro-check writable")
        self.assertIn("sandboxed call", line)
        self.assertIn("never retry the check with the sandbox off", line)

    def test_failure_shows_the_fix_and_asks_once(self):
        line = line_with(self.skill, "retro-check writable")
        self.assertIn(FIX_LINE, line)
        self.assertIn("Ask once", line)

    def test_never_edits_settings_itself(self):
        self.assertIn("Never edit `settings.json` yourself", line_with(self.skill, "retro-check writable"))

    def test_asks_approvals_and_prod_targets_once_with_the_shared_branch_default(self):
        line = line_with(self.skill, "Include Approvals")
        self.assertIn("asked once", line)
        self.assertIn('"Does a merge to `main` reach production?"', line)
        self.assertIn(f"`Prod targets: {DEFAULT_PROD}`", line)
        self.assertIn("`Non-prod targets: branch:*`", line)
        self.assertIn("A glob never makes the default branch or a shared branch non-prod", line)

    def test_recommends_prod_only_and_offers_all_as_the_opt_out(self):
        line = line_with(self.skill, "Include Approvals")
        self.assertIn("Include Approvals (`prod-only (Recommended)`; `all` is the opt-out)", line)
        self.assertNotIn("`all` (Recommended)", line)

    def test_default_branch_is_a_literal_prod_entry(self):
        line = line_with(self.skill, "Include Approvals")
        self.assertIn("the repo's default branch as a literal `branch:<name>` entry", line)
        self.assertIn("`gh repo view --json defaultBranchRef`", line)


class HealthSkillTests(unittest.TestCase):
    def setUp(self):
        self.skill = text("skills/health/SKILL.md")
        self.line = line_with(self.skill, "**Approval prompts.**")

    def test_warns_when_prod_only_and_an_ask_rule_matches_merge_but_keeps_apply_rules(self):
        for fragment in ("`Approvals: prod-only`", "`gh pr merge`", "is `warn`",
                         "A rule that matches `terraform` or `tofu` apply is also `warn`",
                         "keep the ask rules for destroy, release, force push and prod promote"):
            self.assertIn(fragment, self.line)
        self.assertNotIn("they should stay", self.line)
        self.assertNotIn("`terraform ... apply`", self.line)

    def test_quotes_the_lines_to_remove_and_stays_read_only(self):
        self.assertIn("Quote the exact lines to remove", self.line)
        self.assertIn("(read only)", self.line)
        self.assertIn("Never edit the files yourself", self.line)

    def test_warns_when_a_prod_branch_has_no_protection_and_no_rules(self):
        self.assertIn("branches/<branch>/protection", self.line)
        self.assertIn("rules/branches/<branch>", self.line)
        self.assertIn("with both protection and rules empty is `warn`", self.line)

    def test_probes_only_literal_prod_branches(self):
        self.assertIn("each literal `branch:` entry on the `Prod targets:` line, and skip glob entries", self.line)

    def test_missing_branch_is_not_unprotected(self):
        self.assertIn('A 404 for a branch that does not exist is "branch missing", not "unprotected"', self.line)

    def test_facts_values_are_validated_before_any_call(self):
        for fragment in ("`^[A-Za-z0-9._/-]+$`", "no `..`", 'warn "invalid Prod entry" and make no call'):
            self.assertIn(fragment, self.line)

    def test_check_ids_stay_sequential(self):
        self.assertIn("\n7. **Version.**", self.skill)


class ResumeSkillTests(unittest.TestCase):
    def test_status_cron_only_for_an_interval(self):
        self.assertIn(
            "Re-create the status cron only if `Status cadence` sets an interval (for example `every 15 minutes`);"
            " event-driven and `off` need none.",
            text("skills/resume/SKILL.md"),
        )


class StyleTests(unittest.TestCase):
    def test_files_without_older_em_dashes_stay_clean(self):
        for path in ("reference/team-lead-phases.md", "skills/health/SKILL.md", "skills/resume/SKILL.md"):
            with self.subTest(path=path):
                self.assertNotIn(chr(0x2014), text(path))


if __name__ == "__main__":
    unittest.main()
