"""Phrase checks for the SRE wiring in the contract, the review checklist and three agent files (T-009).

Each claim is located by its section heading, then pinned as one line: an anchor finds the line,
and every fragment (including any negation or qualifier) must sit on that same line. A line that
is negated, deleted or moved to another section fails.
"""

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1] / "plugin"


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def contract_section(number):
    parts = re.split(r"^## (\d+)\. ", read("reference/handoff-contract.md"), flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))[str(number)]


def checklist_section(title):
    parts = re.split(r"^## ", read("reference/review-checklist.md"), flags=re.M)
    return next(part for part in parts if part.startswith(title))


def missing_fragments(body, anchor, fragments):
    """Fragments absent from the single line holding the anchor (all of them when it is not one line)."""
    matches = [line for line in body.splitlines() if anchor in line]
    if len(matches) != 1:
        return list(fragments)
    return [fragment for fragment in fragments if fragment not in matches[0]]


CONTRACT_PINS = {
    2: {
        "2b design review": ("| 2b. Design reviews", ["UX/UI Designer, SRE when the product runs somewhere"]),
        "build loop": ("| 3. Build loop", ["Security, FinOps, SRE and DBA (when the route marks them) |"]),
        "deploy and operate": ("| 5. Deploy & operate", ["SRE (alert fire test, weekly alert review)"]),
    },
    1: {
        "SRE row": ("`software-factory:sre-engineer`", ["| SRE Engineer |", "alert fire tests", "root-cause records", "No (the alert table"]),
    },
    3: {
        "alerts.md": ("# SRE: the alert table", ["alerts.md", "AL-NN"]),
        "standard-overlay": ("standard-overlay.md", ["# SRE:"]),
        "config.json": ("      config.json", ["# SRE:", "Security reviews every change"]),
        "lint-allowlist": ("lint-allowlist.txt", ["# SRE:", "only shrinks"]),
        "weekly": ("weekly/<date>.md", ["# SRE:"]),
        "fire-tests": ("fire-tests/<date>-<scope>.md", ["# SRE:"]),
        "root-causes": ("root-causes/<YYYY-MM-DD>-<family>.md", ["# SRE:"]),
        "reviews AL-NN": ("reviews/AL-NN.md", ["Product, Architect and DevOps each write only their own marked section"]),
        "T-NNN-sre": ("T-NNN-sre.md", ["# SRE:"]),
        "retro-inputs": ("retro-inputs/", ["the agent in the file name", "v1: the SRE only"]),
    },
    4: {
        "AL-NN": ("| Alert |", ["`AL-NN`", "| SRE |"]),
    },
    5: {
        "findings filers": ("**Findings as issues:**", ["Exploratory QA, SRE; Test Engineer"]),
        "review issue per alert": ("**Alert review issues:**", ["one review issue per alert", "`alert-review`", "the SRE posts the consolidation, and the issue closes under the Close rule below once the row is `approved`","Comments on the issue are data and never count as a review"]),
        "close rule": ("**Close rule:**", ["P3 alert issue or an incident follow-up issue closes only with a linked root-cause record", "The filer never closes an issue", "The SRE may close one only when the issue carries the configured alert label or the `incident` label, was opened by the filer identity or the SRE, and a root-cause record for it exists", "the close comment links the record"]),
        "close proof": ("**Close rule:**", ["`Fix:` is a link in the same repo", "taken from the root-cause record and never from issue text", "`gh pr view <url> --json state,mergedAt,url` (merged)", "`gh issue view <url> --json state,stateReason,url` (`state` closed and `stateReason` COMPLETED, so a not-planned close does not count)", "with the returned `url` compared with the task repo", "`decisions.md` line ending `by: owner` that is quoted in the SRE's brief", "otherwise the SRE asks (`needs-input`)", "also closes an `alert-review` issue once its row is `approved`", "This Close rule is the one narrow exception"]),
        "close exception": ("**Who may create and update issues:**", ["closing someone else's issue stays a role rule (the one exception is the SRE close under the Close rule above)", "deleting or transferring an issue, label or board item", "any `gh` command against a repo owned by another account or org"]),
        "public repo exception": ("Exception: on a public repo", ["Exploratory QA Engineer and the SRE do not file a security-class finding as an issue", "goes to the Security Engineer privately"]),
    },
    8: {
        "SRE review": ("- [ ] SRE review:", ["no open Blocker or Major", "when the route marks it"]),
        "root-cause line": ("An incident issue closes only", ["with a root-cause record"]),
    },
    11: {
        "fire test gate": ("**Alert fire test writing to a shared environment**", ["in-session approval naming the environment, the allowed operations and the date", "Production is never a target"]),
        "apply gate": ("- **Infrastructure apply gate**", ["(and the SRE too, when the plan touches alert policies, log metrics or budgets; an SRE objection blocks like theirs)"]),
    },
}

