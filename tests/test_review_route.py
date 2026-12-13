"""Tests for scripts/review-route (stdin JSON mode and a real git repo)."""

import importlib.machinery
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock


SCRIPT = Path(__file__).resolve().parents[1] / "plugin" / "scripts" / "review-route"


def route_json(changes=None, raw=None, facts=os.devnull, alerts_config="/nonexistent/alerts-config.json"):
    data = raw if raw is not None else json.dumps({"changes": changes})
    result = subprocess.run([sys.executable, str(SCRIPT), "--changes-json", "--facts", facts,
                             "--alerts-config", alerts_config], input=data, capture_output=True, text=True,
                            timeout=30)  # a hang is a failure, not a stuck suite
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def required(out):
    return {name for name, level in out["reviewers"].items() if level == "required"}


class ReviewRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The trigger-rule tests pin every soft role to per-task, so they test the rules and not the default roster.
        cls.tmp = tempfile.TemporaryDirectory()
        cls.per_task = str(Path(cls.tmp.name) / "project-facts.md")
        # dba=off keeps the older rule tests about their own role; DbaRouteTests covers the DBA.
        Path(cls.per_task).write_text("- Team: security=per-epic, ux=per-task, finops=per-task, devops=per-task, dba=off\n")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def assert_routes(self, change, reviewers, depth="standard"):
        out = route_json([change], facts=self.per_task)
        self.assertEqual(required(out), {"architect", "test"} | set(reviewers), change)
        self.assertEqual(out["depth"], depth, change)
        self.assertEqual(out["action"], "route-only")
        return out

    def test_plain_change_needs_only_the_fixed_reviewers(self):
        out = self.assert_routes({"path": "src/util.py", "added": ["def add(a, b):", "    return a + b"]}, [])
        self.assertEqual(out["reviewers"]["security"], "optional")
        self.assertEqual(out["reasons"], [])

    def test_security_rules(self):
        cases = [
            {"path": "src/api.py", "removed": ["    require_auth(request)"], "added": []},  # deleted guard
            {"path": "src/api.py", "added": ["if (!user.isAdmin) throw new Forbidden()"]},
            {"path": "src/userAcl.ts", "added": ["x"]},
            {"path": "app/hooks.py", "added": ["requests.post(WEBHOOK_URL)"]},
            {"path": "firestore.rules", "added": ["allow read: if true;"]},
            {"path": "functions/src/payments/refund.ts", "added": ["x"]},
            {"path": "web/src/render.ts", "added": ["el.innerHTML = name"]},
            {"path": "package-lock.json", "added": ["x"]},
            {"path": "requirements-dev.txt", "added": ["x"]},
            {"path": "db/migrations/001_init.sql", "added": ["create table t ();"]},
            {"path": "prisma/schema.prisma", "added": ["model User {}"]},
            {"path": "src/new_name.py", "old_path": "src/session_store.py", "added": [], "removed": []},
        ]
        for change in cases:
            out = self.assert_routes(change, ["security"])
            self.assertTrue(any(r.startswith("security: ") for r in out["reasons"]), change)

    def test_agent_instruction_files_need_security_and_deep_review(self):
        for path in ("CLAUDE.md", "node_modules/pkg/AGENTS.md", "vendor/x/GEMINI.md", ".cursorrules",
                     ".cursor/rules/a.mdc", ".github/copilot-instructions.md", "tools/skills/x/SKILL.md",
                     ".mcp.json", ".codex/config.toml"):
            out = self.assert_routes({"path": path, "added": ["x"]}, ["security"], "deep")
            self.assertIn(f"security: {path}", out["reasons"])
        self.assert_routes({"path": "docs/claude-notes.md", "added": ["x"]}, [])

    def test_security_words_need_a_boundary_for_short_terms(self):
        self.assert_routes({"path": "src/processor.py", "added": ["miracle = oracle_like"]}, [])

    def test_ux_rules(self):
        for change in ({"path": "web/src/components/Button.tsx", "added": ["<button/>"]},
                       {"path": "styles/site.scss", "added": ["a {}"]},
                       {"path": "android/app/src/main/res/values/strings.xml", "added": ["<string/>"]},
                       {"path": "ios/App/Home.swift", "added": ["struct Home: View {"]}):
            self.assert_routes(change, ["ux"])
        self.assert_routes({"path": "ios/App/Math.swift", "added": ["func add() {}"]}, [])

    def test_finops_and_devops_rules(self):
        self.assert_routes({"path": "infra/main.tf", "added": ["x = 1"]}, ["finops", "devops"])
        self.assert_routes({"path": "Dockerfile", "added": ["FROM python"]}, ["finops", "devops"])
        self.assert_routes({"path": "wrangler.toml", "added": ["name = 'x'"]}, ["finops"])
        self.assert_routes({"path": "config/app.yaml", "added": ["log_retention_days: 30"]}, ["finops"])
        self.assert_routes({"path": "manifests/api.yaml", "added": ["apiVersion: apps/v1", "kind: Deployment"]},
                           ["finops"])
        self.assert_routes({"path": ".github/workflows/ci.yml", "added": ["on: push"]},
                           ["finops", "devops", "security"], "deep")  # deep always runs Security

    def test_deep_rules(self):
        for path in ("agents/team-lead.md", "reference/handoff-contract.md", "hooks/gate.py",
                     "skills/build/SKILL.md", "CLAUDE.md", "pkg/AGENTS.md", ".claude/settings.json",
                     "tests/fixtures/expected.json", "src/__snapshots__/a.snap", ".husky/pre-commit"):
            out = route_json([{"path": path, "added": ["x"]}])
            self.assertEqual(out["depth"], "deep", path)
            self.assertIn(f"deep: {path}", out["reasons"])

    def test_policy_paths_under_the_plugin_folder_are_deep(self):
        for path in ("plugin/hooks/gate.py", "plugin/agents/team-lead.md", "plugin/reference/x.md"):
            out = route_json([{"path": path, "added": ["x"]}])
            self.assertEqual(out["depth"], "deep", path)
            self.assertIn(f"deep: {path}", out["reasons"])

    def test_incomplete_evidence_is_deep_and_unresolved(self):
        out = route_json([{"path": "assets/logo.png", "binary": True}])
        self.assertEqual(out["depth"], "deep")
        self.assertIn("unresolved: assets/logo.png", out["reasons"])
        out = route_json([{"path": "src/a.py"}])
        self.assertIn("unresolved: src/a.py", out["reasons"])
        out = route_json([])
        self.assertEqual(out["depth"], "deep")
        self.assertIn("unresolved: (empty diff)", out["reasons"])

    def test_soft_security_waits_for_the_epic_by_default(self):
        for change in ({"path": "src/client.ts", "added": ["const r = await fetch(url)"]},
                       {"path": "src/coupon.ts", "added": ["const uid = auth.currentUser.uid"]},
                       {"path": "src/api.ts", "added": ["headers: { token }"]},
                       {"path": "src/models/coupon.ts", "added": ["export type Coupon = {}"]}):
            out = route_json([change])
            self.assertEqual(out["reviewers"]["security"], "epic-end", change)
            self.assertTrue(any(r.startswith("security-soft: ") for r in out["reasons"]), change)

    def test_tests_and_docs_do_not_trigger_security_or_ux(self):
        for change in ({"path": "src/auth.test.ts", "added": ["const password = 'x'"]},
                       {"path": "tests/test_login.py", "removed": ["check_token(r)"]},
                       {"path": "docs/security.md", "added": ["secret rotation"]},
                       {"path": "web/src/__tests__/Button.tsx", "added": ["<button/>"]}):
            out = route_json([change])
            self.assertEqual(out["reviewers"]["security"], "optional", change)
            self.assertEqual(out["reviewers"]["ux"], "optional", change)

    def test_generated_code_graph_is_ignored(self):
        out = route_json([{"path": "graphify-out/graph.json", "removed": ['"label": "requireAuth"'],
                           "added": ['"label": "checkToken"']},
                          {"path": "src/util.py", "added": ["x = 1"]}])
        self.assertEqual(required(out), {"architect", "test"})
        self.assertEqual(out["reasons"], [])

    def test_roster_moves_soft_triggers_but_never_hard_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            facts = Path(tmp) / "project-facts.md"
            facts.write_text("## Preferences\n- Team: security=off, ux=per-epic, finops=off, devops=bogus\n")
            soft = route_json([{"path": "src/client.ts", "added": ["fetch(url)"]},
                               {"path": "web/src/components/Card.tsx", "added": ["<div/>"]},
                               {"path": "infra/main.tf", "added": ["x = 1"]}], facts=str(facts))
            self.assertEqual(soft["reviewers"]["security"], "off")
            self.assertEqual(soft["reviewers"]["ux"], "epic-end")
            self.assertEqual(soft["reviewers"]["finops"], "off")
            self.assertEqual(soft["reviewers"]["devops"], "epic-end")  # unknown level keeps the default
            self.assertEqual(soft["roster"]["devops"], "per-epic")
            hard = route_json([{"path": "src/api.py", "removed": ["require_auth(request)"]}], facts=str(facts))
            self.assertEqual(hard["reviewers"]["security"], "required")
            facts.write_text("- Team: security=per-task\n")
            out = route_json([{"path": "src/client.ts", "added": ["fetch(url)"]}], facts=str(facts))
            self.assertEqual(out["reviewers"]["security"], "required")

    def test_default_roster_is_lean(self):
        out = route_json([{"path": "web/src/components/Card.tsx", "added": ["<div/>"]},
                          {"path": "infra/main.tf", "added": ["x = 1"]}])
        self.assertEqual(out["roster"], {"security": "per-epic", "ux": "per-epic", "finops": "off", "devops": "per-epic",
                                         "sre": "per-task", "dba": "per-epic"})
        self.assertEqual(required(out), {"architect", "test"})
        self.assertEqual(out["reviewers"]["ux"], "epic-end")
        self.assertEqual(out["reviewers"]["devops"], "epic-end")
        self.assertEqual(out["reviewers"]["finops"], "off")
        hard = route_json([{"path": "src/api.py", "removed": ["require_auth(request)"]}])
        self.assertEqual(hard["reviewers"]["security"], "required")  # hard triggers ignore the default

    def test_unreadable_input_requires_every_reviewer(self):
        for raw in ("not json", "{}", json.dumps({"changes": [{"added": ["x"]}]}),
                    json.dumps({"changes": [{"path": "a", "added": 3}]})):
            out = route_json(raw=raw)
            self.assertEqual(set(out["reviewers"].values()), {"required"}, raw)
            self.assertEqual(out["depth"], "deep")
            self.assertTrue(out["reasons"][0].startswith("unresolved: "))


class ReviewRouteSreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)

    def config(self, content):
        path = self.dir / "config.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return str(path)

    def facts(self, line):
        path = self.dir / "project-facts.md"
        path.write_text(line + "\n")
        return str(path)

    def sre(self, change, **kwargs):
        return route_json([change], **kwargs)["reviewers"]["sre"]

    def test_alert_resource_lines_make_sre_required(self):
        lines = ['resource "google_monitoring_alert_policy" "cpu" {', 'resource "google_billing_budget" "b" {',
                 'resource "google_logging_metric" "m" {', "  - alert: HighErrorRate",
                 'resource "aws_cloudwatch_metric_alarm" "a" {']
        for line in lines:
            for side in ("added", "removed"):
                self.assertEqual(self.sre({"path": "infra/alerts.tf", side: [line]}), "required", (side, line))

    def test_in_place_edit_fields_make_sre_required(self):
        lines = ["threshold_value = 5", "condition_threshold {", "notification_channels = [local.p2]",
                 "alert_strategy {", "notification_rate_limit {", 'display_name = "[P2] Checkout errors"']
        for line in lines:
            self.assertEqual(self.sre({"path": "src/x.txt", "removed": [line], "added": [line + " "]}), "required", line)

    def test_alert_paths_make_sre_required(self):
        out = route_json([{"path": "docs/operations/alerts/alerts.md", "added": ["x"]}])
        self.assertEqual(out["reviewers"]["sre"], "required")
        self.assertIn("sre: docs/operations/alerts/alerts.md", out["reasons"])

    def test_config_route_patterns_make_sre_required(self):
        config = self.config({"version": 1, "route": {"paths": [r"^ops/pager/"], "lines": [r"LOG_MARKER_\d+"]}})
        self.assertEqual(self.sre({"path": "ops/pager/a.yaml", "added": ["x"]}, alerts_config=config), "required")
        self.assertEqual(self.sre({"path": "src/a.py", "added": ["LOG_MARKER_7"]}, alerts_config=config), "required")
        self.assertEqual(self.sre({"path": "src/a.py", "added": ["other"]}, alerts_config=config), "optional")

    def test_no_alert_content_leaves_sre_optional_and_roster_moves_it(self):
        change = {"path": "src/util.py", "added": ["x = 1"]}
        self.assertEqual(self.sre(change), "optional")
        self.assertEqual(self.sre(change, facts=self.facts("- Team: sre=off")), "off")
        alert = {"path": "docs/operations/alerts/a.md", "added": ["x"]}
        self.assertEqual(self.sre(alert, facts=self.facts("- Team: sre=off")), "off")
        self.assertEqual(self.sre(alert, facts=self.facts("- Team: sre=per-epic")), "epic-end")
        self.assertEqual(self.sre(alert, facts=self.facts("- Team: sre=per-task")), "required")

    def test_invalid_config_never_crashes_and_fails_toward_review(self):
        alert = {"path": "infra/a.tf", "added": ['resource "google_billing_budget" "b" {']}
        plain = {"path": "src/a.py", "added": ["aaa"]}
        configs = {
            "bad regex": {"route": {"lines": ["(unclosed"]}},
            "over 200 chars": {"route": {"lines": ["a" * 201]}},
            "non-list paths": {"route": {"paths": "docs/"}},
            "non-list lines": {"route": {"lines": {"a": 1}}},
            "non-string pattern": {"route": {"lines": [5]}},
            "route not an object": {"route": []},
            "invalid json": "{not json",
            "json not an object": "[]",
            "repeat count over the engine limit": {"route": {"lines": ["a{99999999999}"]}},
        }
        for name, content in configs.items():
            with self.subTest(name):
                path = self.config(content)
                for change in (alert, plain):
                    out = route_json([change], alerts_config=path)
                    self.assertEqual(out["reviewers"]["sre"], "required")
                    self.assertTrue(any(r.startswith("sre: alerts config invalid: ") for r in out["reasons"]))
                off = route_json([plain], facts=self.facts("- Team: sre=off"), alerts_config=path)
                self.assertEqual(off["reviewers"]["sre"], "off")
                epic = route_json([plain], facts=self.facts("- Team: sre=per-epic"), alerts_config=path)
                self.assertEqual(epic["reviewers"]["sre"], "epic-end")

    def test_config_that_is_a_symlink_or_over_64_kb_is_invalid_and_never_opened(self):
        plain = {"path": "src/a.py", "added": ["aaa"]}
        target = self.dir / "target.json"
        target.write_text("{}")
        link = self.dir / "link.json"
        link.symlink_to(target)
        big = self.config('{"route": {"lines": []}, "pad": "' + "x" * 70000 + '"}')
        for name, path in (("symlink", str(link)), ("over 64 KB", big)):
            with self.subTest(name):
                out = route_json([plain], alerts_config=path)
                self.assertEqual(out["reviewers"]["sre"], "required")
                self.assertTrue(any(r.startswith("sre: alerts config invalid: ") for r in out["reasons"]))

    def test_catastrophic_config_regex_returns_within_the_budget_and_requires_sre(self):
        config = self.config({"route": {"lines": ["(a+)+$"], "paths": ["^(a+)+$"]}})
        hostile = [{"path": "a" * 40 + "!", "added": ["a" * 40 + "!"]}]
        started = time.monotonic()
        out = route_json(hostile, alerts_config=config)
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(out["reviewers"]["sre"], "required")
        self.assertIn("sre: alerts config regex timed out", out["reasons"])
        off = route_json(hostile, facts=self.facts("- Team: sre=off"), alerts_config=config)
        self.assertEqual(off["reviewers"]["sre"], "off")

    def test_built_in_prometheus_rule_is_linear_on_blank_lines(self):
        started = time.monotonic()
        out = route_json([{"path": "notes.txt", "added": [""] * 200000}])
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(out["reviewers"]["sre"], "optional")

    def test_empty_alerts_config_value_is_a_usage_error(self):
        for args in (["--alerts-config"], ["--alerts-config", ""]):
            with self.subTest(args):
                result = subprocess.run([sys.executable, str(SCRIPT), "--changes-json", *args], input="{}",
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr.count("\n"), 1)

    def test_alert_lint_directory_and_underscore_forms_are_hard_security_triggers(self):
        facts = self.facts("- Team: security=per-epic")
        for path in ("plugin/scripts/alert-lint/check.py", "tools/alert_lint.py", "alert_lint/rules.py"):
            with self.subTest(path):
                out = route_json([{"path": path, "added": ["x"]}], facts=facts)
                self.assertEqual(out["reviewers"]["security"], "required")

    def test_renaming_or_deleting_the_lint_config_is_a_hard_security_trigger(self):
        facts = self.facts("- Team: security=per-epic")
        config = "docs/operations/alerts/config.json"
        cases = {"rename": {"path": "docs/operations/alerts/other.json", "old_path": config, "added": [], "removed": []},
                 "delete": {"path": config, "removed": ["{}"]}}
        for name, change in cases.items():
            with self.subTest(name):
                out = route_json([change], facts=facts)
                self.assertEqual(out["reviewers"]["security"], "required")
                self.assertIn(f"security: {config}", out["reasons"])

    def test_missing_config_keeps_built_in_triggers_and_adds_no_review(self):
        absent = str(self.dir / "absent.json")
        alert = {"path": "infra/a.tf", "added": ['resource "google_billing_budget" "b" {']}
        self.assertEqual(self.sre(alert, alerts_config=absent), "required")
        out = route_json([{"path": "src/a.py", "added": ["aaa"]}], alerts_config=absent)
        self.assertEqual(out["reviewers"]["sre"], "optional")
        self.assertEqual(out["reasons"], [])

    def test_config_without_route_block_is_valid(self):
        out = route_json([{"path": "src/a.py", "added": ["aaa"]}], alerts_config=self.config({"version": 1}))
        self.assertEqual(out["reviewers"]["sre"], "optional")

    def test_config_regex_sees_only_the_first_2000_characters_of_a_line(self):
        config = self.config({"route": {"lines": ["MARK"]}})
        self.assertEqual(self.sre({"path": "a.py", "added": ["x" * 2000 + "MARK"]}, alerts_config=config), "optional")

    def test_config_regex_sees_only_the_first_2000_characters_of_a_path(self):
        config = self.config({"route": {"paths": ["MARK$"]}})
        self.assertEqual(self.sre({"path": "x" * 2000 + "MARK", "added": ["x"]}, alerts_config=config), "optional")
        self.assertEqual(self.sre({"path": "MARK", "added": ["x"]}, alerts_config=config), "required")

    def test_config_in_the_diff_in_json_mode_runs_built_in_triggers_only(self):
        config = self.dir / "docs" / "operations" / "alerts" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"route": {"lines": ["WORKTREE_MARK"]}}))
        changes = [{"path": "docs/operations/alerts/config.json", "added": ["{}"]},
                   {"path": "src/a.py", "added": ["WORKTREE_MARK = 1"]}]
        result = subprocess.run([sys.executable, str(SCRIPT), "--changes-json", "--facts", os.devnull],
                                input=json.dumps({"changes": changes}), cwd=self.dir, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("sre: src/a.py", json.loads(result.stdout)["reasons"])

    def test_deep_json_under_the_size_cap_fails_toward_review_without_a_crash(self):
        text = "[" * 32000 + "]" * 32000  # 64000 bytes: passes the size guard and reaches json.loads
        self.assertLess(len(text), 64 * 1024)
        out = route_json([{"path": "src/a.py", "added": ["x"]}], alerts_config=self.config(text))
        self.assertEqual(out["reviewers"]["sre"], "required")
        self.assertTrue(any(r.startswith("sre: alerts config invalid: ") for r in out["reasons"]))

    def test_recursion_error_while_parsing_the_config_fails_toward_review(self):
        # Newer Pythons parse 64 KB of nesting without RecursionError, so raise it where older ones do.
        module = types.ModuleType("review_route")
        loader = importlib.machinery.SourceFileLoader("review_route", str(SCRIPT))
        loader.exec_module(module)
        with mock.patch.object(module.json, "loads", side_effect=RecursionError):
            self.assertEqual(module.parse_alert_routes("[[[["),
                             ([], [], ["unreadable (RecursionError)"]))

    def test_lint_config_allowlist_and_script_are_hard_security_triggers(self):
        facts = self.facts("- Team: security=per-epic")
        paths = ("docs/operations/alerts/config.json", "docs/operations/alerts/lint-allowlist.txt",
                 "plugin/scripts/alert-lint", "scripts/alert-lint.py", "alert-lint")
        for path in paths:
            out = route_json([{"path": path, "added": ["x"]}], facts=facts)
            self.assertEqual(out["reviewers"]["security"], "required", path)
            self.assertIn(f"security: {path}", out["reasons"])
        out = route_json([{"path": "tests/test_alert_lint.py", "added": ["x"]}], facts=facts)
        self.assertEqual(out["reviewers"]["security"], "optional")


class DbaRouteTests(unittest.TestCase):
    def dba(self, change, facts=os.devnull):
        return route_json([change], facts=facts)["reviewers"]["dba"]

    def test_default_runs_the_dba_at_epic_end_and_per_task_opts_in(self):
        migration = {"path": "db/migrations/001_init.sql", "added": ["create index i on t (a);"]}
        self.assertEqual(self.dba(migration), "epic-end")  # no Team line
        with tempfile.TemporaryDirectory() as tmp:
            facts = Path(tmp) / "facts.md"
            facts.write_text("- Team: dba=per-task\n")
            self.assertEqual(self.dba(migration, str(facts)), "required")
            facts.write_text("- Team: dba=off\n")
            drop = {"path": "db/migrations/002.sql", "added": ["ALTER TABLE t DROP COLUMN note;"]}
            self.assertEqual(self.dba(drop, str(facts)), "required")  # a destructive DROP beats dba=off
        self.assertEqual(self.dba({"path": "db/migrations/003.sql", "added": ["DROP TABLE t;"]}), "required")

    def test_schema_paths_and_sql_lines_need_the_dba(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        per_task = Path(tmp.name) / "facts.md"
        per_task.write_text("- Team: dba=per-task\n")
        for change in (
            {"path": "db/migrations/001_init.sql", "added": ["create table t ();"]},
            {"path": "prisma/schema.prisma", "added": ["model User {}"]},
            {"path": "app/models/order.py", "added": ["x = 1"]},
            {"path": "src/repo.ts", "added": ["await db.query('ALTER TABLE orders ADD COLUMN note TEXT')"]},
            {"path": "wp-content/plugins/x/install.php", "added": ["dbDelta( $sql );"]},
            {"path": "inc/report.php", "added": ["$wpdb->query( $sql );"]},
            {"path": "jobs/cleanup.py", "added": ["cur.execute('DELETE FROM sessions WHERE expired')"]},
        ):
            self.assertEqual(self.dba(change, str(per_task)), "required", change)

    def test_plain_code_tests_and_docs_do_not_need_the_dba(self):
        for change in (
            {"path": "src/util.py", "added": ["def add(a, b):", "    return a + b"]},
            {"path": "tests/test_db.py", "added": ["cur.execute('DROP TABLE t')"]},
            {"path": "docs/schema.md", "added": ["create table t"]},
            {"path": "src/ui.ts", "added": ["dropTableRow(row)"]},
        ):
            self.assertEqual(self.dba(change), "optional", change)

    def test_roster_defers_soft_triggers_but_not_destructive_sql(self):
        with tempfile.TemporaryDirectory() as tmp:
            off = Path(tmp) / "off.md"
            off.write_text("- Team: dba=off\n")
            epic = Path(tmp) / "epic.md"
            epic.write_text("- Team: dba=per-epic\n")
            soft = {"path": "db/migrations/002.sql", "added": ["create index i on t (a);"]}
            self.assertEqual(self.dba(soft, str(off)), "off")
            self.assertEqual(self.dba(soft, str(epic)), "epic-end")
            for line in ("DROP TABLE orders;", "alter table t drop column note;", "TRUNCATE sessions;"):
                hard = {"path": "db/migrations/003.sql", "added": [line]}
                self.assertEqual(self.dba(hard, str(off)), "required", line)
            restored = {"path": "db/migrations/004.sql", "removed": ["DROP TABLE orders;"], "added": []}
            self.assertEqual(self.dba(restored, str(off)), "off")  # deleting a DROP is not destructive


class ReviewRouteGitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name)
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "api.py").write_text("def handler(request):\n    check_token(request)\n    return 1\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "init")
        self.git("checkout", "-q", "-b", "feature")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                        *args], cwd=self.repo, check=True, capture_output=True)

    def route(self, *args):
        result = subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_removed_guard_and_untracked_ui_file(self):
        (self.repo / "src" / "api.py").write_text("def handler(request):\n    return 1\n")
        (self.repo / "src" / "components").mkdir()
        (self.repo / "src" / "components" / "Card.tsx").write_text("export const Card = () => null\n")
        out = self.route()
        self.assertEqual(required(out), {"architect", "test", "security"})
        self.assertEqual(out["reviewers"]["ux"], "epic-end")  # default roster runs UX at epic end
        self.assertIn("security: src/api.py", out["reasons"])
        self.assertIn("ux: src/components/Card.tsx", out["reasons"])
        self.assertEqual(out["depth"], "standard")

    def test_committed_change_on_branch(self):
        (self.repo / "Dockerfile").write_text("FROM python:3.12\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "docker")
        out = self.route("main")
        self.assertIn("devops: Dockerfile", out["reasons"])

    def test_empty_diff_and_bad_base(self):
        out = self.route()
        self.assertIn("unresolved: (empty diff)", out["reasons"])
        out = self.route("no-such-branch")
        self.assertEqual(set(out["reviewers"].values()), {"required"})
        self.assertEqual(out["depth"], "deep")

    def commit_config_on_main(self, config, relpath="docs/operations/alerts/config.json"):
        self.git("checkout", "-q", "main")
        target = self.repo / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(config))
        self.git("add", ".")
        self.git("commit", "-q", "-m", "alerts config")
        self.git("checkout", "-q", "feature")
        self.git("merge", "-q", "main")

    def test_default_config_path_supplies_the_route_patterns(self):
        self.commit_config_on_main({"version": 1, "route": {"paths": ["^ops/pager/"], "lines": ["PAGE_MARK"]}})
        (self.repo / "ops" / "pager").mkdir(parents=True)
        (self.repo / "ops" / "pager" / "a.yaml").write_text("x: 1\n")
        (self.repo / "src" / "m.py").write_text("PAGE_MARK = 1\n")
        out = self.route()
        self.assertIn("sre: ops/pager/a.yaml", out["reasons"])
        self.assertIn("sre: src/m.py", out["reasons"])

    def test_config_edited_in_the_diff_is_read_from_the_merge_base(self):
        self.commit_config_on_main({"route": {"lines": ["BASE_MARK"]}})
        config = self.repo / "docs" / "operations" / "alerts" / "config.json"
        config.write_text(json.dumps({"route": {"lines": ["(a+)+$"]}}))
        (self.repo / "src" / "m.py").write_text("BASE_MARK = 1\n")
        (self.repo / "src" / "hostile.py").write_text("a" * 40 + "!\n")
        started = time.monotonic()
        out = self.route()
        self.assertLess(time.monotonic() - started, 10)
        self.assertIn("sre: src/m.py", out["reasons"])  # the base pattern ran
        self.assertNotIn("sre: src/hostile.py", out["reasons"])  # the PR's own pattern did not
        self.assertNotIn("sre: alerts config regex timed out", out["reasons"])
        self.assertEqual(out["reviewers"]["security"], "required")

    def test_committed_config_edit_is_read_from_the_merge_base_not_head(self):
        self.commit_config_on_main({"route": {"lines": ["BASE_MARK"]}})
        config = self.repo / "docs" / "operations" / "alerts" / "config.json"
        config.write_text(json.dumps({"route": {"lines": ["HEAD_MARK"]}}))
        (self.repo / "src" / "head.py").write_text("HEAD_MARK = 1\n")
        self.git("add", ".")
        self.git("commit", "-q", "-m", "pr edits the alerts config")
        (self.repo / "src" / "m.py").write_text("BASE_MARK = 1\n")
        config.write_text(json.dumps({"route": {"lines": ["WORKTREE_MARK"]}}))
        (self.repo / "src" / "worktree.py").write_text("WORKTREE_MARK = 1\n")
        out = self.route("main")
        self.assertIn("sre: src/m.py", out["reasons"])
        self.assertNotIn("sre: src/head.py", out["reasons"])
        self.assertNotIn("sre: src/worktree.py", out["reasons"])

    def test_oversize_base_config_edited_in_the_diff_is_invalid(self):
        self.commit_config_on_main({"route": {"lines": []}, "pad": "x" * 70000})
        config = self.repo / "docs" / "operations" / "alerts" / "config.json"
        config.write_text("{}")
        out = self.route()
        self.assertTrue(any(r.startswith("sre: alerts config invalid: larger than") for r in out["reasons"]))
        self.assertEqual(out["reviewers"]["sre"], "required")

    def test_config_new_in_the_diff_has_no_base_and_adds_only_built_ins(self):
        config = self.repo / "docs" / "operations" / "alerts" / "config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"route": {"lines": ["(a+)+$"]}}))
        (self.repo / "src" / "hostile.py").write_text("a" * 40 + "!\n")
        out = self.route()
        self.assertNotIn("sre: src/hostile.py", out["reasons"])
        self.assertEqual(out["reviewers"]["security"], "required")

    def test_configured_alerts_config_path_is_a_hard_security_trigger(self):
        (self.repo / "ops").mkdir()
        (self.repo / "ops" / "custom.json").write_text("{}")
        out = self.route("--alerts-config", "ops/custom.json")
        self.assertIn("security: ops/custom.json", out["reasons"])
        self.assertEqual(out["reviewers"]["security"], "required")

    def test_is_executable(self):
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == "__main__":
    unittest.main()
