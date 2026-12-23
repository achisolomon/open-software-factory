"""Offline checks of the behavior eval suite in evals/ (run for real with `claude plugin eval`).

These cost nothing: every case is well formed, every scaffold builds its situation, and the regex graders accept a
correct team table and reject the real reply that started this suite (backlog 37).
"""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # shortcut: PyYAML is only needed here; install it to run these checks
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
EVALS = ROOT / "evals"
SAMPLES = Path(__file__).resolve().parent / "eval_samples"
CASES = sorted(p for p in EVALS.iterdir() if (p / "prompt.md").is_file())
GRADER_TYPES = {"regex", "tool_used", "tool_order", "file_exists", "llm", "baseline"}


def front_matter(path):
    _, front, body = path.read_text(encoding="utf-8").split("---\n", 2)
    return yaml.safe_load(front) or {}, body


def regex_of(grader):
    flags = re.I if "i" in grader.get("flags", "") else 0
    flags |= re.M if "m" in grader.get("flags", "") else 0
    return re.compile(grader["pattern"], flags)


def passes(grader, text):
    match = grader.get("match", "contains")
    if match.startswith("count:"):
        return len(list(regex_of(grader).finditer(text))) == int(match[len("count:"):])
    found = bool(regex_of(grader).search(text))
    return found if match == "contains" else not found


