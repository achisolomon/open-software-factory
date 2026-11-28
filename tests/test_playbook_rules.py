"""Phrase checks for the phase playbook, the contract artifact map, factory-init and the health skill.

Each rule is pinned as a whole line: an anchor finds the line, then every fragment must sit on
that same line, so a rule that is flipped, deleted or moved fails.
"""

from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1] / "plugin"
FIX_LINE = "add the state dir (`~/.software-factory`) to `sandbox.filesystem.allowWrite` in `~/.claude/settings.json`"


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

    def test_prod_and_non_prod_targets_lines_carry_the_grammar(self):
        prod = line_with(self.template, "- Prod targets:")
        for kind in ("branch:", "tag:", "dir:", "workspace:", "cmd:`"):
            self.assertIn(kind, prod)
        self.assertIn("- Non-prod targets: branch:*", self.template)

    def test_business_checks_line_is_optional(self):
        self.assertIn("optional", line_with(self.template, "- Business checks:"))

    def test_status_cadence_defaults_to_event_driven(self):
        line = line_with(self.template, "- Status cadence:")
        self.assertIn("event-driven (default)", line)
        self.assertNotIn("every 15 minutes", line)


class InitPhaseTests(unittest.TestCase):
    def setUp(self):
        phases = text("reference/team-lead-phases.md")
        self.init = section(phases, "# Init phase", "# GitHub access")

    def test_prod_targets_asked_once_with_main_recommended(self):
        line = line_with(self.init, "Then ask once which targets are prod")
        self.assertIn("`main` is prod (Recommended)", line)
        self.assertIn("`Prod targets: branch:main, tag:*`", line)

    def test_options_list_has_an_approvals_row(self):
        self.assertIn('1. "Prod-only (Recommended)"', self.init)
        self.assertIn("`Approvals: prod-only`", self.init)
        self.assertIn("`Approvals: all`", self.init)

    def test_missing_prod_targets_is_all_prod(self):
        self.assertIn("treated as all prod", self.init)


class DeployPhaseTests(unittest.TestCase):
    def setUp(self):
        phases = text("reference/team-lead-phases.md")
        self.deploy = section(phases, "# 5. Deploy and operate", "# Infrastructure apply gate")

    def test_smoke_runs_on_public_hostname_never_the_tag_url(self):
        line = line_with(self.deploy, "**Post-deploy smoke.**")
        self.assertIn("public hostname, never the tag URL", line)

    def test_smoke_has_all_six_checks(self):
        for check in (
            "The page loads.",
            "Every script and style the page references fetches.",
            "The HTML has no long cache lifetime.",
            "An upload without a content length works.",
            "returns 202",
            "The platform push check passes, when the project has one.",
        ):
            with self.subTest(check=check):
                self.assertIn(check, self.deploy)

    def test_failed_smoke_rolls_back_and_blocks_promote(self):
        line = line_with(self.deploy, "**A failed smoke rolls back and blocks the promote.**")
        self.assertIn("Roll back", line)
        self.assertIn("do not promote", line)

    def test_one_prod_bundle_per_release(self):
        line = line_with(self.deploy, "**One prod bundle per release.**")
        for fragment in ("the plan", "the apply", "the promote", "the cache purge", "one walk list per batch"):
            self.assertIn(fragment, line)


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
        self.assertIn("Grep this file for the topic words before you ask any question.", self.decisions)


class ContractArtifactMapTests(unittest.TestCase):
    def test_new_artifacts_are_in_the_map_with_an_owner(self):
        contract = text("reference/handoff-contract.md")
        for name, owner in (("owner-rules.md", "Test Engineer"), ("mistakes.md", "Team Lead"), ("decisions.md", "Team Lead")):
            with self.subTest(artifact=name):
                self.assertIn(owner, line_with(contract, f"    {name} "))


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

    def test_asks_approvals_and_prod_targets_once(self):
        line = line_with(self.skill, "Include Approvals")
        self.assertIn("asked once", line)
        self.assertIn("`main` is prod (Recommended)", line)


class HealthSkillTests(unittest.TestCase):
    def setUp(self):
        self.skill = text("skills/health/SKILL.md")

    def test_warns_when_prod_only_and_an_ask_rule_matches_merge_or_apply(self):
        line = line_with(self.skill, "**Approval prompts.**")
        for fragment in ("`Approvals: prod-only`", "`gh pr merge`", "`terraform ... apply`", "is `warn`"):
            self.assertIn(fragment, line)

    def test_quotes_the_lines_to_remove_and_stays_read_only(self):
        line = line_with(self.skill, "**Approval prompts.**")
        self.assertIn("Quote the exact lines to remove", line)
        self.assertIn("(read only)", line)
        self.assertIn("Never edit the files yourself", line)

    def test_check_ids_stay_sequential(self):
        self.assertIn("\n7. **Version.**", self.skill)


class StyleTests(unittest.TestCase):
    def test_files_without_older_em_dashes_stay_clean(self):
        for path in ("reference/team-lead-phases.md", "skills/health/SKILL.md"):
            with self.subTest(path=path):
                self.assertNotIn(chr(0x2014), text(path))


if __name__ == "__main__":
    unittest.main()
