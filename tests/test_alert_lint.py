"""Tests for plugin/scripts/alert-lint (design section 7): fixture runner, CHECKS, config, safety."""

import ast
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "plugin", "scripts", "alert-lint")
FIXTURES = os.path.join(REPO, "tests", "fixtures", "alert-lint")

# Design section 7, "Check ids" table, expanded ("AS-2a to AS-2d" and so on).
DESIGN_IDS = {
    "AS-1a", "AS-1b", "AS-1c",
    "AS-2a", "AS-2b", "AS-2c", "AS-2d",
    "AS-3a", "AS-3b", "AS-3c",
    "AS-4a",
    "AS-5a", "AS-5b", "AS-5c", "AS-5d",
    "AS-6a", "AS-7a", "AS-8a", "AS-11a", "AS-11b",
    "GCP-1", "GCP-2", "GCP-3", "GCP-4", "GCP-5", "GCP-6", "GCP-7",
    "TF-1",
}
# T-006 adds these checks and empties this set.
PENDING_IDS = {"AS-8a", "GCP-5", "GCP-6"}
# Design section 7: "The allowed import set is exactly `argparse, ast, bisect, json, os, re, subprocess, sys` (Q-14)."
# This task needs only a subset; ast, bisect and subprocess arrive with the shrink rule (T-019).
ALLOWED_IMPORTS = {"argparse", "ast", "bisect", "json", "os", "re", "subprocess", "sys"}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
# Design section 7: "Exit codes: 0 ok, 1 failures, ..., 2 usage, parse or config error."
EXIT_OK, EXIT_FAILURES, EXIT_ERROR = 0, 1, 2

ID = r"(?:AS|GCP|TF)-\d+[a-z]?"
CASE = r"(?:--[a-z0-9][a-z0-9-]*)?"
GOOD_NAME = re.compile(r"good--(?P<id>%s)%s$" % (ID, CASE))
BAD_NAME = re.compile(r"bad-(?P<id>%s)%s$" % (ID, CASE))
FAILURE_LINE = re.compile(r"^\S+:\d+ \S+ (?P<id>%s) .+$" % ID)


def run_lint(*args, cwd=None):
    return subprocess.run(
        [sys.executable, SCRIPT, *args], capture_output=True, text=True, cwd=cwd, timeout=60
    )


def load_module():
    loader = importlib.machinery.SourceFileLoader("alert_lint", SCRIPT)
    spec = importlib.util.spec_from_loader("alert_lint", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def classify_fixture(name):
    """Return ("good" | "bad", check id) for a fixture dir name, or raise ValueError."""
    for kind, pattern in (("good", GOOD_NAME), ("bad", BAD_NAME)):
        match = pattern.match(name)
        if match:
            return kind, match.group("id")
    raise ValueError("fixture dir %r must be good--<id>[--<case>] or bad-<id>[--<case>]" % name)


def failing_ids(stdout):
    return {FAILURE_LINE.match(line).group("id") for line in stdout.splitlines()}


class FixtureRunnerTest(unittest.TestCase):
    def test_every_fixture_dir_follows_the_name_rule_and_its_result(self):
        names = sorted(os.listdir(FIXTURES))
        self.assertTrue(names, "no fixtures found")
        for name in names:
            with self.subTest(fixture=name):
                kind, check_id = classify_fixture(name)
                root = os.path.join(FIXTURES, name)
                args = ["--root", root]
                config = os.path.join(root, "config.json")
                if os.path.isfile(config):
                    args += ["--config", config]
                result = run_lint(*args)
                self.assertEqual(result.stderr, "")
                if kind == "good":
                    self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))
                else:
                    self.assertEqual(result.returncode, EXIT_FAILURES, result.stdout)
                    self.assertEqual(failing_ids(result.stdout), {check_id}, result.stdout)

    def test_a_misnamed_fixture_dir_is_rejected(self):
        for name in ("good-AS-1a", "bad--AS-1a", "bad-AS-x", "good--AS-1a--", "ok-AS-1a", "AS-1a"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    classify_fixture(name)

    def test_case_suffix_names_are_accepted(self):
        self.assertEqual(classify_fixture("good--AS-1a--probe"), ("good", "AS-1a"))
        self.assertEqual(classify_fixture("bad-GCP-1--log-match"), ("bad", "GCP-1"))


class ChecksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(SCRIPT, encoding="utf-8") as handle:
            cls.source = handle.read()
        cls.module = load_module()

    def test_checks_is_a_literal_dict_of_every_design_id(self):
        tree = ast.parse(self.source)
        assigned = [
            node for node in tree.body
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "CHECKS" for t in node.targets)
        ]
        self.assertEqual(len(assigned), 1)
        self.assertIsInstance(assigned[0].value, ast.Dict)
        keys = {ast.literal_eval(key) for key in assigned[0].value.keys}
        self.assertEqual(keys, DESIGN_IDS)
        self.assertEqual(set(self.module.CHECKS), DESIGN_IDS)

    def test_pending_ids_are_exactly_the_checks_without_a_function(self):
        self.assertEqual(set(self.module.CHECKS) - set(self.module.CHECK_FUNCS), PENDING_IDS)
        self.assertLessEqual(set(self.module.CHECK_FUNCS), set(self.module.CHECKS))

    def test_id_literals_in_the_source_equal_the_checks_keys(self):
        self.assertEqual(set(re.findall(r"\b%s\b" % ID, self.source)), DESIGN_IDS)

    def test_the_ported_severity_checks_have_a_good_and_a_bad_fixture(self):
        # T-004 and T-005 add the fixtures of the other ids.
        kinds = {classify_fixture(name) for name in os.listdir(FIXTURES)}
        for check_id in ("AS-1a", "AS-1b"):
            self.assertLessEqual({("good", check_id), ("bad", check_id)}, kinds)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(FIXTURES, "good--AS-1a")

    def write_config(self, data):
        path = os.path.join(self.tmp.name, "config.json")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def assert_config_error(self, data):
        result = run_lint("--root", self.root, "--config", self.write_config(data))
        self.assertEqual(result.returncode, EXIT_ERROR, result.stdout)
        self.assertEqual(result.stdout, "")
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_missing_config_uses_defaults(self):
        result = run_lint("--root", self.root, "--config", os.path.join(self.tmp.name, "absent.json"))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_valid_config_overrides_a_default(self):
        config = {"version": 1, "lint": {"env_suffixes": ["staging"]}}
        result = run_lint("--root", self.root, "--config", self.write_config(config))
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertEqual(failing_ids(result.stdout), {"AS-2c"})

    def test_unknown_top_level_key_exits_2_with_one_line(self):
        self.assert_config_error({"version": 1, "lintt": {}})

    def test_unknown_nested_key_exits_2_with_one_line(self):
        self.assert_config_error({"version": 1, "lint": {"pathz": ["."]}})

    def test_wrong_type_exits_2_with_one_line(self):
        self.assert_config_error({"version": 1, "lint": {"paths": "."}})

    def test_bool_is_not_an_int(self):
        self.assert_config_error({"version": 1, "review": {"every_days": True}})

    def test_missing_version_exits_2(self):
        self.assert_config_error({"lint": {}})

    def test_invalid_json_exits_2(self):
        self.assert_config_error("{not json")

    def test_regex_over_200_chars_exits_2(self):
        self.assert_config_error({"version": 1, "lint": {"traffic_metrics": ["a" * 201]}})

    def test_uncompilable_regex_exits_2(self):
        self.assert_config_error({"version": 1, "lint": {"traffic_metrics": ["("]}})

    def test_path_escaping_the_root_exits_2(self):
        self.assert_config_error({"version": 1, "lint": {"paths": ["../elsewhere"]}})