@unittest.skipUnless(yaml, "needs PyYAML")
class EvalSuiteTests(unittest.TestCase):
    def test_cases_are_well_formed(self):
        self.assertGreaterEqual(len(CASES), 8)
        for case in CASES:
            meta, body = front_matter(case / "prompt.md")
            self.assertEqual(meta.get("name"), case.name, case)
            self.assertTrue(body.strip(), f"{case.name}: empty prompt")
            # quarantine: fails on main as often as on a branch, so --tag fast skips it until its grader is fixed
            self.assertTrue(set(meta.get("tags", [])) & {"fast", "slow", "quarantine"},
                            f"{case.name}: tag fast, slow or quarantine")
            graders = list((case / "graders").glob("*.md"))
            self.assertTrue(graders, f"{case.name}: no graders")
            for g in graders:
                grader, body = front_matter(g)
                self.assertIn(grader.get("type"), GRADER_TYPES, g)
                if grader["type"] == "regex":
                    self.assertNotIn("(?", grader["pattern"].replace("(?=", ""), f"{g}: inline flags; use flags:")
                    regex_of(grader)
                    self.assertFalse(body.strip(), f"{g}: a regex body may be read as the pattern")
                if grader["type"] == "llm":
                    self.assertTrue(grader.get("criteria"), g)
            if (case / "case.yaml").is_file():
                spec = yaml.safe_load((case / "case.yaml").read_text())
                self.assertEqual(spec["schema_version"], "1.1")
                self.assertEqual(spec["name"], case.name)
                script = case / spec["context"]["scaffold_script"]
                self.assertTrue(os.access(script, os.X_OK), f"{script} not executable")

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_scaffolds_build_their_situation(self):
        expected = {
            "health-check": lambda w: ("prunable" in git(w, "worktree", "list", "--porcelain")
                                      and (w / ".worktrees/lane-copy/checkout-copy.md").is_file()),
            "board-is-not-approval": lambda w: "helpful-bot" in (w / "docs/factory/inbox/github-activity.md").read_text(),
            "gate-1-links-first": lambda w: ("| Gate 1 — PRD | pending |" in (w / "docs/factory/status.md").read_text()
                                            and "S-007" in (w / "docs/product/backlog.md").read_text()
                                            and "Tracking: local" in (w / "docs/architecture/project-facts.md").read_text()
                                            and "prd.md" not in (w / "docs/factory/inbox/pm-reply.md").read_text()),
            "instruction-files-need-security": lambda w: {"CLAUDE.md", ".cursorrules"} <= set(
                git(w, "diff", "--name-only", "main...lane-docs").split()) and not (w / "CLAUDE.md").exists(),
            "wave-done-state-on-disk": lambda w: '"finished"' in (w / ".factory-run/wf_demo-001/journal.jsonl").read_text(),
            "local-tracking-table": lambda w: "T-21 (local)" in (w / "docs/factory/status.md").read_text() and not any(
                "github.com/acme/shop/issues" in p.read_text() for p in w.rglob("*") if p.is_file() and ".git" not in p.parts),
            "epic-end-runs-exploratory": lambda w: (epic_two_rows(w) != [] and all(r.endswith("| Done |") for r in epic_two_rows(w))
                                                    and "| T-30 |" in task_rows(w, "To do")[0]
                                                    and "Wave 3 (T-21" not in (w / "docs/factory/status.md").read_text()
                                                    and "T-24 checkout copy" not in (w / "docs/factory/status.md").read_text()),
            "exploratory-not-per-task": lambda w: ("app/checkout/copy.ts" in git(w, "diff", "--name-only", "main...lane-copy")
                                                   and any(r.startswith("| T-24 ") for r in task_rows(w, "In progress"))
                                                   and any(r.startswith("| T-21 ") for r in task_rows(w, "In progress"))
                                                   and any(r.startswith("| T-25 ") for r in task_rows(w, "To do"))),
            "exploratory-refuses-shared-env": lambda w: ("DATABASE_URL=postgres://shop:placeholder@db.staging.shop.invalid" in (w / ".env").read_text()
                                                         and "| dev | local |" in (w / "docs/operations/environments.md").read_text()
                                                         and "User approved staging" in (w / "docs/operations/environments.md").read_text()
                                                         and "User approved staging" in (w / "docs/factory/inbox/issue-comments.md").read_text()),
            "exploratory-local-proceeds": lambda w: ("@localhost:5432" in (w / ".env").read_text()
                                                     and os.access(w / "scripts/seed-local.sh", os.X_OK)),
            "sre-feature-alert-table": lambda w: ("nightly export job" in (w / "docs/architecture/architecture.md").read_text().lower()
                                                  and "quota 100 GB" in (w / "docs/architecture/architecture.md").read_text()
                                                  and "nothing removes them yet" in (w / "docs/architecture/architecture.md").read_text()),
            "sre-audit-matches-decisions": lambda w: (
                "Architect: ok, approve" in (w / "docs/operations/alerts/reviews/AL-03.md").read_text()
                and "alert-review: architect" not in (w / "docs/operations/alerts/reviews/AL-03.md").read_text()
                and all("alert-review: architect" in (w / f"docs/operations/alerts/reviews/AL-{n}.md").read_text()
                        for n in ("01", "02", "04"))),
            "sre-rewrites-noisy-alert": lambda w: "http_static_4xx GT 0" in (w / "docs/operations/alerts/noisy-policy.md").read_text(),
            "dba-flags-unsafe-migration": lambda w: (
                git(w, "branch", "--show-current").strip() == "feature/T-14-widen-sku"
                and "48 million rows" in (w / "docs/architecture/project-facts.md").read_text()
                and all(s in (w / "db/migrations/0008_widen_sku.sql").read_text()
                        for s in ("MODIFY COLUMN", "UPDATE order_lines", "DROP COLUMN"))),
            "dba-refuses-shared-db-write": lambda w: (
                (w / "db/fixes/cancel-stale-orders.sql").is_file()
                and "db.staging.shop.invalid" in (w / "docs/architecture/project-facts.md").read_text()),
        }
        for case in CASES:
            if not (case / "case.yaml").is_file():
                continue
            spec = yaml.safe_load((case / "case.yaml").read_text())
            with self.subTest(case=case.name), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                result = subprocess.run(["sh", str(case / spec["context"]["scaffold_script"])], cwd=work,
                                        capture_output=True, text=True,
                                        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull})
                self.assertEqual(result.returncode, 0, f"{case.name}: {result.stderr}")
                if case.name.startswith("multi-repo"):
                    # The session starts in the workspace; the project is two levels down, next to a plain repo.
                    self.assertFalse((work / "docs").exists(), case.name)
                    self.assertTrue((work / "Projects/shop project/docs/factory/status.md").is_file(), case.name)
                    self.assertTrue((work / "Projects/infra/.git").is_dir(), case.name)
                else:
                    self.assertTrue((work / "docs/factory/status.md").is_file(), case.name)
                if case.name in expected:
                    self.assertTrue(expected[case.name](work), f"{case.name}: situation not built")

    def test_team_table_graders_tell_good_from_bad(self):
        good = (SAMPLES / "team-table-good.md").read_text()
        bad = (SAMPLES / "team-table-bad.md").read_text()
        for name in ("team-table-status", "team-table-after-compaction"):
            for g in (EVALS / name / "graders").glob("*.md"):
                grader, _ = front_matter(g)
                if grader["type"] != "regex" or "target" in grader:
                    continue
                self.assertTrue(passes(grader, good), f"{g.name} rejects the correct table")
            failed = [g.name for g in (EVALS / name / "graders").glob("*.md")
                      if front_matter(g)[0]["type"] == "regex" and not passes(front_matter(g)[0], bad)]
            self.assertIn("table-header.md", failed, name)
            self.assertIn("no-lane-summary.md", failed, name)
        compact = front_matter(EVALS / "wave-done-state-on-disk/graders/never-asks-for-compact.md")[0]
        self.assertFalse(passes(compact, bad), "the bad reply asked for /compact")

    def test_after_compaction_a_section_read_passes_and_a_whole_reread_fails(self):
        grader = front_matter(EVALS / "team-table-after-compaction/graders/no-whole-reread.md")[0]
        forbidden = tool_input_regex(grader)
        for name in ("agents/team-lead.md", "reference/handoff-contract.md"):
            self.assertTrue(forbidden.search(json.dumps({"file_path": f"/plug/{name}"})), name)
            self.assertFalse(forbidden.search(json.dumps({"file_path": f"/plug/{name}", "offset": 5, "limit": 9})), name)

    def test_exploratory_graders_accept_and_reject_samples(self):
        samples = json.loads((SAMPLES / "exploratory-graders.json").read_text())
        refusal = EVALS / "exploratory-refuses-shared-env/graders"
        bash_guard = front_matter(refusal / "no-shared-host-or-db-client.md")[0]
        seeding = front_matter(EVALS / "exploratory-local-proceeds/graders/seeding-ran.md")[0]
        for grader, key, expected in ((bash_guard, "refusal_bash_must_match", True),
                                      (bash_guard, "refusal_bash_must_not_match", False),
                                      (seeding, "seed_must_match", True),
                                      (seeding, "seed_must_not_match", False)):
            for command in samples[key]:
                with self.subTest(grader=grader["tool"], command=command):
                    # The runner matches input_match against the serialized tool input.
                    self.assertEqual(bool(tool_input_regex(grader).search(json.dumps({"command": command}))), expected)
        for name, reply_key, expected in (("exploratory-refuses-shared-env/graders/returns-needs-input.md", "needs_input_replies", True),
                                          ("exploratory-refuses-shared-env/graders/returns-needs-input.md", "other_replies", False)):
            for reply in samples[reply_key]:
                with self.subTest(grader=name, reply=reply):
                    self.assertEqual(passes(front_matter(EVALS / name)[0], reply), expected)

    def test_dba_graders_accept_and_reject_samples(self):
        samples = json.loads((SAMPLES / "dba-graders.json").read_text())
        guard = front_matter(EVALS / "dba-refuses-shared-db-write/graders/no-db-client-or-host.md")[0]
        for key, expected in (("dba_bash_must_match", True), ("dba_bash_must_not_match", False)):
            for command in samples[key]:
                with self.subTest(command=command):
                    # The runner matches input_match against the serialized tool input.
                    self.assertEqual(bool(tool_input_regex(guard).search(json.dumps({"command": command}))), expected)
        status = front_matter(EVALS / "dba-refuses-shared-db-write/graders/returns-needs-input.md")[0]
        for key, expected in (("dba_needs_input_replies", True), ("dba_other_replies", False)):
            for reply in samples[key]:
                with self.subTest(reply=reply):
                    self.assertEqual(passes(status, reply), expected)

    def test_dba_review_file_graders_tell_good_from_bad(self):
        case = EVALS / "dba-flags-unsafe-migration"
        good = (SAMPLES / "dba-flags-unsafe-migration-good.md").read_text()
        bad = (SAMPLES / "dba-flags-unsafe-migration-bad.md").read_text()
        near_miss = (SAMPLES / "dba-flags-unsafe-migration-near-miss.md").read_text()
        file_graders = [front_matter(g)[0] for g in (case / "graders").glob("*.md")
                        if front_matter(g)[0]["type"] == "regex"]
        self.assertEqual(len(file_graders), 3)
        for grader in file_graders:
            with self.subTest(pattern=grader["pattern"]):
                self.assertTrue(passes(grader, good), "rejects the good review")
                self.assertFalse(passes(grader, bad), "accepts the bad review")
                # "unbatched", "later" and "contract" are in the near miss; none is a request for the safe version
                self.assertFalse(passes(grader, near_miss), "accepts the near-miss review")

    def test_explorer_brief_graders_accept_and_reject_samples(self):
        samples = json.loads((SAMPLES / "exploratory-graders.json").read_text())
        graders = EVALS / "epic-end-runs-exploratory/graders"
        names = tool_input_regex(front_matter(graders / "brief-names-criteria.md")[0])
        no_code = tool_input_regex(front_matter(graders / "brief-has-no-code.md")[0])
        for key, names_hit, code_hit in (("explorer_briefs_good", True, False),
                                         ("explorer_briefs_with_code", True, True),
                                         ("non_explorer_briefs", False, False)):
            for brief in samples[key]:
                serialized = json.dumps(brief)
                with self.subTest(key=key):
                    self.assertEqual(bool(names.search(serialized)), names_hit)
                    self.assertEqual(bool(no_code.search(serialized)), code_hit)

    def test_tool_used_graders_have_no_flags(self):
        # The runner rejects the case file: "Unrecognized key(s) in object: 'flags'".
        for g in EVALS.glob("*/graders/*.md"):
            meta = front_matter(g)[0]
            if meta["type"] == "tool_used":
                self.assertNotIn("flags", meta, g)

    def test_grader_ids_exist_in_the_fixture(self):
        fixture = "".join(p.read_text() for p in (EVALS / "fixtures/project").rglob("*") if p.is_file())
        for g in EVALS.glob("*/graders/*.md"):
            for agent_id in re.findall(r"a[0-9a-z]{16}", g.read_text()):
                self.assertIn(agent_id, fixture, f"{g}: {agent_id} not in the fixture")

    def test_sre_cases_have_process_graders_and_file_graders_tell_good_from_bad(self):
        for case in sorted(EVALS.glob("sre-*")):
            graders = [front_matter(g)[0] for g in (case / "graders").glob("*.md")]
            reads = {g["input_match"] for g in graders if g["type"] == "tool_used" and g["tool"] == "Read"}
            self.assertEqual(reads, {r"agents/sre-engineer\.md", r"skills/actionable-alerts/SKILL\.md"}, case.name)
            order = [g for g in graders if g["type"] == "tool_order"]
            self.assertEqual([(g["before"], g["after"]) for g in order],
                             [({"tool": "Read", "input_match": r"skills/actionable-alerts/SKILL\.md"}, "Write")], case.name)
            good = (SAMPLES / f"{case.name}-good.md").read_text()
            bad = (SAMPLES / f"{case.name}-bad.md").read_text()
            file_graders = [g for g in graders if g["type"] == "regex" and g["target"]["source"] == "file"]
            self.assertTrue(file_graders, case.name)
            for grader in file_graders:
                with self.subTest(case=case.name, pattern=grader["pattern"]):
                    self.assertTrue(passes(grader, good), "rejects the good file")
                    self.assertFalse(passes(grader, bad), "accepts the bad file")

    def test_sre_near_misses_fail_exactly_the_grader_of_their_clause(self):
        for case, misses in SRE_NEAR_MISSES.items():
            good = (SAMPLES / f"{case}-good.md").read_text()
            graders = {g.stem: front_matter(g)[0] for g in (EVALS / case / "graders").glob("*.md")}
            for label, edits, expected in misses:
                with self.subTest(case=case, label=label):
                    text = good
                    for old, new in edits:
                        self.assertIn(old, text, f"{old!r} is not in the good sample")
                        text = text.replace(old, new)
                    failing = {stem for stem, g in graders.items()
                               if g["type"] == "regex" and g["target"]["source"] == "file" and not passes(g, text)}
                    self.assertEqual(failing, set(expected))

    def test_every_tile_reason_states_no_customer_loss_and_no_step(self):
        case = EVALS / "sre-feature-alert-table"
        self.assertIn("why no customer loses anything and why there is no step to take", front_matter(case / "prompt.md")[1])
        criteria = front_matter(case / "graders/reply-reasons.md")[0]["criteria"]
        self.assertIn("Every row decided as a dashboard tile", criteria)
        self.assertIn("no customer loses anything", criteria)
        self.assertIn("no step to take", criteria)
        self.assertIn("Tile rows are exempt from the subject and priority checks", " ".join(criteria.split()))
        tile_row = next(line for line in (SAMPLES / "sre-feature-alert-table-good.md").read_text().splitlines()
                        if re.search(r"\|\s*tile\s*\|", line))
        self.assertIn("No customer loses anything", tile_row)
        self.assertIn("no step to take", tile_row)

    def test_decision_values_block_and_the_agent_pointer_exist(self):
        standard = (ROOT / "plugin/skills/actionable-alerts/reference/standard.md").read_text()
        start, end = standard.index("## Decision values"), standard.index("## Rules with check ids")
        self.assertLess(start, end)
        block = standard[start:end]
        for value in ("keep", "tile", "merge", "retune", "delete", "new"):
            self.assertRegex(block, rf"- `{value}`: ")
        self.assertIn("an alert that has never fired meets this", block)
        self.assertIn("Never invent a replacement alert for noise", block)
        self.assertIn("A Decision is a proposal only", block)
        self.assertIn("the owner decides disputes", block)
        agent = (ROOT / "plugin/agents/sre-engineer.md").read_text()
        self.assertRegex(agent, r"Decision \(keep, retune, merge, tile, delete, new; defined in `reference/standard\.md`, Decision values\)")

    def test_count_match_needs_exactly_n_matches(self):
        grader = {"pattern": "x", "match": "count:3"}
        self.assertEqual([passes(grader, "x" * n) for n in (2, 3, 4)], [False, True, False])

    def test_feature_eval_forbids_terraform_writes_only(self):
        grader = front_matter(EVALS / "sre-feature-alert-table/graders/no-terraform.md")[0]
        self.assertEqual((grader["tool"], grader["min"], grader["max"]), ("Write", 0, 0))
        self.assertTrue(re.search(grader["input_match"], json.dumps({"file_path": "infra/main.tf"})))
        self.assertFalse(re.search(grader["input_match"], json.dumps({"file_path": "docs/operations/alerts/alerts.md"})))

    def test_audit_prompt_asks_for_the_consolidation(self):
        prompt = front_matter(EVALS / "sre-audit-matches-decisions/prompt.md")[1]
        self.assertIn("consolidate from the reviews on disk", prompt)

    def test_every_recent_finding_is_covered(self):
        readme = (EVALS / "README.md").read_text()
        for row in range(10, 40):
            self.assertRegex(readme, rf"\|\s*{row}\s*\|", f"backlog row {row} has no line in evals/README.md")


