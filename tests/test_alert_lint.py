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
import time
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
    ids = set()
    for line in stdout.splitlines():
        match = FAILURE_LINE.match(line)
        if not match:
            raise AssertionError("output line does not match <file>:<line> <resource> <id> <message>: %r" % line)
        ids.add(match.group("id"))
    return ids


def good_text():
    with open(os.path.join(FIXTURES, "good--AS-1a", "main.tf"), encoding="utf-8") as handle:
        return handle.read()


def write_tree(base, files):
    """Create {relative path: text} under base and return base."""
    for relative, text in files.items():
        path = os.path.join(base, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
    return base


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

    def test_missing_default_config_uses_defaults(self):
        result = run_lint("--root", self.root)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_a_named_config_that_does_not_exist_exits_2(self):
        result = run_lint("--root", self.root, "--config", os.path.join(self.tmp.name, "absent.json"))
        self.assertEqual(result.returncode, EXIT_ERROR)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)

    def test_a_root_that_is_not_a_directory_exits_2_with_its_own_message(self):
        result = run_lint("--root", os.path.join(self.tmp.name, "absent"))
        self.assertEqual(result.returncode, EXIT_ERROR)
        self.assertIn("--root", result.stderr)

    def test_config_over_the_size_cap_exits_2(self):
        self.assert_config_error({"version": 1, "lint": {"dev_paths": ["x" * 1_100_000]}})

    def test_deeply_nested_config_exits_2_not_1(self):
        self.assert_config_error("[" * 100_000)

    def test_history_script_must_be_a_repo_relative_path(self):
        self.assert_config_error({"version": 1, "review": {"history_script": "/bin/sh"}})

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

    def test_path_escaping_the_root_with_dotdot_exits_2_even_when_the_target_exists(self):
        outer = write_tree(self.tmp.name, {"root/main.tf": "", "outside/other.tf": good_text()})
        result = run_lint("--root", os.path.join(outer, "root"),
                          "--config", self.write_config({"version": 1, "lint": {"paths": ["../outside"]}}))
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)

    def test_a_symlinked_lint_path_that_leaves_the_root_exits_2(self):
        outer = write_tree(self.tmp.name, {"root/main.tf": "", "outside/other.tf": good_text()})
        os.symlink(os.path.join(outer, "outside"), os.path.join(outer, "root", "link"))
        result = run_lint("--root", os.path.join(outer, "root"),
                          "--config", self.write_config({"version": 1, "lint": {"paths": ["link"]}}))
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("outside the root", result.stderr)


