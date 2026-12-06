"""Tests for plugin/scripts/alert-lint (design section 7): fixture runner, CHECKS, config, safety."""

import ast
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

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
# Checks listed in CHECKS that have no function yet: every check is implemented.
PENDING_IDS = set()
STANDARD = os.path.join(REPO, "plugin", "skills", "actionable-alerts", "reference", "standard.md")
MAX_BUDGET_NAME = 60  # design section 7, GCP-6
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


def run_fixture(name):
    """Lint one fixture dir the way the runner does: its config.json, when present, is passed by --config."""
    root = os.path.join(FIXTURES, name)
    args = ["--root", root]
    config = os.path.join(root, "config.json")
    if os.path.isfile(config):
        args += ["--config", config]
    return run_lint(*args)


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
                result = run_fixture(name)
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

    def test_every_check_has_a_good_and_a_bad_fixture(self):
        for check_id in sorted(self.module.CHECKS):
            with self.subTest(check=check_id):
                good, bad = run_fixture("good--" + check_id), run_fixture("bad-" + check_id)
                self.assertEqual((good.returncode, good.stdout, good.stderr), (EXIT_OK, "", ""))
                self.assertEqual(bad.returncode, EXIT_FAILURES, bad.stdout)
                self.assertEqual(failing_ids(bad.stdout), {check_id}, bad.stdout)

    def test_emitted_ids_equal_checks(self):
        # Q-2: an id the lint prints is a CHECKS key, and every CHECKS key is printed by some bad fixture.
        literals = {
            node.value for node in ast.walk(ast.parse(self.source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and re.fullmatch(ID, node.value)
        }
        self.assertEqual(literals, set(self.module.CHECKS))
        emitted = set()
        for name in os.listdir(FIXTURES):
            if classify_fixture(name)[0] == "bad":
                emitted |= failing_ids(run_fixture(name).stdout)
        self.assertEqual(emitted, set(self.module.CHECKS))

    def test_every_check_id_is_in_the_standard(self):
        with open(STANDARD, encoding="utf-8") as handle:
            standard = handle.read()
        for check_id in sorted(self.module.CHECKS):
            with self.subTest(check=check_id):
                self.assertRegex(standard, r"(?<![\w-])%s(?!\w)" % re.escape(check_id))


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

    def budget_tree(self, name="[P3] Monthly spend of example-project (prod)", mail="", threshold_rules=True):
        rules = "  threshold_rules {\n    threshold_percent = 1.0\n  }\n" if threshold_rules else ""
        text = 'resource "google_billing_budget" "b" {\n  display_name = "%s"\n%s%s}\n' % (name, rules, mail)
        return {"main.tf": text}

    def test_a_budget_name_of_60_characters_passes_and_61_fails(self):
        for length, expected in ((60, EXIT_OK), (61, EXIT_FAILURES)):
            with self.subTest(length=length):
                name = "[P3] " + "a" * (length - 5)
                result = self.lint_tree(self.budget_tree(name))
                self.assertEqual(result.returncode, expected, result.stdout)
                self.assertEqual(failing_ids(result.stdout), set() if expected == EXIT_OK else {"GCP-6"})

    def test_an_interpolation_in_a_budget_name_counts_as_10_characters(self):
        # 5 prefix + 45 plain + a 10-count interpolation = 60; one more plain character is 61.
        long_expression = "${var.a_variable_with_a_very_long_name_that_is_over_60_characters_by_itself}"
        for plain, expected in ((45, EXIT_OK), (46, EXIT_FAILURES)):
            with self.subTest(plain=plain):
                name = "[P3] " + "a" * plain + long_expression
                result = self.lint_tree(self.budget_tree(name))
                self.assertEqual(result.returncode, expected, result.stdout)
                self.assertEqual(failing_ids(result.stdout), set() if expected == EXIT_OK else {"GCP-6"})

    def test_a_default_recipients_budget_without_a_monitoring_channel_fails_gcp_5(self):
        mail = "  all_updates_rule {\n    disable_default_iam_recipients = true\n%s  }\n"
        cases = (
            ("no channel", mail % "", {"GCP-5"}),
            ("empty channel list", mail % "    monitoring_notification_channels = []\n", {"GCP-5"}),
            ("a channel", mail % "    monitoring_notification_channels = [var.mail]\n", set()),
        )
        for label, rule, expected in cases:
            with self.subTest(case=label):
                self.assertEqual(failing_ids(self.lint_tree(self.budget_tree(mail=rule)).stdout), expected)

    def test_a_budget_that_keeps_default_recipients_or_has_no_threshold_rules_passes_gcp_5(self):
        keeps = "  all_updates_rule {\n    disable_default_iam_recipients = false\n  }\n"
        for label, tree in (
            ("recipients kept", self.budget_tree(mail=keeps)),
            ("no all_updates_rule", self.budget_tree()),
            ("no threshold rules", self.budget_tree(mail=keeps.replace("false", "true"), threshold_rules=False)),
        ):
            with self.subTest(case=label):
                self.assertNotIn("GCP-5", failing_ids(self.lint_tree(tree).stdout))

    def dev_tree(self, dev_paths, dev_regexes, channel, directory="dev"):
        config = {"version": 1, "lint": {"dev_paths": dev_paths, "channels": {"dev": dev_regexes, "p2": [r"\blocal\."]}}}
        policy = good_text().replace("local.p2_channels", channel)
        return {"docs/operations/alerts/config.json": json.dumps(config), directory + "/main.tf": policy}

    def test_as_8a_is_off_while_dev_paths_is_empty(self):
        result = self.lint_tree(self.dev_tree([], [r"\blocal\.dev_channels\b"], "local.dev_channels"))
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_as_8a_fails_a_dev_path_policy_on_a_non_dev_channel_and_a_prod_policy_on_a_dev_channel(self):
        dev_regexes = [r"\blocal\.dev_channels\b"]
        for label, tree in (
            ("dev path, prod channel", self.dev_tree(["dev"], dev_regexes, "local.p2_channels")),
            ("prod path, dev channel", self.dev_tree(["dev"], dev_regexes, "local.dev_channels", "prod")),
        ):
            with self.subTest(case=label):
                self.assertEqual(failing_ids(self.lint_tree(tree).stdout), {"AS-8a"})

    def test_as_8a_matches_whole_path_segments_of_dev_paths(self):
        # "dev" must not claim "devops/": that policy is prod, so its dev channel fails.
        tree = self.dev_tree(["dev"], [r"\blocal\.dev_channels\b"], "local.dev_channels", "devops")
        self.assertEqual(failing_ids(self.lint_tree(tree).stdout), {"AS-8a"})

    def test_an_early_alert_is_accepted_beside_an_act_now_sibling(self):
        # The early P3 band is 80 up to 95 and the act-now P1 starts at 95: the P2 policy of the fixture is left out.
        _, p3, _, p1 = fixture_text("good--AS-5d--three-levels").split('resource "google_monitoring_alert_policy"')
        early_up_to_95 = p3.replace("threshold_value = 90\n", "threshold_value = 95\n", 1)
        text = ''.join('resource "google_monitoring_alert_policy"' + part for part in (early_up_to_95, p1))
        result = self.lint_tree({"main.tf": text})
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
        # Counts reads of record.tier and calls of _environment, the work units of a family scan, so no clock
        # is involved (#578, #600): a scan per call makes either about COUNT squared, the index about 4 * COUNT.
        module = load_module()
        count = 2000
        text = "".join(
            'resource "google_monitoring_alert_policy" "p%d" {\n  user_labels = {\n    family = "f"\n'
            '    tier = "act-now"\n  }\n}\n' % number
            for number in range(count)
        )
        records = [module.gcp_alert("a.tf", block) for block in module.parse_hcl(text).kids("resource")]
        reads = []

        class CountedRecord(module.Record):
            @property
            def tier(self):
                reads.append(1)
                return self._tier

        for record in records:
            record._tier = record.__dict__.pop("tier")
            record.__class__ = CountedRecord
        environments = []
        original = module._environment
        module._environment = lambda record: environments.append(1) or original(record)
        context = module.Context(module.load_config(os.path.join(os.devnull, "absent")), records)
        for record in records:
            module._family_has_act_now(record, context)
            module._single_act_now_signal(record, context)
            module._family_levels(record, context)
        self.assertLessEqual(len(reads), 5 * count)
        self.assertLessEqual(len(environments), 5 * count)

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
        budget_ids = {"GCP-5", "GCP-6"}
        self.assertEqual({i for i, t in raw.items() if t == "google_billing_budget"}, budget_ids)
        self.assertEqual({t for i, t in raw.items() if i not in budget_ids}, {"google_monitoring_alert_policy"})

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


def fixture_text(name):
    with open(os.path.join(FIXTURES, name, "main.tf"), encoding="utf-8") as handle:
        return handle.read()


class BandingTest(unittest.TestCase):
    """AS-5d: only the highest level of a family can be open (T-020)."""

    @classmethod
    def setUpClass(cls):
        cls.module = load_module()

    def lint_text(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            return run_lint("--root", write_tree(tmp, {"main.tf": text}))

    def test_in_the_overlap_fixture_the_failure_names_the_p2_and_p1_policies_not_the_p3_one(self):
        result = self.lint_text(fixture_text("bad-AS-5d--three-levels-overlap"))
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("disk_p2", result.stdout)
        self.assertIn("disk_p1", result.stdout)
        self.assertNotIn("disk_p3", result.stdout)

    def test_a_marker_value_shared_by_two_levels_that_are_not_neighbours_names_both(self):
        result = self.lint_text(fixture_text("bad-AS-5d--marker-nonneighbour"))
        self.assertIn("disk_p3 and google_monitoring_alert_policy.disk_p1 share the marker value P3", result.stdout)

    def test_a_threshold_that_is_a_variable_is_not_banded_and_fails_closed(self):
        text = fixture_text("good--AS-5d--three-levels").replace("threshold_value = 95\n", "threshold_value = var.p1_floor\n")
        result = self.lint_text(text)
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("no recognized banding", result.stdout)

    def test_a_ceiling_and_a_floor_that_are_both_inclusive_overlap_at_the_edge(self):
        text = fixture_text("good--AS-5d--three-levels").replace("COMPARISON_LT", "COMPARISON_LE")
        self.assertEqual(failing_ids(self.lint_text(text).stdout), {"AS-5d"})

    def test_a_level_that_reads_another_metric_is_not_banded_with_the_rest(self):
        text = fixture_text("good--AS-5d--three-levels").replace("percent_used", "percent_free", 2)
        result = self.lint_text(text)
        self.assertIn("different metrics", result.stdout)

    def test_a_level_with_two_floors_is_not_banded(self):
        text = fixture_text("good--AS-5d--three-levels").replace("COMPARISON_LT", "COMPARISON_GE", 1)
        result = self.lint_text(text)
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("disk_p3", result.stdout)

    def test_two_conditions_joined_by_or_are_not_a_band(self):
        text = fixture_text("good--AS-5d--three-levels").replace('"AND_WITH_MATCHING_RESOURCE"', '"OR"', 1)
        self.assertEqual(failing_ids(self.lint_text(text).stdout), {"AS-5d"})

    def test_a_band_with_plain_and_fails_because_two_time_series_can_meet_it(self):
        # #631: the same text with AND_WITH_MATCHING_RESOURCE is good--AS-5d--three-levels, which passes.
        text = fixture_text("good--AS-5d--three-levels").replace('"AND_WITH_MATCHING_RESOURCE"', '"AND"')
        result = self.lint_text(text)
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("combiner AND_WITH_MATCHING_RESOURCE", result.stdout)  # names the fix

    def test_a_band_whose_two_conditions_read_different_filters_fails(self):
        text = fixture_text("good--AS-5d--three-levels").replace("percent_used", "percent_free", 1)
        self.assertEqual(failing_ids(self.lint_text(text).stdout), {"AS-5d"})

    def test_an_exclusive_ceiling_and_an_exclusive_floor_at_one_number_leave_a_gap(self):
        text = fixture_text("good--AS-5d--three-levels").replace("COMPARISON_GE", "COMPARISON_GT")
        result = self.lint_text(text)
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("leave a gap", result.stdout)

    def test_a_gt_floor_with_a_le_ceiling_at_each_shared_edge_passes(self):
        text = fixture_text("good--AS-5d--three-levels").replace("COMPARISON_GE", "COMPARISON_GT").replace("COMPARISON_LT", "COMPARISON_LE")
        result = self.lint_text(text)
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_a_top_level_with_a_ceiling_fails_because_nothing_fires_above_it(self):
        # P3 80 to 90 and P2 90 to 95 with no P1: the top level (P2) has a ceiling.
        text = fixture_text("good--AS-5d--three-levels")
        result = self.lint_text(text[:text.index('resource "google_monitoring_alert_policy" "disk_p1"')])
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("nothing fires above it", result.stdout)
        self.assertIn("disk_p2", result.stdout)

    def test_a_band_whose_floor_is_not_below_its_ceiling_is_empty_and_fails(self):
        text = fixture_text("good--AS-5d--three-levels").replace("threshold_value = 90\n", "threshold_value = 80\n", 1)
        self.assertIn("empty band", self.lint_text(text).stdout)

    def test_different_marker_fields_in_one_family_fail(self):
        # #629: P1 reads a metric label while P3 and P2 read the log field.
        text = fixture_text("good--AS-5d--three-levels-marker")
        head, p1 = text.rsplit('resource "google_monitoring_alert_policy"', 1)
        result = self.lint_text(head + 'resource "google_monitoring_alert_policy"' + p1.replace("jsonPayload.alert_level", "metric.labels.alert_level"))
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("use different marker fields", result.stdout)

    def level(self, *filters):
        """A policy record with one log-match condition per filter text (each an HCL string literal)."""
        conditions = "".join('  conditions {\n    condition_matched_log {\n      filter = %s\n    }\n  }\n' % text for text in filters)
        block = self.module.parse_hcl('resource "google_monitoring_alert_policy" "p" {\n%s}\n' % conditions).kids("resource")[0]
        return self.module.gcp_alert("a.tf", block)

    def test_a_marker_group_a_not_group_and_a_second_unmarked_condition_are_not_markers(self):
        # #632 and #625: three shapes that used to count as a marker.
        marker = r'jsonPayload.alert_level = \"P2\"'
        grouped = r'"textPayload:\"x\" OR (a=1 AND %s AND b=2)"' % marker
        negated = r'"c=3 AND NOT (a=1 AND %s AND b=2)"' % marker
        plain = r'"c=3 AND %s"' % marker
        for name, record in (
            ("OR then a group", self.level(grouped)),
            ("NOT group", self.level(negated)),
            ("one condition unmarked", self.level(plain, r'"textPayload:\"P2\""')),
            ("values differ", self.level(plain, r'"c=3 AND jsonPayload.alert_level = \"P1\""')),
        ):
            with self.subTest(shape=name):
                self.assertIsNone(self.module._marker(record))

    def test_every_condition_with_the_same_marker_is_a_marker(self):
        both = self.level(r'"c=3 AND jsonPayload.alert_level = \"P2\""', r'"d=4 AND jsonPayload.alert_level = \"P2\""')
        self.assertEqual(self.module._marker(both), ("jsonPayload.alert_level", "P2"))

    def test_and_inside_a_quoted_string_does_not_split_a_clause(self):
        # #628: with the quotes ignored this splits into three clauses.
        clauses = self.module._and_clauses('textPayload:"a AND b" AND x=1')
        self.assertEqual(clauses, ['textPayload:"a AND b"', "x=1"])

    def test_a_heredoc_filter_is_read_as_written_so_escaped_quotes_are_not_a_marker(self):
        # #636: HCL does not undo backslashes in a heredoc, so Cloud Logging sees one text match.
        escaped = '<<-EOT\nc=3 AND jsonPayload.alert_level = \\"P2\\"\nEOT'
        control = '<<-EOT\nc=3 AND jsonPayload.alert_level = "P2"\nEOT'
        self.assertIsNone(self.module._marker(self.level(escaped)))
        self.assertEqual(self.module._marker(self.level(control)), ("jsonPayload.alert_level", "P2"))

    def test_a_filter_with_a_terraform_template_is_not_a_marker(self):
        # #637: the template is filled in at apply, so the lint cannot read what Cloud Logging will get.
        for name, text in (
            ("template clause", r'"c=3 AND jsonPayload.alert_level = \"P2\" AND ${var.extra}"'),
            ("templated value", r'"c=3 AND jsonPayload.alert_level = \"${local.x}\""'),
            ("directive", r'"c=3 AND jsonPayload.alert_level = \"P2\" AND %{ if true }a=1%{ endif }"'),
        ):
            with self.subTest(shape=name):
                self.assertIsNone(self.module._marker(self.level(text)))

    def test_a_no_break_space_and_a_comment_marker_hide_nothing(self):
        # Security r2 Nits 2 and 3: only ASCII white space separates words, and `--` starts a comment.
        for name, text in (
            ("no-break space", '"c=3\u00a0AND\u00a0jsonPayload.alert_level = \\"P2\\""'),
            ("comment", r'"c=3 AND jsonPayload.alert_level = \"P2\" AND x--"'),
        ):
            with self.subTest(shape=name):
                self.assertIsNone(self.module._marker(self.level(text)))

    def test_a_level_with_only_a_ceiling_is_not_banded_and_the_lint_does_not_crash(self):
        # #641: the P3 floor becomes a second ceiling, so the level has no floor.
        result = self.lint_text(fixture_text("good--AS-5d--three-levels").replace("COMPARISON_GE", "COMPARISON_LT", 1))
        self.assertEqual((result.returncode, result.stderr, failing_ids(result.stdout)), (EXIT_FAILURES, "", {"AS-5d"}))
        self.assertIn("no recognized banding", result.stdout)

    def test_a_level_with_two_floors_is_not_banded_and_the_lint_does_not_crash(self):
        result = self.lint_text(fixture_text("good--AS-5d--three-levels").replace("COMPARISON_LT", "COMPARISON_GT", 1))
        self.assertEqual((result.returncode, result.stderr, failing_ids(result.stdout)), (EXIT_FAILURES, "", {"AS-5d"}))
        self.assertIn("no recognized banding", result.stdout)

    def test_a_filter_that_is_not_a_flat_and_chain_has_no_clauses(self):
        for text in ('a OR b', 'a AND NOT b', 'a AND (b)', '-a AND b', 'a AND "unclosed', 'a AND "x\\"'):
            with self.subTest(filter=text):
                self.assertIsNone(self.module._and_clauses(text))

    def test_an_unclosed_quote_filter_of_20000_characters_is_read_in_linear_time(self):
        # #626: the old tokenizer rescanned from every quote.
        for text in ('"' + "x" * 20000, 'x "' * 6667, '"\\' * 10000 + "z"):
            with self.subTest(length=len(text)):
                started = time.monotonic()
                self.assertIsNone(self.module._and_clauses(text))
                self.assertLess(time.monotonic() - started, 0.5)

    def test_a_marker_is_one_structured_field_equality(self):
        record = self.level(r'"resource.type=\"gce_instance\" AND jsonPayload.alert_level = \"P2\""')
        self.assertEqual(self.module._marker(record), ("jsonPayload.alert_level", "P2"))

    def test_a_marker_text_inside_a_quoted_string_is_not_a_marker(self):
        hostile = r'"textPayload:\"x AND jsonPayload.alert_level = \\\"P2\\\"\""'
        self.assertIsNone(self.module._marker(self.level(hostile)))

    def test_a_substring_a_regex_or_an_or_clause_is_not_a_marker(self):
        for text in (
            r'"jsonPayload.alert_level : \"P2\""',
            r'"jsonPayload.alert_level =~ \"P2\""',
            r'"jsonPayload.alert_level = \"P2\" OR jsonPayload.alert_level = \"P1\""',
            r'"textPayload = \"P2\""',
        ):
            with self.subTest(filter=text):
                self.assertIsNone(self.module._marker(self.level(text)))

    def test_an_hcl_unicode_escape_in_a_quoted_filter_is_not_a_marker(self):
        # #646: HCL renders \u and \U escapes, so what the lint reads is not what Cloud Logging gets (fail closed).
        marker = r'jsonPayload.alert_level = \"P2\"'  # a real marker clause stays readable next to the hiding escape
        for name, text in (
            ("escaped quote", r'"%s AND t:\u0022 AND x=1 AND y=\u0022"' % marker),
            ("escaped quote, long form", r'"%s AND t:\U00000022 AND x=1 AND y=\U00000022"' % marker),
            ("escaped comment marker", r'"%s AND x \u002d\u002d y"' % marker),
            ("escaped parentheses with OR", r'"\u0028a=1 AND %s AND b=2\u0029 \u004fR c=3"' % marker),
            ("escaped newline", r'"%s AND x\n"' % marker),
        ):
            with self.subTest(shape=name):
                self.assertIsNone(self.module._marker(self.level(text)))

    def test_an_escaped_backslash_is_still_read_and_a_marker_stays_a_marker(self):
        record = self.level(r'"c=3 AND jsonPayload.alert_level = \"P2\" AND path=\"a\\b\""')
        self.assertEqual(self.module._marker(record), ("jsonPayload.alert_level", "P2"))

    def test_a_no_break_space_inside_the_marker_clause_is_not_a_marker(self):
        # #647: only an ASCII space or tab may sit around the `=`; a regex \s would let U+00A0 through.
        for gap in ("\u00a0", " \u00a0", "\u2003"):
            with self.subTest(gap=repr(gap)):
                record = self.level('"c=3 AND jsonPayload.alert_level%s= \\"P2\\""' % gap)
                self.assertIsNone(self.module._marker(record))
        self.assertEqual(self.module._marker(self.level('"jsonPayload.alert_level\t= \\"P2\\""')), ("jsonPayload.alert_level", "P2"))

    def test_the_unless_fixtures_name_the_level_whose_unless_is_not_the_next_query(self):
        result = self.lint_text(fixture_text("bad-AS-5d--unless-wrong-expr"))
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("disk_p2", result.stdout)
        self.assertNotIn("disk_p3", result.stdout)
        self.assertIn("unless", result.stdout)

    def test_unless_is_case_insensitive_and_spacing_does_not_matter(self):
        text = fixture_text("good--AS-5d--three-levels-unless").replace("0.8 unless", "0.8   UNLESS   ").replace("> 0.9 unless", ">  0.9 Unless")
        self.assertEqual((self.lint_text(text).returncode), EXIT_OK)

    def test_a_top_level_with_an_unless_fails_because_nothing_fires_above_it(self):
        text = fixture_text("good--AS-5d--three-levels-unless").replace('"shop_disk_used_ratio > 0.95"', '"shop_disk_used_ratio > 0.95 unless shop_disk_used_ratio > 0.99"')
        result = self.lint_text(text)
        self.assertIn("top level", result.stdout)
        self.assertIn("disk_p1", result.stdout)

    def test_a_lower_level_without_an_unless_overlaps_the_next(self):
        text = fixture_text("good--AS-5d--three-levels-unless").replace(" unless shop_disk_used_ratio > 0.9\"", '"')
        result = self.lint_text(text)
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertIn("disk_p3", result.stdout)

    def test_an_unless_that_names_its_own_query_leaves_the_level_empty(self):
        text = fixture_text("good--AS-5d--three-levels-unless").replace("0.8 unless shop_disk_used_ratio > 0.9", "0.8 unless shop_disk_used_ratio > 0.8")
        self.assertIn("AS-5d", failing_ids(self.lint_text(text).stdout))

    def test_a_query_the_lint_cannot_read_is_not_banded_and_fails_closed(self):
        base = fixture_text("good--AS-5d--three-levels-unless")
        for name, old, new in (
            ("two unless", "0.8 unless shop_disk_used_ratio > 0.9", "0.8 unless shop_disk_used_ratio > 0.9 unless x"),
            ("template", "> 0.9 unless", "> ${var.floor} unless"),
            ("promql comment", "0.8 unless shop_disk_used_ratio > 0.9", "0.8 # c unless shop_disk_used_ratio > 0.9"),
            ("unclosed quote", "0.8 unless shop_disk_used_ratio > 0.9", 'x{a=\\"} > 0.8 unless y'),
            ("unicode escape", "0.8 unless", "0.8 \\u0075nless"),
            ("three comparisons", "0.8 unless shop_disk_used_ratio > 0.9", "0.8 unless shop_disk_used_ratio > 0.9 unless shop_disk_used_ratio > 0.95"),
            ("backtick", "0.8 unless shop_disk_used_ratio > 0.9", "0.8 unless shop_disk_used_ratio{a=`y`} > 0.9"),
            ("hash comment", "0.8 unless shop_disk_used_ratio > 0.9", "0.8 unless shop_disk_used_ratio # c > 0.9"),
            ("no expression", "shop_disk_used_ratio > 0.8 unless shop_disk_used_ratio > 0.9", "> 0.8 unless > 0.9"),
        ):
            with self.subTest(shape=name):
                result = self.lint_text(base.replace(old, new, 1))
                self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
                self.assertIn("no recognized banding", result.stdout)

    UNLESS_QUERIES = (
        '"shop_disk_used_ratio > 0.8 unless shop_disk_used_ratio > 0.9"',
        '"shop_disk_used_ratio > 0.9 unless shop_disk_used_ratio > 0.95"',
        '"shop_disk_used_ratio > 0.95"',
    )

    def unless_family(self, p3, p2, p1):
        """The good unless fixture with the three level queries replaced (each an HCL string literal)."""
        text = fixture_text("good--AS-5d--three-levels-unless")
        for old, new in zip(self.UNLESS_QUERIES, (p3, p2, p1)):
            text = text.replace(old, new, 1)
        return text

    def test_a_chain_that_reads_a_different_expression_on_each_level_fails(self):
        # #678: every unless names the next level's query, yet the levels are three metrics that do not nest.
        result = self.lint_text(self.unless_family('"a > 0.8 unless b > 0.9"', '"b > 0.9 unless c > 0.95"', '"c > 0.95"'))
        self.assertEqual((result.returncode, failing_ids(result.stdout)), (EXIT_FAILURES, {"AS-5d"}))
        self.assertIn("different expressions", result.stdout)

    def test_an_inverted_chain_fails_because_the_numbers_do_not_rise(self):
        result = self.lint_text(self.unless_family(
            '"e > 0.9 unless e > 0.8"', '"e > 0.8 unless e > 0.95"', '"e > 0.95"'))
        self.assertEqual((result.returncode, failing_ids(result.stdout)), (EXIT_FAILURES, {"AS-5d"}))
        self.assertIn("disk_p3 must have a number below", result.stdout)

    def test_a_level_whose_number_equals_the_next_level_fails_even_when_the_chain_links(self):
        # #675 M3: the unless equals the next query, but the level and the next level start at the same number.
        result = self.lint_text(self.unless_family(
            '"e > 0.9 unless e > 0.9"', '"e > 0.9 unless e > 0.95"', '"e > 0.95"'))
        self.assertIn("disk_p3 must have a number below", result.stdout)

    def test_an_or_before_the_unless_is_not_the_form_because_unless_binds_tighter(self):
        # #673: `a or b unless c` is `a or (b unless c)`, so the level is open whenever `a` is.
        for name, query in (
            ("or before", '"s > 0.8 or s > 0 unless s > 0.9"'),
            ("or after", '"s > 0.8 unless s > 0.9 or s > 0"'),
            ("and", '"s > 0.8 and s > 0 unless s > 0.9"'),
            ("or in the expression", '"s or s > 0.8 unless s > 0.9"'),
            ("and in the expression", '"s and s > 0.8 unless s > 0.9"'),
            # #686 and #670: a set operator glued to a bracket or a name is still the operator in PromQL.
            ("or glued to a bracket", '"s or(vector(1)) > 0.8 unless s > 0.9"'),
            ("or between brackets", '"(s)or(b) > 0.8 unless s > 0.9"'),
            ("or after a call", '"sum(a)or(b) > 0.8 unless s > 0.9"'),
            ("and glued to a bracket", '"s and(b) > 0.8 unless s > 0.9"'),
            ("unless glued inside the expression", '"s unless(b) > 0.8 unless s > 0.9"'),
            ("upper case OR", '"s OR s > 0.8 unless s > 0.9"'),
            ("upper case AND between brackets", '"(s)AND(b) > 0.8 unless s > 0.9"'),
        ):
            with self.subTest(shape=name):
                result = self.lint_text(self.unless_family(query.replace("s >", "shop_disk_used_ratio >"), *self.UNLESS_QUERIES[1:]))
                self.assertEqual((result.returncode, failing_ids(result.stdout)), (EXIT_FAILURES, {"AS-5d"}))
                self.assertIn("no recognized banding", result.stdout)

    def test_an_unless_glued_to_a_parenthesis_or_a_comparison_glued_to_its_number_is_not_the_form(self):
        # #670: `unless(` is still the unless operator in PromQL, so a form the lint cannot read must fail, not pass.
        for name, query in (
            ("glued unless", '"shop_disk_used_ratio > 0.8 unless(shop_disk_used_ratio > 0.9)"'),
            ("spaced group", '"shop_disk_used_ratio > 0.8 unless (shop_disk_used_ratio > 0.9)"'),
            ("glued comparison", '"shop_disk_used_ratio>0.8 unless shop_disk_used_ratio > 0.9"'),
            ("single quote", '"shop_disk_used_ratio{a=\'x\'} > 0.8 unless shop_disk_used_ratio > 0.9"'),
            ("less than", '"shop_disk_used_ratio < 0.8 unless shop_disk_used_ratio > 0.9"'),
        ):
            with self.subTest(shape=name):
                result = self.lint_text(self.unless_family(query, *self.UNLESS_QUERIES[1:]))
                self.assertEqual((result.returncode, failing_ids(result.stdout)), (EXIT_FAILURES, {"AS-5d"}))
                self.assertIn("no recognized banding", result.stdout)

    def test_the_greater_or_equal_chain_is_the_form_too(self):
        text = fixture_text("good--AS-5d--three-levels-unless").replace(" > 0.", " >= 0.")
        self.assertEqual(self.lint_text(text).returncode, EXIT_OK)

    def test_names_that_contain_a_set_operator_as_a_substring_are_still_the_form(self):
        # #686: the expression is split on non-name characters, so a name or a quoted label value with `or` in it must pass.
        for name, expression in (
            ("order", "shop_order_total"),
            ("unless in a name", "unless_total"),
            ("and in a name", "band_x:android"),
            ("hyphen and or in label values", 'shop_disk_used_ratio{job=\\"a-b\\",kind=\\"or\\"}'),
        ):
            with self.subTest(name=name):
                text = fixture_text("good--AS-5d--three-levels-unless").replace("shop_disk_used_ratio", expression)
                self.assertEqual(self.lint_text(text).returncode, EXIT_OK)

    def test_a_metric_name_is_case_sensitive_so_two_cases_are_two_expressions(self):
        text = fixture_text("good--AS-5d--three-levels-unless").replace(
            "shop_disk_used_ratio > 0.8 unless shop_disk_used_ratio > 0.9", "Shop_disk_used_ratio > 0.8 unless Shop_disk_used_ratio > 0.9")
        self.assertIn("different expressions", self.lint_text(text).stdout)

    def test_an_expression_with_spaces_inside_it_is_compared_word_by_word(self):
        spaced = fixture_text("good--AS-5d--three-levels-unless").replace("shop_disk_used_ratio", "rate(x[5m])  / y")
        self.assertEqual(self.lint_text(spaced).returncode, EXIT_OK)

    def test_two_budgets_with_one_name_in_two_directories_are_two_families(self):
        # #675 M10: without a suffix in the name, the directory is the environment.
        budgets = fixture_text("bad-AS-5d--budget-split").replace(" (prod)", "")
        head, tail = budgets.split('resource "google_billing_budget" "monthly_spend_late"')
        late = 'resource "google_billing_budget" "monthly_spend_late"' + tail
        with tempfile.TemporaryDirectory() as tmp:
            apart = run_lint("--root", write_tree(tmp, {"a/main.tf": head, "b/main.tf": late}))
        with tempfile.TemporaryDirectory() as tmp:
            together = run_lint("--root", write_tree(tmp, {"a/main.tf": head, "a/more.tf": late}))
        self.assertEqual((apart.returncode, together.returncode), (EXIT_OK, EXIT_FAILURES))

    def test_two_mechanisms_in_one_family_fail_when_one_is_an_unless(self):
        marker = fixture_text("good--AS-5d--three-levels-marker")
        unless = fixture_text("good--AS-5d--three-levels-unless")
        head = marker[:marker.index('resource "google_monitoring_alert_policy" "disk_p2"')]
        tail = unless[unless.index('resource "google_monitoring_alert_policy" "disk_p2"'):]
        self.assertIn("mix banding mechanisms", self.lint_text(head + tail).stdout)

    def test_the_budget_split_names_both_budgets_on_the_first(self):
        result = self.lint_text(fixture_text("bad-AS-5d--budget-split"))
        self.assertEqual(failing_ids(result.stdout), {"AS-5d"})
        self.assertEqual(len(result.stdout.strip().splitlines()), 1)
        self.assertIn("monthly_spend_early", result.stdout.splitlines()[0])
        self.assertIn("monthly_spend_late", result.stdout)

    def test_budgets_of_different_names_or_environments_are_different_families(self):
        text = fixture_text("bad-AS-5d--budget-split")
        for old, new in (("[P2] Monthly spend of example-project (prod)", "[P2] Monthly spend of other-project (prod)"),
                         ("[P2] Monthly spend of example-project (prod)", "[P2] Monthly spend of example-project (dev)")):
            with self.subTest(change=new):
                self.assertEqual(self.lint_text(text.replace(old, new)).returncode, EXIT_OK)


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


ALLOWLIST = "docs/operations/alerts/lint-allowlist.txt"
CONFIG = "docs/operations/alerts/config.json"
LINT_COPY = "scripts/factory/alert-lint"  # where a project vendors the lint; the base copy is read from here
RESOURCE = "google_monitoring_alert_policy.shop_pages_down"
ISSUE = "https://github.com/example/shop/issues/1"
OTHER_ISSUE = "https://github.com/example/shop/issues/2"
GIT_ENV = dict(
    os.environ, GIT_AUTHOR_NAME="Tester", GIT_AUTHOR_EMAIL="tester",
    GIT_COMMITTER_NAME="Tester", GIT_COMMITTER_EMAIL="tester",
)


def severity_bad():
    return good_text().replace('severity     = "ERROR"', 'severity     = "WARNING"')  # AS-1b


def suffix_bad():
    return good_text().replace("(prod)", "(qa)")  # AS-2c


def both_bad():
    return severity_bad().replace("(prod)", "(qa)")


def entry(check_id, number=1, url=ISSUE, resource=RESOURCE):
    return "main.tf:%d %s %s tracked in %s" % (number, resource, check_id, url)


def config_json(**lint):
    return json.dumps({"version": 1, "lint": lint})


def script_text():
    with open(SCRIPT, encoding="utf-8") as handle:
        return handle.read()


class Repo:
    """A throwaway git repository holding a vendored copy of the lint."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.path = os.path.realpath(tmp.name)
        self.git("init", "--template=", "-q")

    def git(self, *args):
        subprocess.run(["git", "-C", self.path, *args], check=True, capture_output=True, env=GIT_ENV)

    def commit(self, files, executable=()):
        write_tree(self.path, files)
        for name in executable:
            os.chmod(os.path.join(self.path, name), 0o755)
        self.git("add", "--", *files)
        self.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "c")

    def lint(self, *args, root=None):
        """Run the lint from outside the repository, as CI runs a copy of the base script written to a temp dir."""
        return subprocess.run(
            [sys.executable, SCRIPT, "--root", root or self.path, *args],
            capture_output=True, text=True, timeout=60,
        )


class AllowlistTest(unittest.TestCase):
    def lint_files(self, files, *args):
        with tempfile.TemporaryDirectory() as tmp:
            return run_lint("--root", write_tree(tmp, files), *args)

    def test_a_listed_failure_passes(self):
        result = self.lint_files({"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n"})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_an_unlisted_failure_fails(self):
        result = self.lint_files({"main.tf": both_bad(), ALLOWLIST: entry("AS-1b") + "\n"})
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertEqual(failing_ids(result.stdout), {"AS-2c"})

    def test_a_line_without_an_issue_url_fails_and_does_not_allow_the_failure(self):
        result = self.lint_files({"main.tf": severity_bad(), ALLOWLIST: "main.tf:1 %s AS-1b no link\n" % RESOURCE})
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("allowlist", result.stdout)
        self.assertIn(" AS-1b ", result.stdout)

    def test_the_issue_url_pattern_comes_from_the_config(self):
        files = {"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n", CONFIG: config_json(issue_url=r"https://tracker\.example/\d+")}
        self.assertEqual(self.lint_files(files).returncode, EXIT_FAILURES)

    def test_a_stale_entry_fails_with_stale(self):
        result = self.lint_files({"main.tf": good_text(), ALLOWLIST: entry("AS-1b") + "\n"})
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("stale", result.stdout)

    def test_comments_and_blank_lines_in_the_allowlist_are_ignored(self):
        result = self.lint_files({"main.tf": good_text(), ALLOWLIST: "# debt\n\n   \n"})
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_the_line_number_is_not_part_of_the_entry_key(self):
        result = self.lint_files({"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b", number=999) + "\n"})
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))


class ExtraCheckTest(unittest.TestCase):
    FINDING = "main.tf:3 %s X-demo demo finding" % RESOURCE

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.realpath(self.tmp.name)

    def tree(self, files, config=None, executable=("check.sh",)):
        files = dict(files)
        files.setdefault("main.tf", good_text())
        files[CONFIG] = config_json(extra_checks=["check.sh"]) if config is None else config
        write_tree(self.root, files)
        for name in executable:
            if os.path.exists(os.path.join(self.root, name)):
                os.chmod(os.path.join(self.root, name), 0o755)

    def lint(self, *args):
        return run_lint("--root", self.root, *args)

    def assert_exit_2(self, result, text=None):
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""), result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1, result.stderr)
        if text:
            self.assertIn(text, result.stderr)

    def test_a_finding_in_the_base_format_joins_the_output(self):
        self.tree({"check.sh": "#!/bin/sh\necho '%s'\nexit 1\n" % self.FINDING})
        result = self.lint()
        self.assertEqual((result.returncode, result.stdout), (EXIT_FAILURES, self.FINDING + "\n"))

    def test_a_finding_in_the_base_format_can_be_allowlisted(self):
        self.tree({"check.sh": "#!/bin/sh\necho '%s'\nexit 1\n" % self.FINDING,
                   ALLOWLIST: entry("X-demo", number=3) + "\n"})
        self.assertEqual((self.lint().returncode, ), (EXIT_OK,))

    def test_a_stale_extra_check_entry_fails(self):
        self.tree({"check.sh": "#!/bin/sh\nexit 0\n", ALLOWLIST: entry("X-demo", number=3) + "\n"})
        self.assertIn("stale", self.lint().stdout)

    def test_the_check_gets_an_argument_list_with_the_root_and_no_shell(self):
        # The file name holds shell syntax: a shell would run `touch pwned`, an argv list runs the one file.
        name = "check; touch pwned"
        self.tree({name: "#!/bin/sh\necho \"main.tf:1 res X-arg $1 $2\"\n"},
                  config=config_json(extra_checks=[name]), executable=(name,))
        result = self.lint()
        self.assertEqual(result.stdout, "main.tf:1 res X-arg --root %s\n" % self.root)
        self.assertFalse(os.path.exists(os.path.join(self.root, "pwned")))

    def test_a_line_in_another_format_exits_2(self):
        self.tree({"check.sh": "#!/bin/sh\necho 'all good'\n"})
        self.assert_exit_2(self.lint())

    def test_exit_2_from_the_check_exits_2(self):
        self.tree({"check.sh": "#!/bin/sh\nexit 2\n"})
        self.assert_exit_2(self.lint(), "exited 2")

    def test_a_missing_file_exits_2(self):
        self.tree({})
        self.assert_exit_2(self.lint(), "not a regular file")

    def test_a_directory_exits_2(self):
        self.tree({"check.sh/inner": "x"}, executable=())
        self.assert_exit_2(self.lint(), "not a regular file")

    def test_a_named_pipe_exits_2(self):
        self.tree({}, executable=())
        os.mkfifo(os.path.join(self.root, "check.sh"))
        self.assert_exit_2(self.lint(), "not a regular file")

    def test_a_symlink_that_leaves_the_root_exits_2(self):
        outside = os.path.join(self.root, "outside")
        root = os.path.join(self.root, "root")
        write_tree(self.root, {"outside/evil.sh": "#!/bin/sh\necho 'main.tf:1 res X-evil e'\n"})
        os.chmod(os.path.join(outside, "evil.sh"), 0o755)
        write_tree(root, {"main.tf": good_text(), CONFIG: config_json(extra_checks=["check.sh"])})
        os.symlink(os.path.join(outside, "evil.sh"), os.path.join(root, "check.sh"))
        self.assert_exit_2(run_lint("--root", root), "outside the root")

    def test_an_absolute_path_and_a_dotdot_path_exit_2(self):
        for path in ("/bin/sh", "../check.sh", "a/../../check.sh"):
            with self.subTest(path=path):
                self.tree({}, config=config_json(extra_checks=[path]))
                self.assert_exit_2(self.lint())

    def test_an_exit_1_without_a_finding_line_exits_2_with_the_last_stderr_line(self):
        self.tree({"check.sh": "#!/bin/sh\necho 'Traceback' >&2\necho 'ImportError: no helper' >&2\nexit 1\n"})
        self.assert_exit_2(self.lint(), "ImportError: no helper")

    def test_an_exit_1_with_no_output_at_all_exits_2(self):
        self.tree({"check.sh": "#!/bin/sh\nexit 1\n"})
        self.assert_exit_2(self.lint(), "without a finding line")

    def test_stderr_without_a_finding_line_exits_2_even_on_exit_0(self):
        self.tree({"check.sh": "#!/bin/sh\necho 'warning' >&2\nexit 0\n"})
        self.assert_exit_2(self.lint(), "without a finding line")

    def test_a_finding_then_stderr_then_exit_1_exits_2(self):
        self.tree({"check.sh": "#!/bin/sh\necho '%s'\necho 'boom' >&2\nexit 1\n" % self.FINDING})
        self.assert_exit_2(self.lint(), "after writing to stderr (boom)")

    def timed_out_main(self, **limits):
        module = load_module()
        module.EXTRA_CHECK_TIMEOUT = 0.3
        for name, value in limits.items():
            setattr(module, name, value)
        stderr = io.StringIO()
        started = time.monotonic()
        with contextlib.redirect_stderr(stderr):
            code = module.main(["--root", self.root])
        return code, stderr.getvalue(), time.monotonic() - started, module

    def test_a_timeout_with_a_grandchild_in_its_own_session_holding_the_pipes_exits_2_soon(self):
        script = ("#!/usr/bin/env python3\nimport os, time\n"
                  "if os.fork() == 0:\n    os.setsid()\n    time.sleep(8)\n    os._exit(0)\n"
                  "time.sleep(30)\n")
        self.tree({"check.sh": script})
        code, message, elapsed, _ = self.timed_out_main(REAP_TIMEOUT=0.3)
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("timed out", message)
        self.assertLess(elapsed, 5)  # about 0.6 s; waiting for the grandchild's pipes takes 8 s

    def test_a_group_kill_refused_with_permission_error_still_exits_2_without_a_traceback(self):
        self.tree({"check.sh": "#!/bin/sh\nexec sleep 30\n"})
        module = load_module()

        def refuse(*_):
            raise PermissionError

        original = module.os.killpg
        module.os.killpg = refuse
        self.addCleanup(setattr, module.os, "killpg", original)
        module.EXTRA_CHECK_TIMEOUT = 0.3
        stderr = io.StringIO()
        started = time.monotonic()
        with contextlib.redirect_stderr(stderr):
            code = module.main(["--root", self.root])
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("timed out", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertLess(time.monotonic() - started, 5)  # the child was killed directly, not left for 30 s

    def test_a_group_that_already_ended_is_not_an_error(self):
        self.tree({"check.sh": "#!/bin/sh\nexec sleep 30\n"})
        module = load_module()

        def gone(*_):
            raise ProcessLookupError

        original = module.os.killpg
        module.os.killpg = gone
        self.addCleanup(setattr, module.os, "killpg", original)
        module.EXTRA_CHECK_TIMEOUT = 0.3
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(module.main(["--root", self.root]), EXIT_ERROR)

    def test_a_kill_refused_for_a_leader_under_another_user_id_still_exits_2_without_a_traceback(self):
        # Security T-019 r3 Nit 2: killpg and kill both raise PermissionError while the leader lives on.
        self.tree({"check.sh": "#!/bin/sh\nexec sleep 30\n"})
        module = load_module()
        started = []

        class Unkillable(subprocess.Popen):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                started.append(self.pid)

            def kill(self):
                raise PermissionError

        def refuse(*_):
            raise PermissionError

        real_killpg = os.killpg

        def reap():  # the refused children are still running
            for pid in started:
                real_killpg(pid, 9)
                os.waitpid(pid, 0)

        self.addCleanup(reap)
        module.EXTRA_CHECK_TIMEOUT = module.REAP_TIMEOUT = 0.3
        stderr = io.StringIO()
        started_at = time.monotonic()
        with mock.patch.object(subprocess, "Popen", Unkillable), mock.patch.object(os, "killpg", refuse), \
                contextlib.redirect_stderr(stderr):
            code = module.main(["--root", self.root])
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("timed out", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())
        self.assertLess(time.monotonic() - started_at, 5)

    def test_a_check_that_ignores_sigterm_is_killed_with_sigkill(self):
        # #617: the group kill must be SIGKILL; a SIGTERM leaves this leader running.
        self.tree({"check.sh": '#!/bin/sh\necho $$ > "$2/check.pid"\ntrap "" TERM\nwhile :; do sleep 1; done\n'})
        module = load_module()
        module.EXTRA_CHECK_TIMEOUT = 1.5  # long enough for the shell to write its pid
        module.REAP_TIMEOUT = 0.3
        with contextlib.redirect_stderr(io.StringIO()):
            code = module.main(["--root", self.root])
        with open(os.path.join(self.root, "check.pid"), encoding="utf-8") as handle:
            pid = int(handle.read())
        self.addCleanup(lambda: subprocess.run(["kill", "-9", str(pid)], capture_output=True))
        self.assertEqual(code, EXIT_ERROR)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_a_timeout_stops_the_whole_process_group(self):
        module = load_module()
        module.EXTRA_CHECK_TIMEOUT = 0.3
        self.tree({"check.sh": "#!/bin/sh\nsleep 30 &\nwait\n"})  # the grandchild holds the pipes open
        started = time.monotonic()
        with contextlib.redirect_stderr(io.StringIO()):
            code = module.main(["--root", self.root])
        self.assertEqual(code, EXIT_ERROR)
        self.assertLess(time.monotonic() - started, 15)  # 30 s without the group kill

    def test_a_check_that_outlives_the_timeout_exits_2(self):
        module = load_module()
        module.EXTRA_CHECK_TIMEOUT = 0.3
        self.tree({"check.sh": "#!/bin/sh\nexec sleep 30\n"})
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = module.main(["--root", self.root])
        self.assertEqual(code, EXIT_ERROR)
        self.assertIn("timed out", stderr.getvalue())

    def test_the_timeout_is_120_seconds(self):
        self.assertEqual(load_module().EXTRA_CHECK_TIMEOUT, 120)


class BaseRefTest(unittest.TestCase):
    def lint_commits(self, base_files, head_files, *args, base_exec=(), head_exec=()):
        repo = Repo(self)
        repo.commit(base_files, base_exec)
        repo.commit(head_files, head_exec)
        return repo.lint("--base-ref", "HEAD~1", *args)

    def test_an_unknown_ref_exits_2(self):
        repo = Repo(self)
        repo.commit({"main.tf": good_text(), LINT_COPY: script_text()})
        result = repo.lint("--base-ref", "no-such-ref")
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)

    def test_a_ref_that_starts_with_a_dash_exits_2(self):
        repo = Repo(self)
        repo.commit({"main.tf": good_text(), LINT_COPY: script_text()})
        for ref in ("-x", "--upload-pack=touch pwned"):
            with self.subTest(ref=ref):
                result = repo.lint("--base-ref=" + ref)
                self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
                self.assertIn("--base-ref", result.stderr)
        self.assertFalse(os.path.exists(os.path.join(repo.path, "pwned")))

    def test_a_ref_shaped_like_a_git_option_exits_2_and_writes_nothing(self):
        repo = Repo(self)
        repo.commit({"main.tf": good_text(), LINT_COPY: script_text()})
        result = repo.lint("--base-ref=--output=leaked")
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertFalse(os.path.exists(os.path.join(repo.path, "leaked")))
        self.assertFalse(os.path.exists("leaked"))

    def test_a_named_config_is_read_at_the_base_ref(self):
        base = {"main.tf": good_text().replace("p2_channels", "p3_channels"), LINT_COPY: script_text(),
                "ci/alerts.json": config_json(channels={"p2": [r"\blocal\.p3_channels\b"]})}
        repo = Repo(self)
        repo.commit(base)
        repo.commit({"ci/alerts.json": config_json()})  # head tightens back to the defaults: no effect
        result = repo.lint("--base-ref", "HEAD~1", "--config", os.path.join(repo.path, "ci", "alerts.json"))
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_a_named_config_missing_at_the_base_exits_2(self):
        repo = Repo(self)
        repo.commit({"main.tf": good_text(), LINT_COPY: script_text()})
        repo.commit({"new.json": config_json()})
        result = repo.lint("--base-ref", "HEAD~1", "--config", os.path.join(repo.path, "new.json"))
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("not found at the base ref", result.stderr)

    def test_a_named_config_that_is_a_symlink_in_the_tree_exits_2(self):
        repo = Repo(self)
        repo.commit({"main.tf": good_text(), LINT_COPY: script_text(), "real.json": config_json()})
        os.symlink("real.json", os.path.join(repo.path, "link.json"))
        result = repo.lint("--base-ref", "HEAD", "--config", os.path.join(repo.path, "link.json"))
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("symlink", result.stderr)

    def test_a_base_extra_check_that_crashes_after_a_finding_exits_2(self):
        base = {"main.tf": good_text(), LINT_COPY: script_text(), CONFIG: config_json(extra_checks=["check.sh"]),
                "check.sh": "#!/bin/sh\necho 'main.tf:3 %s X-demo f'\necho 'boom' >&2\nexit 1\n" % RESOURCE}
        result = self.lint_commits(base, {"note.txt": "x"}, base_exec=("check.sh",))
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("after writing to stderr", result.stderr)

    def test_a_base_extra_check_runs_with_a_working_directory_that_is_not_the_pr_tree(self):
        # The head plants helper.txt in the tree root; the base check reports it if its cwd is the tree.
        base = {"main.tf": good_text(), LINT_COPY: script_text(), CONFIG: config_json(extra_checks=["check.sh"]),
                "check.sh": "#!/bin/sh\nif [ -e helper.txt ]; then\n  echo 'main.tf:3 %s X-planted helper'\n  exit 1\nfi\nexit 0\n" % RESOURCE}
        result = self.lint_commits(base, {"helper.txt": "planted"}, base_exec=("check.sh",))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_a_head_config_that_adds_an_extra_check_has_no_effect(self):
        finding = "#!/bin/sh\necho 'main.tf:3 %s X-demo demo finding'\n" % RESOURCE
        files = {"check.sh": finding, CONFIG: config_json(extra_checks=["check.sh"])}
        base = {"main.tf": good_text(), LINT_COPY: script_text()}
        result = self.lint_commits(base, files, head_exec=("check.sh",))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_a_head_config_that_loosens_the_channels_has_no_effect(self):
        wrong_channel = good_text().replace("p2_channels", "p3_channels")
        base = {"main.tf": wrong_channel, LINT_COPY: script_text()}
        head = {CONFIG: config_json(channels={"p2": [r"\blocal\.p3_channels\b"]})}
        with_head_config = Repo(self)
        with_head_config.commit({**base, **head})
        self.assertEqual(with_head_config.lint().returncode, EXIT_OK)
        result = self.lint_commits(base, head)
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertEqual(failing_ids(result.stdout), {"AS-1c"})

    def test_an_extra_check_of_the_base_config_runs_from_the_base_copy(self):
        base = {
            "main.tf": good_text(), LINT_COPY: script_text(), CONFIG: config_json(extra_checks=["check.sh"]),
            "check.sh": "#!/bin/sh\necho 'main.tf:3 %s X-demo demo finding'\nexit 1\n" % RESOURCE,
        }
        result = self.lint_commits(base, {"check.sh": "#!/bin/sh\nexit 0\n"}, base_exec=("check.sh",), head_exec=("check.sh",))
        self.assertEqual((result.returncode, result.stdout), (EXIT_FAILURES, "main.tf:3 %s X-demo demo finding\n" % RESOURCE))

    def test_a_symlink_at_the_base_ref_for_an_extra_check_exits_2(self):
        repo = Repo(self)
        write_tree(repo.path, {"real.sh": "#!/bin/sh\nexit 0\n"})
        os.symlink("real.sh", os.path.join(repo.path, "check.sh"))
        repo.commit({"main.tf": good_text(), LINT_COPY: script_text(), CONFIG: config_json(extra_checks=["check.sh"]), "real.sh": "#!/bin/sh\nexit 0\n"})
        repo.git("add", "check.sh")
        repo.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "link")
        repo.commit({"note.txt": "x"})
        result = repo.lint("--base-ref", "HEAD~1")
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("not a regular file", result.stderr)


class ShrinkRuleTest(unittest.TestCase):
    def lint_commits(self, base_files, head_files):
        repo = Repo(self)
        repo.commit({LINT_COPY: script_text(), **base_files})
        repo.commit(head_files)
        return repo.lint("--base-ref", "HEAD~1")

    def test_a_smaller_allowlist_passes(self):
        base = {"main.tf": both_bad(), ALLOWLIST: entry("AS-1b") + "\n" + entry("AS-2c") + "\n"}
        head = {"main.tf": suffix_bad(), ALLOWLIST: entry("AS-2c") + "\n"}
        result = self.lint_commits(base, head)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (EXIT_OK, "", ""))

    def test_a_shifted_line_and_a_changed_issue_url_on_an_unchanged_entry_pass(self):
        base = {"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b", number=1) + "\n"}
        head = {"main.tf": "# one more line\n" + severity_bad(), ALLOWLIST: entry("AS-1b", number=2, url=OTHER_ISSUE) + "\n"}
        result = self.lint_commits(base, head)
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_one_entry_fixed_and_one_new_entry_of_a_known_id_fails(self):
        base = {"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n"}
        head = {"main.tf": suffix_bad(), ALLOWLIST: entry("AS-2c") + "\n"}
        result = self.lint_commits(base, head)
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("only shrinks", result.stdout)

    def test_a_lint_present_but_no_allowlist_at_the_base_makes_any_known_id_entry_fail(self):
        base = {"main.tf": good_text()}
        head = {"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n"}
        result = self.lint_commits(base, head)
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("only shrinks", result.stdout)

    def test_no_lint_at_the_base_and_one_added_at_head_skips_the_check_with_a_note(self):
        repo = Repo(self)
        repo.commit({"main.tf": good_text()})
        repo.commit({"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n", LINT_COPY: script_text()})
        result = repo.lint("--base-ref", "HEAD~1")
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))
        self.assertIn("note: first vendoring, shrink check skipped", result.stderr)

    def test_a_symlink_named_like_the_lint_at_head_does_not_count_as_adding_it(self):
        repo = Repo(self)
        repo.commit({"main.tf": good_text()})
        os.makedirs(os.path.join(repo.path, "scripts", "factory"))
        os.symlink("../../main.tf", os.path.join(repo.path, LINT_COPY))
        repo.git("add", "-A")
        repo.git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "link")
        result = repo.lint("--base-ref", "HEAD~1")
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("the head does not add it", result.stderr)

    def test_no_lint_at_the_base_and_none_added_at_head_exits_2(self):
        # Security T-019 r2 Nit 5: the skip is for the pull request that vendors the lint, not for any ref without it.
        repo = Repo(self)
        repo.commit({"main.tf": good_text()})
        repo.commit({"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n"})
        result = repo.lint("--base-ref", "HEAD~1")
        self.assertEqual((result.returncode, result.stdout), (EXIT_ERROR, ""))
        self.assertIn("the head does not add it", result.stderr)
        self.assertEqual(len(result.stderr.strip().splitlines()), 1)

    def test_a_lint_run_from_a_copy_outside_the_repo_still_enforces_the_shrink_rule(self):
        # CI writes the base script to a temp dir and runs it from there; it must still find the base lint in the repo.
        repo = Repo(self)
        repo.commit({LINT_COPY: script_text(), "main.tf": good_text()})
        repo.commit({"main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n"})
        with tempfile.TemporaryDirectory() as outside:
            copy = os.path.join(outside, "alert-lint")
            write_tree(outside, {"alert-lint": script_text()})
            result = subprocess.run([sys.executable, copy, "--root", repo.path, "--base-ref", "HEAD~1"],
                                    capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertIn("only shrinks", result.stdout)
        self.assertNotIn("first vendoring", result.stderr)

    def test_the_allowlist_is_read_at_the_path_the_base_config_names(self):
        debt = "debt/list.txt"
        base = {"main.tf": severity_bad(), CONFIG: config_json(allowlist=debt), debt: entry("AS-1b") + "\n"}
        head = {"main.tf": both_bad(), debt: entry("AS-1b") + "\n" + entry("AS-2c") + "\n"}
        result = self.lint_commits(base, head)
        self.assertEqual(result.returncode, EXIT_FAILURES)
        self.assertEqual(len([line for line in result.stdout.splitlines() if "only shrinks" in line]), 1, result.stdout)
        self.assertIn(" AS-2c only shrinks", result.stdout)

    def extra_check_commits(self, head_allowlist, base_allowlist=None):
        finding = "main.tf:3 %s X-old base finding" % RESOURCE
        base = {
            "main.tf": good_text(), CONFIG: config_json(extra_checks=["check.sh"]),
            "check.sh": "#!/bin/sh\necho '%s'\nexit 1\n" % finding,
        }
        if base_allowlist:
            base[ALLOWLIST] = base_allowlist
        repo = Repo(self)
        repo.commit({LINT_COPY: script_text(), **base}, executable=("check.sh",))
        repo.git("rm", "-q", "--", "check.sh")  # removed at head, together with its config entry
        repo.commit({CONFIG: config_json(), ALLOWLIST: head_allowlist})
        return repo.lint("--base-ref", "HEAD~1")

    def test_a_new_entry_of_an_id_known_only_from_a_base_extra_check_fails_even_if_head_removed_the_check(self):
        result = self.extra_check_commits(entry("X-old", number=3) + "\n")
        self.assertEqual(result.returncode, EXIT_FAILURES, result.stderr)
        self.assertIn(" X-old only shrinks", result.stdout)

    def test_an_extra_check_entry_that_the_base_allowlist_has_passes(self):
        both = entry("X-old", number=3) + "\n"
        result = self.extra_check_commits(both, base_allowlist=both)
        self.assertEqual((result.returncode, result.stdout), (EXIT_OK, ""))

    def test_a_root_below_the_repo_top_still_finds_the_base_lint(self):
        sub = "terraform/"
        repo = Repo(self)
        repo.commit({LINT_COPY: script_text(), sub + "main.tf": good_text()})
        repo.commit({sub + "main.tf": severity_bad(), sub + ALLOWLIST: entry("AS-1b") + "\n"})
        result = repo.lint("--base-ref", "HEAD~1", root=os.path.join(repo.path, "terraform"))
        self.assertEqual(result.returncode, EXIT_FAILURES, result.stderr)
        self.assertIn("only shrinks", result.stdout)

    def test_without_a_base_ref_the_allowlist_may_grow(self):
        repo = Repo(self)
        repo.commit({LINT_COPY: script_text(), "main.tf": severity_bad(), ALLOWLIST: entry("AS-1b") + "\n"})
        self.assertEqual(repo.lint().returncode, EXIT_OK)


class ShrinkFunctionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_module()

    def key(self, check_id, resource="a.r", file="main.tf"):
        return ((file, resource, check_id), 1)

    def grown(self, head, base, known):
        return [key for key, _ in self.module.grown_entries(head, [key for key, _ in base], known)]

    def test_a_new_id_on_a_resource_with_no_base_entry_counts_as_new_and_passes(self):
        keys = self.module.checks_keys('CHECKS = {"GCP-1": "x"}\n')
        known = self.module.make_known(keys, [])
        self.assertEqual(self.grown([self.key("GCP-10")], [self.key("GCP-1", resource="other.r")], known), [])

    def test_an_id_only_named_in_a_comment_of_the_base_lint_is_not_known(self):
        keys = self.module.checks_keys('# GCP-1 is planned\nCHECKS = {"AS-1a": "x"}\n')
        self.assertEqual(keys, {"AS-1a"})
        self.assertFalse(self.module.make_known(keys, [])("GCP-1"))

    def test_a_base_lint_without_a_literal_checks_dict_raises(self):
        for source in ("x = 1\n", "CHECKS = dict()\n", "def broken(:\n"):
            with self.subTest(source=source):
                with self.assertRaises(self.module.LintError):
                    self.module.checks_keys(source)

    def test_an_id_in_a_base_extra_check_is_known_by_word_bounds(self):
        known = self.module.make_known(set(), ["echo X-demo found\n", "GCP-10 only\n"])
        self.assertTrue(known("X-demo"))
        self.assertTrue(known("GCP-10"))
        self.assertFalse(known("GCP-1"))
        self.assertFalse(known("X-dem"))

    def test_an_extra_check_removed_at_head_keeps_its_ids_known(self):
        # The base config decides which extra checks exist, so the texts come from the base ref, not from head.
        known = self.module.make_known(set(), ["X-demo\n"])
        self.assertEqual(self.grown([self.key("X-demo")], [], known), [self.key("X-demo")[0]])

    def test_renaming_a_check_id_together_with_its_entry_fails(self):
        known = self.module.make_known({"GCP-1"}, [])
        self.assertEqual(self.grown([self.key("GCP-1x")], [self.key("GCP-1")], known), [self.key("GCP-1x")[0]])

    def test_a_genuinely_new_id_on_a_resource_with_a_base_entry_fails(self):
        known = self.module.make_known({"GCP-1"}, [])
        self.assertEqual(self.grown([self.key("GCP-1"), self.key("AS-99")], [self.key("GCP-1")], known), [self.key("AS-99")[0]])

    def test_fewer_entries_and_equal_entries_pass(self):
        known = self.module.make_known({"GCP-1", "AS-1a"}, [])
        base = [self.key("GCP-1"), self.key("AS-1a")]
        self.assertEqual(self.grown(base[:1], base, known), [])
        self.assertEqual(self.grown(base, base, known), [])


if __name__ == "__main__":
    unittest.main()