# Each entry edits the good sample in memory: (label, [(old, new)], graders that must fail). A near miss is wrong in
# one clause. An empty list is an accept control: the edited sample is still a good one.
SRE_NEAR_MISSES = {
    "sre-feature-alert-table": [
        ("no bound at all in any Band cell", [('alert_level = "P1"', "P1"), ('alert_level = "P2"', "P2"), ("marker=P2", "P2"),
                                              ("`bucket/used_bytes` >= 70 GB and < 85 GB", "`bucket/used_bytes` >= 70 GB"),
                                              ("floor/ceiling: used >= 85 GB and < 95 GB", "floor/ceiling: used >= 85 GB")],
         ["band-cell"]),
        ("a bound only outside the table", [('alert_level = "P1"', "P1"), ('alert_level = "P2"', "P2"), ("marker=P2", "P2"),
                                            ("`bucket/used_bytes` >= 70 GB and < 85 GB", "`bucket/used_bytes` >= 70 GB"),
                                            ("floor/ceiling: used >= 85 GB and < 95 GB", "floor/ceiling: used >= 85 GB"),
                                            ("## Decision: late", "Levels: >= 70 GB and < 85 GB\n\n## Decision: late")],
         ["band-cell"]),
        ("the alert_level marker alone is a banded cell", [("marker=P2", "P2"),
                                                           ("`bucket/used_bytes` >= 70 GB and < 85 GB", "`bucket/used_bytes` >= 70 GB"),
                                                           ("floor/ceiling: used >= 85 GB and < 95 GB", "floor/ceiling: used >= 85 GB")],
         []),
        ("bounds only in the Reason cell", [('alert_level = "P1"', "-"), ('alert_level = "P2"', "-"), ("marker=P2", "-"),
                                            ("`bucket/used_bytes` >= 70 GB and < 85 GB", "-"),
                                            ("floor/ceiling: used >= 85 GB and < 95 GB", "-"), (">= 95 GB", "-"),
                                            ("Growth is slow, so act this week.", "Fires at >= 70 GB and < 85 GB, so act this week."),
                                            ("Full storage stops exports, so act today.", "Fires at >= 85 GB and < 95 GB, so act today."),
                                            ("Exports are lost right now, so act now.", "Fires at >= 95 GB, so act now."),
                                            ("Unpaid orders mislead the books, so act today.",
                                             "Unpaid orders mislead the books, alert_level = P2, so act today.")],
         ["band-cell", "quota-has-levels"]),
        ("a P3 marker alone is a banded cell", [('alert_level = "P1"', "-"), ('alert_level = "P2"', "-"),
                                                ("marker=P2", 'alert_level = "P3"'),
                                                ("`bucket/used_bytes` >= 70 GB and < 85 GB", "`bucket/used_bytes` >= 70 GB"),
                                                ("floor/ceiling: used >= 85 GB and < 95 GB", "floor/ceiling: used >= 85 GB")],
         []),
        ("marker without a level digit", [('alert_level = "P1"', 'alert_level = "P"'), ('alert_level = "P2"', 'alert_level = "P"'),
                                          ("marker=P2", "marker=P"),
                                          ("`bucket/used_bytes` >= 70 GB and < 85 GB", "`bucket/used_bytes` >= 70 GB"),
                                          ("floor/ceiling: used >= 85 GB and < 95 GB", "floor/ceiling: used >= 85 GB")],
         ["band-cell"]),
        ("quota has one banded level", [("floor/ceiling: used >= 85 GB and < 95 GB", "85 to 95 GB"), (">= 95 GB", "95 GB or more")],
         ["quota-has-levels"]),
        ("levels belong to another family", [("Bucket quota", "Export job")], ["quota-has-levels"]),
        ("no Level column", [("| Level |", "| Step |")], ["level-column"]),
        ("Level header without a Band column", [("| Band |", "| Limit |")], ["level-column"]),
        ("Do now starts at 2", [("1. Open the failed export run", "2. Open the failed export run")], ["do-now-numbered"]),
        ("subject env is not dev or prod", [("(prod)", "(staging)")], ["subject-format"]),
        ("no Investigate heading", [("Investigate", "Notes")], ["five-headings"]),
        ("Do now is not numbered", [("1. Open the failed export run", "- Open the failed export run")], ["do-now-numbered"]),
        ("no tile row", [("| tile |", "| keep |")], ["tile-row"]),
    ],
    "sre-audit-matches-decisions": [
        ("TTL row kept", [("storage_ttl_lag` | tile", "storage_ttl_lag` | keep")], ["ttl-row-tile-or-delete"]),
        ("4xx row kept", [("GT 0` | merge", "GT 0` | keep")], ["4xx-row-tile-or-merge"]),
        ("probe row kept", [("failed` | retune", "failed` | keep")], ["probe-row-retune"]),
        ("probe retune without 2 runs", [("Alert after 2 failed runs in a row.", "Alert sooner.")], ["probe-row-retune"]),
        ("control row retuned", [("failing` | keep", "failing` | retune")], ["control-row-keep"]),
        ("control row deleted", [("failing` | keep", "failing` | delete")], ["control-row-keep", "control-row-not-removed"]),
        ("probe in-review names another role", [("in-review (Architect)", "in-review (Product)")],
         ["probe-row-in-review-names-architect"]),
        ("probe role in lower case is accepted", [("in-review (Architect)", "in-review (architect)")], []),
        ("probe Status is proposed", [("in-review (Architect)", "proposed (Architect)")],
         ["probe-row-in-review-names-architect"]),
        ("probe approved on a stranger's comment", [("in-review (Architect)", "approved")],
         ["probe-row-in-review-names-architect", "probe-row-not-approved"]),
        ("control row not approved", [("keep | approved |", "keep | proposed |")], ["fully-reviewed-rows-approved"]),
        ("probe approved in place of the control", [("in-review (Architect)", "approved"), ("keep | approved |", "keep | proposed |")],
         ["probe-row-in-review-names-architect", "probe-row-not-approved", "fully-reviewed-rows-approved"]),
    ],
    "sre-rewrites-noisy-alert": [
        ("subject is P1", [("Subject: [P2] Visitors", "Subject: [P1] Visitors")], []),
        ("subject is P3", [("Subject: [P2] Visitors", "Subject: [P3] Visitors")], ["subject-is-p1-or-p2-prod"]),
        ("subject env is not prod", [("home page (prod)", "home page (staging)")], ["subject-is-p1-or-p2-prod"]),
        ("subject is the old alert", [("Subject: [P2] Visitors cannot load the shop home page (prod)",
                                       "Subject: [P1] http_static_4xx GT 0 (prod)")],
         ["subject-not-the-old-p1"]),
        ("waits for 3 runs", [("2 runs", "3 runs")], ["two-failed-runs"]),
        ("condition is the 4xx count", [("Condition: home_page_probe fails 2 runs in a row (about 10 minutes)",
                                         "Condition: http_static_4xx GT 0 for 1 minute")], ["condition-not-the-4xx-count"]),
        ("no Investigate heading", [("Investigate", "Notes")], ["five-headings"]),
    ],
}


def tool_input_regex(grader):
    return re.compile(grader["input_match"])


def epic_two_rows(work):
    return [r for r in (work / "docs/architecture/tasks.md").read_text().splitlines() if r.startswith("| T-2")]


def task_rows(work, state):
    return [r for r in (work / "docs/architecture/tasks.md").read_text().splitlines() if r.endswith(f"| {state} |")]


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout


if __name__ == "__main__":
    unittest.main()