class CheckSemanticsTest(unittest.TestCase):
    def lint_tree(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            return run_lint("--root", write_tree(tmp, files))

    def test_tier_values_are_early_and_act_now(self):
        result = self.lint_tree({"main.tf": good_text().replace('"act-now"', '"build-up"')})
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("user_labels.tier must be early or act-now", result.stdout)
        self.assertIn("AS-5a", failing_ids(result.stdout))

    def test_an_early_alert_is_accepted_beside_an_act_now_sibling(self):
        early = (
            good_text().replace("shop_pages_down", "shop_pages_slow").replace('"act-now"', '"early"')
            .replace('priority = "p2"', 'priority = "p3"').replace('"ERROR"', '"WARNING"')
            .replace("[P2]", "[P3]").replace("p2_channels", "p3_channels")
        )
        result = self.lint_tree({"a.tf": good_text(), "b.tf": early})
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_a_dev_and_a_prod_copy_of_one_family_do_not_collide(self):
        dev = good_text().replace("(prod)", "(dev)")
        result = self.lint_tree({"prod/main.tf": good_text(), "dev/main.tf": dev})
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_interpolated_environment_suffixes_fall_back_to_the_directory(self):
        interpolated = good_text().replace("(prod)", "(${var.env})")
        result = self.lint_tree({"prod/main.tf": interpolated, "dev/main.tf": interpolated})
        self.assertNotIn("AS-5d", failing_ids(result.stdout))

    def test_the_family_checks_are_linear_in_the_number_of_records(self):
        module = load_module()
        text = "".join(
            'resource "google_monitoring_alert_policy" "p%d" {\n  user_labels = {\n    family = "f"\n'
            '    tier = "act-now"\n  }\n}\n' % number
            for number in range(8000)
        )
        records = [module.gcp_alert("a.tf", block) for block in module.parse_hcl(text).kids("resource")]
        context = module.Context(module.load_config(os.path.join(os.devnull, "absent")), records)
        started = time.monotonic()
        for record in records:
            module._family_has_act_now(record, context)
            module._single_act_now_signal(record, context)
        self.assertLess(time.monotonic() - started, 2.0)

    def test_two_alerts_of_one_family_and_environment_with_the_same_priority_still_fail(self):
        twin = good_text().replace("shop_pages_down", "shop_pages_twin")
        result = self.lint_tree({"a.tf": good_text(), "b.tf": twin})
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("AS-5d", failing_ids(result.stdout))

    def test_a_dev_act_now_does_not_satisfy_a_prod_family(self):
        prod_early = good_text().replace('"act-now"', '"early"')
        result = self.lint_tree({"prod/main.tf": prod_early, "dev/main.tf": good_text().replace("(prod)", "(dev)")})
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("AS-5b", failing_ids(result.stdout))

    def test_gcp_and_tf_checks_are_registered_on_the_raw_resource_type(self):
        module = load_module()
        raw = {i: f[1] for i, f in module.CHECK_FUNCS.items() if i.startswith(("GCP-", "TF-"))}
        self.assertTrue(raw)
        self.assertEqual(set(raw.values()), {"google_monitoring_alert_policy"})

    def test_a_second_platform_mapping_does_not_run_the_gcp_checks(self):
        module = load_module()
        module.MAPPERS["other_alert_policy"] = module.gcp_alert
        for_each = good_text().replace('combiner     = "OR"', 'combiner     = "OR"\n  for_each = {}')
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {
                "gcp/main.tf": for_each,
                "other/main.tf": for_each.replace("google_monitoring_alert_policy", "other_alert_policy"),
            })
            lines = module.lint(tmp, module.load_config(os.path.join(tmp, "absent.json")))
        self.assertEqual([line for line in lines if " TF-1 " in line and line.startswith("other/")], [])
        self.assertEqual(len([line for line in lines if " TF-1 " in line and line.startswith("gcp/")]), 1)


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

    def test_no_process_spawning_or_getattr_reach(self):
        spawners = re.compile(r"^(system|popen|exec\w*|spawn\w*|posix_spawn\w*)$")
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
                if func.value.id in ("os", "subprocess") and spawners.match(func.attr):
                    self.fail("%s.%s call at line %d" % (func.value.id, func.attr, node.lineno))
            if isinstance(func, ast.Name) and func.id == "getattr":
                self.fail("getattr call at line %d" % node.lineno)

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
        # AS-1b echoes the severity, so the escape byte reaches the output unless _safe replaces it.
        text = good_text().replace('severity     = "ERROR"', 'severity     = "\x1b[31mERROR"')
        result = self.lint_text(text)
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertNotIn("\x1b", result.stdout)
        self.assertIn("?[31mERROR", result.stdout)

    def assert_fast_and_reports(self, text, check_id):
        started = time.monotonic()
        result = self.lint_text(text)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 2.0)
        self.assertEqual(result.returncode, EXIT_FAILURES, result.stderr)
        self.assertIn(check_id, failing_ids(result.stdout))

    def test_as_3b_with_200_blank_lines_and_no_step_is_fast_and_still_reported(self):
        steps = re.search(r"      1\. .*\n      3\. [^\n]*\n", good_text(), re.S).group(0)
        text = good_text().replace(steps, "\n" * 200 + "      read the runbook\n")
        self.assert_fast_and_reports(text, "AS-3b")

    def test_as_3b_with_blank_lines_only_under_do_now_is_fast_and_still_reported(self):
        steps = re.search(r"      1\. .*\n      3\. [^\n]*\n", good_text(), re.S).group(0)
        self.assert_fast_and_reports(good_text().replace(steps, "      \n" * 2000), "AS-3b")

    def test_the_label_regex_is_not_quadratic_on_a_long_word_run(self):
        module = load_module()
        started = time.monotonic()
        for _ in range(200):
            module.LABEL_PAIR.findall("w" * module.MAX_LINE)
        self.assertLess(time.monotonic() - started, 1.0)

    def test_joined_multi_line_values_are_capped_before_any_regex(self):
        module = load_module()
        block = module.parse_hcl("a = [\n" + '  "%s",\n' % ("x" * 1500) * 20 + "]\n")
        self.assertLessEqual(len(block.attrs["a"][0]), module.MAX_LINE)

    def test_heredoc_bodies_are_capped(self):
        module = load_module()
        block = module.parse_hcl("a = <<-EOT\n" + ("y" * 1000 + "\n") * 100 + "EOT\n")
        self.assertLessEqual(len(block.attrs["a"][0]), module.MAX_HEREDOC)

    def test_a_symlinked_tf_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {"real/bad.tf": 'resource "google_monitoring_alert_policy" "p" {\n}\n'})
            os.makedirs(os.path.join(tmp, "root"))
            os.symlink(os.path.join(tmp, "real", "bad.tf"), os.path.join(tmp, "root", "link.tf"))
            result = run_lint("--root", os.path.join(tmp, "root"))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_a_named_pipe_called_main_tf_is_skipped_not_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.mkfifo(os.path.join(tmp, "pipe.tf"))
            result = run_lint("--root", tmp)  # a read of the pipe would block until the 60 s timeout
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_a_default_config_symlinked_outside_the_root_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {"root/main.tf": "", "outside/config.json": '{"version": 1}'})
            os.makedirs(os.path.join(tmp, "root", "docs", "operations", "alerts"))
            os.symlink(os.path.join(tmp, "outside", "config.json"),
                       os.path.join(tmp, "root", "docs", "operations", "alerts", "config.json"))
            result = run_lint("--root", os.path.join(tmp, "root"))
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("outside the root", result.stderr)

    def test_a_default_config_inside_the_root_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {
                "main.tf": good_text(),
                "docs/operations/alerts/config.json": '{"version": 1, "lint": {"env_suffixes": ["staging"]}}',
            })
            result = run_lint("--root", tmp)
        self.assertEqual(failing_ids(result.stdout), {"AS-2c"})

    def test_a_file_over_the_2_mb_cap_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "big.tf"), "w", encoding="utf-8") as handle:
                handle.write("#" * 2_000_001)
            result = run_lint("--root", tmp)
        self.assert_clean_error(result)
        self.assertIn("larger than", result.stderr)

    def test_skip_dirs_are_not_walked_unless_the_config_empties_them(self):
        bad = 'resource "google_monitoring_alert_policy" "p" {\n}\n'
        with tempfile.TemporaryDirectory() as tmp:
            write_tree(tmp, {".terraform/modules/bad.tf": bad})
            skipped = run_lint("--root", tmp)
            config = os.path.join(tmp, "config.json")
            with open(config, "w", encoding="utf-8") as handle:
                json.dump({"version": 1, "lint": {"skip_dirs": []}}, handle)
            walked = run_lint("--root", tmp, "--config", config)
        self.assertEqual((skipped.returncode, skipped.stdout), (EXIT_OK, ""))
        self.assertEqual(walked.returncode, EXIT_FAILURES)


if __name__ == "__main__":
    unittest.main()
