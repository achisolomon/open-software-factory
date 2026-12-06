"""RT-009: the KPI group table, the scalar of each KPI, and the read-only `retro-check kpis` command."""
import collections
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "plugin" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import kpi_store  # noqa: E402
import retro_kpi  # noqa: E402


def empty_scan_scorecard():
    """The scorecard keys a real scan of an empty project produces."""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, CLAUDE_PROJECTS_DIR=tmp, SOFTWARE_FACTORY_HOME=tmp, CLAUDE_USER_SETTINGS=f"{tmp}/s.json")
        project = Path(tmp) / "p"
        project.mkdir()
        run = subprocess.run([sys.executable, str(SCRIPTS / "retro-scan"), "--project", str(project), "--no-github"],
                             capture_output=True, text=True, env=env, timeout=120)
        return json.loads(run.stdout)["scorecard"]


class GroupTableTests(unittest.TestCase):
    def test_every_scorecard_key_is_in_exactly_one_group_or_in_the_supporting_list(self):
        placed = collections.Counter(retro_kpi.group_keys() + list(retro_kpi.SUPPORTING))
        self.assertEqual({k for k, n in placed.items() if n > 1}, set(), "a key sits in two places")
        self.assertEqual(set(empty_scan_scorecard()) - set(placed), set(), "a scorecard key is in no group")

    def test_groups_have_the_owner_names_in_the_owner_order(self):
        self.assertEqual([t for _g, t, _k in retro_kpi.KPI_GROUPS], ["Attention", "Quality", "Cost", "Speed"])

    def test_the_kpis_command_prints_the_table_and_the_supporting_keys(self):
        run = subprocess.run([sys.executable, str(SCRIPTS / "retro-check"), "kpis"], capture_output=True, text=True,
                             timeout=60)
        out = json.loads(run.stdout)
        self.assertEqual(run.returncode, 0)
        self.assertEqual([g["title"] for g in out["groups"]], ["Attention", "Quality", "Cost", "Speed"])
        self.assertEqual(out["supporting"], list(retro_kpi.SUPPORTING))
        self.assertEqual(out["supporting_labels"], retro_kpi.SUPPORTING_LABELS)


class ScalarTests(unittest.TestCase):
    def test_dict_values_reduce_to_one_number_and_a_missing_value_keeps_its_reason(self):
        card = {"tokens_per_pr": {"value": {"input": 1, "output": 2}}, "time_to_done_h": {"value": {"median": 5.0, "n": 1}},
                "majors_first_review": {"value": {"per_review": 1.5}}, "defects_per_pr": {"value": None, "why": "no mistakes.md"}}
        groups, whys = retro_kpi.groups_of({"scorecard": card})
        self.assertEqual(groups["cost"]["tokens_per_pr"], 3)
        self.assertEqual(groups["speed"]["time_to_done_h"], 5.0)
        self.assertEqual(groups["quality"]["majors_first_review"], 1.5)
        self.assertIsNone(groups["quality"]["defects_per_pr"])
        self.assertEqual(whys["defects_per_pr"], "no mistakes.md")

    def test_a_zero_is_kept_and_an_old_row_without_the_new_keys_falls_back_to_its_headline(self):
        groups, whys = retro_kpi.groups_of({"scorecard": {"questions": {"value": 0}},
                                            "headline": {"ask_hits": 4, "corrections": 2}})
        self.assertEqual(groups["attention"]["questions"], 0)
        self.assertEqual(groups["attention"]["approval_prompts"], 4)
        self.assertEqual(groups["quality"]["corrections"], 2)
        self.assertEqual(whys["interventions"], "not measured")


USAGE = {"input": 100, "cache_read": 5000, "cache_write": 50, "output": 20}


def load_retro_scan():
    loader = importlib.machinery.SourceFileLoader("retro_scan_for_kpi", str(SCRIPTS / "retro-scan"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class TokensWithoutCacheReadsTests(unittest.TestCase):
    def test_tokens_per_pr_leaves_out_cache_reads_and_the_old_sum_is_a_labelled_extra(self):
        card = {"tokens_per_pr": {"value": USAGE}}
        groups, _whys = retro_kpi.groups_of({"scorecard": card})
        self.assertEqual(groups["cost"]["tokens_per_pr"], 170)
        self.assertEqual(retro_kpi.scalar("tokens_per_pr_with_cache_reads", card["tokens_per_pr"])[0], 5170)
        self.assertEqual(dict((k, l) for g in retro_kpi.groups_table() for k, l in
                              ((x["key"], x["label"]) for x in g["kpis"]))["tokens_per_pr"],
                         "Tokens per PR (no cache reads)")
        self.assertEqual(retro_kpi.SUPPORTING_LABELS["tokens_per_pr_with_cache_reads"],
                         "Tokens per PR, cache reads included")

    def test_the_stored_record_keeps_the_old_sum_in_supporting(self):
        record = kpi_store.make_record({"project": "/p/acme-notes", "scorecard": {"tokens_per_pr": {"value": USAGE}},
                                        "since": "2026-12-05T00:00:00+00:00", "until": "2026-12-06T00:00:00+00:00"}, "daily")
        self.assertEqual(record["groups"]["cost"]["tokens_per_pr"], 170)
        self.assertEqual(record["supporting"]["tokens_per_pr_with_cache_reads"], 5170)

    def test_the_scan_writes_exactly_the_usage_keys_this_fixture_uses(self):
        self.assertEqual(set(load_retro_scan().USAGE_FIELDS), set(USAGE))

    def test_a_row_made_before_the_change_reads_as_not_measured_with_a_reason(self):
        old = {"groups": {"cost": {"tokens_per_pr": 5170}}, "supporting": {}, "whys": {}}
        groups, whys = retro_kpi.row_pair(old)
        self.assertIsNone(groups["cost"]["tokens_per_pr"])
        self.assertEqual(whys["tokens_per_pr"], retro_kpi.LEGACY_TOKENS_WHY)
        self.assertEqual(old["groups"]["cost"]["tokens_per_pr"], 5170)

    def test_a_row_made_after_the_change_keeps_its_tokens(self):
        new = {"groups": {"cost": {"tokens_per_pr": 170}}, "supporting": {"tokens_per_pr_with_cache_reads": 5170}}
        self.assertEqual(retro_kpi.row_pair(new)[0]["cost"]["tokens_per_pr"], 170)


if __name__ == "__main__":
    unittest.main()