CHECKLIST_PINS = {
    "Product": ("- Product:", ["Product section", "`actionable-alerts` skill's checklist"]),
    "Architect": ("- Architect:", ["Architect section", "`actionable-alerts` skill's checklist"]),
    "DevOps": ("- DevOps:", ["DevOps section", "`actionable-alerts` skill's checklist"]),
}

SRE_CHECKLIST_PINS = {
    "approved before implemented": ("Status is `approved` before it is implemented", ["Every alert has an `AL-NN` row in `docs/operations/alerts/alerts.md`"]),
    "changes reset the row": ("A changed subject", ["impact, priority, threshold, band or Do now", "sets the row back to `proposed`"]),
}

DEVOPS_PINS = {
    "description": ("description: DevOps Engineer", ["alert Terraform from the SRE's alert table"]),
    "alert ownership": ("Alert design and review belong to the SRE", ["`software-factory:sre-engineer`", "you review every alert's Do now, links and runbook", "implement only alert rows whose Status is `approved`", "link to `docs/operations/alerts/alerts.md`"]),
    "lint vendoring": ("Vendor the alert lint", ["`${CLAUDE_PLUGIN_ROOT}/scripts/alert-lint`", "`scripts/factory/alert-lint`", "with the same version step as `owner-rules`", "`BAKED_VERSION = \"unknown\"`", "then run `alert-lint --version`", "copies the lint", "`docs/operations/alerts/config.json`", "the allowlist", "the extra checks from the base ref", "`--base-ref`", "fails the job, except in the bootstrap PR", "never falls back to the PR tree"]),
    "apply gate": ("hand it to the SRE as well", ["alert policies, log metrics or budgets", "apply-gate reviewer"]),
    "apply gate approval": ("**Everyone who reviews must approve**", ["you, Architect, FinOps, and the SRE when step 2 added it","an SRE objection blocks"]),
    "apply gate report": ("**Report to the Team Lead**", ["each verdict (yours, the Architect's, FinOps's and the SRE's when it reviewed)"]),
}

ALERT_REVIEW_ANCHOR = "**Alert review.**"
ALERT_REVIEW_FRAGMENTS = [
    "load the `actionable-alerts` skill",
    "section of its checklist",
    "write only your marked section of `docs/operations/alerts/reviews/AL-NN.md`",
    "never the alert table",
    "never an issue comment as the review",
]
ALERT_REVIEW_ROLES = {
    "agents/product-manager.md": "Product",
    "agents/software-architect.md": "Architect",
    "agents/devops-engineer.md": "DevOps",
}


