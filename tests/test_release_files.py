"""The release files must agree with the plugin: version, agent count, eval count."""

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"


STATE_FIX = "add the state folder (`~/.software-factory`) to `sandbox.filesystem.allowWrite` in `~/.claude/settings.json`"

AGENT_DISPLAY_NAMES = {
    "team-lead": "Team Lead",
    "triage-classifier": "Triage Classifier",
    "product-manager": "Product Manager",
    "project-manager": "Project Manager",
    "software-architect": "Software Architect",
    "software-developer": "Software Developer",
    "test-automation-engineer": "Test Automation Engineer",
    "exploratory-qa-engineer": "Exploratory QA Engineer",
    "devops-engineer": "DevOps Engineer",
    "finops-engineer": "FinOps Engineer",
    "security-engineer": "Security Engineer",
    "ux-ui-designer": "UX/UI Designer",
    "performance-engineer": "Performance Engineer",
    "sre-engineer": "SRE Engineer",
    "dba": "DBA",
    "retro": "Retro",
}


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


class ReleaseFilesTests(unittest.TestCase):
    def test_plugin_version_matches_newest_changelog_heading(self):
        version = json.loads(read("plugin/.claude-plugin/plugin.json"))["version"]
        newest = re.search(r"^## (\d+\.\d+\.\d+)", read("CHANGELOG.md"), re.M).group(1)
        self.assertEqual(version, newest)

    def test_root_version_pointer_matches_plugin_version(self):
        plugin = json.loads(read("plugin/.claude-plugin/plugin.json"))["version"]
        root = json.loads(read(".claude-plugin/plugin.json"))["version"]
        self.assertEqual(root, plugin)

    def test_readme_current_version_matches_plugin(self):
        version = json.loads(read("plugin/.claude-plugin/plugin.json"))["version"]
        self.assertIn(f"Current version: {version}.", read("README.md"))

    def test_readme_agent_count_matches_agent_files(self):
        count = len(list((PLUGIN / "agents").glob("*.md")))
        self.assertIn(f"{count} agents, what each one does", read("README.md"))

    def test_readme_eval_count_matches_eval_prompts(self):
        count = len(list((ROOT / "evals").glob("*/prompt.md")))
        self.assertIn(f"{count} behavior evals", read("README.md"))

    def test_readme_test_count_matches_test_functions(self):
        # Count what unittest loads, so inherited tests are included.
        count = unittest.defaultTestLoader.discover(str(ROOT / "tests")).countTestCases()
        self.assertIn(f"{count} offline tests", read("README.md"))

    def test_github_access_defaults_to_auto_in_the_contract_and_the_facts_template(self):
        contract = read("plugin/reference/handoff-contract.md")
        self.assertIn("set only by the user, default `auto`", contract)
        self.assertIn("With `mcp`, the tools are required", contract)
        phases = read("plugin/reference/team-lead-phases.md")
        self.assertIn("- GitHub access: auto (default) | gh | mcp", phases)
        self.assertIn('1. **"Auto (Recommended)"**', phases)

    def test_blocked_for_missing_github_tools_applies_only_under_mcp(self):
        for name, auto_clause in (
            ("plugin/agents/project-manager.md", "Under `auto`, if the tools are missing, use `gh`"),
            ("plugin/agents/product-manager.md", "under `auto` with the tools missing"),
        ):
            text = read(name)
            self.assertIn(auto_clause, text, name)
            self.assertEqual(text.count("return `Status: blocked` and say the GitHub MCP server"), 1, name)
        self.assertIn(
            "Under `mcp`, the tools are required: if they are missing, return `Status: blocked`",
            read("plugin/agents/project-manager.md"),
        )

    def test_readme_has_a_retro_row_that_does_not_overclaim_privacy(self):
        row = next(line for line in read("README.md").splitlines() if line.startswith("| **Retro**"))
        self.assertIn("your messages are never quoted", row)
        self.assertNotIn("never leave it", row)

    def test_retro_skill_and_wiring(self):
        skill = read("plugin/skills/retro/SKILL.md")
        self.assertIn("name: retro\n", skill)
        review = skill.split("## `review`", 1)[1].split("## Run a retro now", 1)[0]
        self.assertLess(review.index("`<CHECK> check <entry file>`"), review.index("create branch"))
        self.assertNotIn("python3 -c", skill)
        self.assertIn("json.dumps", review)
        self.assertIn("`withdrawn`", review)
        self.assertIn("`<CHECK> scrub <changed files> --strict`", review)
        self.assertIn("--due-out <folder>/`", skill)
        self.assertIn("must sit inside `<STATE>/retros/`", skill)
        self.assertIn("never a worktree path", skill)
        self.assertIn("reach only `<folder>/work/` and `<STATE>/upstream/`", skill)
        self.assertIn("Run folder `<folder>`", skill)
        self.assertIn("retro-scan --project <project> [--branch <branch>] [--since <since>] --out", skill)  # #203
        self.assertIn("Add `--branch <branch>` only when the user named a branch", skill)
        self.assertIn("`--since <since>` only when the user gave a start date", skill)
        self.assertIn("`$SOFTWARE_FACTORY_HOME`", read("plugin/skills/session-setup/SKILL.md"))
        lead = read("plugin/agents/team-lead.md")
        self.assertIn("whose file name the brain does not yet name", lead)
        self.assertIn("Apply \"The factory brain\" rules", lead)
        setup = read("plugin/skills/session-setup/SKILL.md")
        self.assertNotIn("always ask", setup)
        self.assertIn("Do not offer auto-fix", setup)
        self.assertNotIn("`auto-fix`", setup)
        self.assertNotIn("auto-fix", read("CHANGELOG.md").split("## ", 2)[1])
        self.assertNotIn("auto-fix", read("README.md"))
        self.assertIn("- **Overlay**: the overlay lines for this role", read("plugin/agents/team-lead.md"))

    def test_readme_team_table_lists_every_agent(self):
        # An agent added without a display name here fails the test on purpose.
        table = read("README.md").split("## Meet the team", 1)[1].split("\n## ", 1)[0]
        for path in sorted((PLUGIN / "agents").glob("*.md")):
            display_name = AGENT_DISPLAY_NAMES.get(path.stem)
            self.assertIsNotNone(display_name, f"add {path.stem} to AGENT_DISPLAY_NAMES")
            self.assertIn(f"| **{display_name}** |", table, path.stem)

    def test_provenance_records_tester_army_e2e(self):
        provenance = read("docs/provenance.md")
        for needle in ("tester-army/e2e", "2026-11-02", "Apache-2.0"):
            self.assertIn(needle, provenance)

    def test_both_readmes_show_the_state_folder_fix(self):
        for name in ("README.md", "plugin/README.md"):
            self.assertIn(STATE_FIX, read(name), name)

    def test_prod_only_note_allows_a_merge_and_a_non_prod_dir_apply_and_keeps_the_rest_asked(self):
        for name in ("README.md", "plugin/README.md"):
            note = next(line for line in read(name).splitlines() if line.startswith("- **Fewer prompts with"))
            allowed = note.split("It allows ", 1)[1].split(". A workspace", 1)[0]
            self.assertIn("`gh pr merge`", allowed, name)
            self.assertIn("non-prod `dir:` folder", allowed, name)
            self.assertIn("A workspace, `destroy`, `-target`, a symlinked folder and anything the hook cannot prove still ask", note, name)
            self.assertIn("`Bash(gh pr merge *)`", note, name)
            self.assertIn("keep your ask rules for `terraform destroy`", note, name)

    def test_prod_only_note_says_default_and_lists_the_known_limits(self):
        for name in ("README.md", "plugin/README.md"):
            note = next(line for line in read(name).splitlines() if line.startswith("- **Fewer prompts with"))
            self.assertNotIn("ruleset or branch protection", note, name)
            for fragment in (
                "the default; `Approvals: all` is the opt-out",
                "base branch can be changed in the second between the hook's check and the merge, unless the Prod branches require an approving review",
                "cannot see shell aliases, or edits to `.git/config` made through file edits",
                "state folder (including its overlay) stays writable by the session",
                "edits both local copies of the project facts can remove the facts' `cmd:` asks",
                "xargs chained with another wrapper",
                "known gaps",
            ):
                self.assertIn(fragment, note, f"{name}: {fragment}")

    def test_status_row_is_event_driven_and_names_the_cadence_setting(self):
        row = next(line for line in read("README.md").splitlines() if line.startswith("| `/software-factory:status`"))
        self.assertNotIn("every 15 minutes", row)
        self.assertIn("row change or a gate", row)
        self.assertIn("`Status cadence`", row)

    def test_project_manager_uses_github_tools_first_and_single_gh_calls_as_fallback(self):
        text = read("plugin/agents/project-manager.md")
        for fragment in (
            "GitHub tools first, `gh` as the fallback",
            "unless `project-facts.md` says `GitHub access: gh`",
            "one command per Bash call",
            "`-R <owner/repo>` on every `gh issue` and `gh label` call",
            "`--owner <owner>` on every `gh project` call",
            "never turn the sandbox off for `gh`",
            "`projects_write`",
        ):
            self.assertIn(fragment, text)

    def test_project_manager_tools_frontmatter_keeps_github_tools_and_bash(self):
        tools = re.search(r"^tools: (.*)$", read("plugin/agents/project-manager.md"), re.M).group(1)
        self.assertEqual(
            tools,
            "Read, Grep, Glob, Bash, mcp__github__issue_read, mcp__github__list_issues, "
            "mcp__github__search_issues, mcp__github__issue_write, mcp__github__sub_issue_write, mcp__github__add_issue_comment, "
            "mcp__github__list_label, mcp__github__label_write, mcp__github__projects_get, "
            "mcp__github__projects_list, mcp__github__projects_write",
        )

    def test_release_files_contain_no_em_dash(self):
        for name in ("CHANGELOG.md", "README.md", "plugin/README.md", "docs/TRUST.md", "docs/provenance.md"):
            self.assertNotIn("\N{EM DASH}", read(name), name)


if __name__ == "__main__":
    unittest.main()