class VersionTest(unittest.TestCase):
    def test_version_prints_unknown_in_the_plugin_copy(self):
        result = run_lint("--version")
        self.assertEqual((result.returncode, result.stdout.strip()), (EXIT_OK, "unknown"))


class SafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(SCRIPT, encoding="utf-8") as handle:
            cls.source = handle.read()
        cls.tree = ast.parse(cls.source, feature_version=(3, 9))

    def test_imports_stay_within_the_design_set(self):
        imported = set()
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add((node.module or "").split(".")[0])
        self.assertTrue(imported)
        self.assertLessEqual(imported, ALLOWED_IMPORTS)

    def test_no_dynamic_code_calls(self):
        called = {
            node.func.id for node in ast.walk(self.tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        self.assertFalse(called & FORBIDDEN_CALLS)

    def test_no_shell_true(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.keyword) and node.arg == "shell":
                self.fail("shell= keyword at line %d" % node.value.lineno)

    def test_long_line_is_truncated_by_the_parser(self):
        module = load_module()
        block = module.parse_hcl('a = "%s"\n' % ("x" * 3000))
        self.assertLessEqual(len(block.attrs["a"][0]), module.MAX_LINE)

    def lint_text(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "main.tf"), "w", encoding="utf-8") as handle:
                handle.write(text)
            return run_lint("--root", tmp)

    def assert_clean_error(self, result):
        self.assertEqual(result.returncode, EXIT_ERROR)
        self.assertNotIn("Traceback", result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)

    def test_a_3000_char_line_finishes_without_a_traceback(self):
        result = self.lint_text('resource "a" "b" {\n  x = "%s"\n}\n' % ("x" * 3000))
        self.assertEqual((result.returncode, result.stderr), (EXIT_OK, ""))

    def test_unterminated_heredoc_exits_2(self):
        self.assert_clean_error(self.lint_text('resource "a" "b" {\n  x = <<-EOT\n  text\n'))

    def test_200_nested_blocks_exit_2(self):
        self.assert_clean_error(self.lint_text("a {\n" * 200 + "}\n" * 200))

    def test_unclosed_block_exits_2(self):
        self.assert_clean_error(self.lint_text('resource "a" "b" {\n'))

    def test_stray_closing_brace_exits_2(self):
        self.assert_clean_error(self.lint_text("}\n"))

    def test_failure_output_has_no_control_characters(self):
        result = self.lint_text(
            'resource "google_monitoring_alert_policy" "p" {\n  display_name = "[P1] \x1b[31mred (prod)"\n}\n'
        )
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertNotIn("\x1b", result.stdout)


if __name__ == "__main__":
    unittest.main()