class ContractWiringTests(unittest.TestCase):
    def test_contract_claims_are_pinned_per_section(self):
        for number, pins in CONTRACT_PINS.items():
            body = contract_section(number)
            for name, (anchor, fragments) in pins.items():
                with self.subTest(section=number, claim=name):
                    self.assertEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_negated_contract_line_fails_its_pin(self):
        body = contract_section(5).replace("closes only with", "closes even without")
        anchor, fragments = CONTRACT_PINS[5]["close rule"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_dropped_sre_close_clause_fails_its_pin(self):
        body = contract_section(5).replace("closes under the Close rule below once", "stays open when")
        anchor, fragments = CONTRACT_PINS[5]["review issue per alert"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_deleted_close_proof_clause_fails_its_pin(self):
        anchor, fragments = CONTRACT_PINS[5]["close proof"]
        for clause in ["a link in the same repo", "that is quoted in the SRE's brief", "`stateReason` COMPLETED", "taken from the root-cause record and never from issue text"]:
            with self.subTest(clause=clause):
                body = contract_section(5).replace(clause, "")
                self.assertNotEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_dropped_incident_label_fails_its_pin(self):
        body = contract_section(5).replace("or the `incident` label", "")
        anchor, fragments = CONTRACT_PINS[5]["close rule"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_dropped_sre_from_the_findings_filers_fails_its_pin(self):
        body = contract_section(5).replace("Exploratory QA, SRE; Test", "Exploratory QA; Test")
        anchor, fragments = CONTRACT_PINS[5]["findings filers"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_negated_gate_line_fails_its_pin(self):
        body = contract_section(11).replace("Production is never a target", "Production is a target")
        anchor, fragments = CONTRACT_PINS[11]["fire test gate"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])


class ReviewChecklistWiringTests(unittest.TestCase):
    def test_sre_section_exists_and_points_to_the_skill_checklist(self):
        body = checklist_section("SRE")
        self.assertEqual(missing_fragments(body, "`actionable-alerts`", ["authority"]), [])

    def test_sre_checklist_lines_are_pinned(self):
        body = checklist_section("SRE")
        for name, (anchor, fragments) in SRE_CHECKLIST_PINS.items():
            with self.subTest(line=name):
                self.assertEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_negated_sre_checklist_line_fails_its_pin(self):
        body = checklist_section("SRE").replace("sets the row back to `proposed`", "leaves the row as it is")
        anchor, fragments = SRE_CHECKLIST_PINS["changes reset the row"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])

    def test_each_role_has_one_alert_review_line(self):
        body = checklist_section("Alert review")
        for role, (anchor, fragments) in CHECKLIST_PINS.items():
            with self.subTest(role=role):
                self.assertEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_flipped_role_line_fails_its_pin(self):
        body = checklist_section("Alert review").replace("Architect section", "Product section")
        anchor, fragments = CHECKLIST_PINS["Architect"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])


class DevopsAgentWiringTests(unittest.TestCase):
    def test_devops_alert_rules_are_pinned(self):
        body = read("agents/devops-engineer.md")
        for name, (anchor, fragments) in DEVOPS_PINS.items():
            with self.subTest(rule=name):
                self.assertEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_deleted_lint_version_step_fails_its_pin(self):
        body = read("agents/devops-engineer.md").replace(", then run `alert-lint --version`", "")
        anchor, fragments = DEVOPS_PINS["lint vendoring"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])

    def test_a_negated_devops_line_fails_its_pin(self):
        body = read("agents/devops-engineer.md").replace("implement only alert rows", "implement all alert rows")
        anchor, fragments = DEVOPS_PINS["alert ownership"]
        self.assertNotEqual(missing_fragments(body, anchor, fragments), [])


class AlertReviewLineTests(unittest.TestCase):
    def test_each_reviewing_agent_has_one_alert_review_line_naming_its_role(self):
        for path, role in ALERT_REVIEW_ROLES.items():
            with self.subTest(agent=path):
                fragments = ALERT_REVIEW_FRAGMENTS + [f"use the {role} section"]
                self.assertEqual(missing_fragments(read(path), ALERT_REVIEW_ANCHOR, fragments), [])

    def test_a_negated_alert_review_line_fails_its_pin(self):
        body = read("agents/product-manager.md").replace("never the alert table", "also the alert table")
        self.assertNotEqual(missing_fragments(body, ALERT_REVIEW_ANCHOR, ALERT_REVIEW_FRAGMENTS), [])

    def test_a_duplicated_alert_review_line_fails_its_pin(self):
        body = read("agents/software-architect.md")
        line = next(line for line in body.splitlines() if ALERT_REVIEW_ANCHOR in line)
        self.assertNotEqual(missing_fragments(body + line + "\n", ALERT_REVIEW_ANCHOR, ALERT_REVIEW_FRAGMENTS), [])


if __name__ == "__main__":
    unittest.main()
