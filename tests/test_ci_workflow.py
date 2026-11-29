"""The CI workflow must keep its safety rules (issue 21). The workflow is parsed as YAML."""

import re
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:  # CI installs PyYAML from tests/requirements-ci.txt
    yaml = None

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
SHA_REF = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")


def load():
    return yaml.safe_load(CI.read_text(encoding="utf-8"))


def steps(doc):
    return doc["jobs"]["test"]["steps"]


@unittest.skipUnless(yaml, "needs PyYAML")
class CiWorkflowTests(unittest.TestCase):
    def test_triggers_are_exactly_pull_request_push_main_and_dispatch(self):
        doc = load()
        triggers = doc.get("on", doc.get(True))  # YAML 1.1 reads a bare `on` as True
        self.assertEqual(set(triggers), {"pull_request", "push", "workflow_dispatch"})
        self.assertEqual(triggers["push"], {"branches": ["main"]})

    def test_no_workflow_uses_a_privileged_trigger(self):
        for path in sorted(WORKFLOWS.glob("*.y*ml")):
            text = path.read_text(encoding="utf-8")
            for banned in ("pull_request_target", "workflow_run"):
                self.assertNotIn(banned, text, path.name)

    def test_token_is_read_only_at_top_level_and_no_job_widens_it(self):
        doc = load()
        self.assertEqual(doc["permissions"], {"contents": "read"})
        for name, job in doc["jobs"].items():
            self.assertNotIn("permissions", job, name)

    def test_checkout_step_keeps_no_credentials(self):
        checkouts = [s for s in steps(load()) if s.get("uses", "").startswith("actions/checkout@")]
        self.assertEqual(len(checkouts), 1)
        self.assertIs(checkouts[0]["with"]["persist-credentials"], False)

    def test_every_action_is_pinned_to_a_full_sha(self):
        uses = [s["uses"] for s in steps(load()) if "uses" in s]
        self.assertTrue(uses)
        for ref in uses:
            self.assertRegex(ref, SHA_REF)
        # the version comment is a text-only check (YAML drops comments)
        for line in CI.read_text(encoding="utf-8").splitlines():
            if "uses:" in line:
                self.assertRegex(line, r"#\s*v\d")

    def test_runner_is_pinned_so_python_3_9_exists(self):
        self.assertEqual(load()["jobs"]["test"]["runs-on"], "ubuntu-24.04")

    def test_matrix_and_name_give_the_required_check_names(self):
        job = load()["jobs"]["test"]
        self.assertEqual(job["strategy"]["matrix"]["python"], ["3.9", "3.13"])
        self.assertIs(job["strategy"]["fail-fast"], False)
        self.assertEqual(job["name"], "test (${{ matrix.python }})")

    def test_job_has_a_timeout(self):
        self.assertIsInstance(load()["jobs"]["test"]["timeout-minutes"], int)

    def test_new_pushes_cancel_older_runs_of_the_same_ref_only(self):
        concurrency = load()["concurrency"]
        self.assertIs(concurrency["cancel-in-progress"], True)
        self.assertIn("github.ref", concurrency["group"])  # a PR run must not cancel a main run

    def test_multi_line_steps_run_under_bash(self):
        for step in steps(load()):
            if "run" in step and "\n" in step["run"].strip():
                self.assertEqual(step.get("shell"), "bash", step.get("name"))

    def test_the_test_step_runs_discover_and_rejects_skips(self):
        run = next(s["run"] for s in steps(load()) if "unittest discover -s tests" in s.get("run", ""))
        self.assertIn("python3 -m unittest discover -s tests", run)
        self.assertIn('!= "OK"', run)
        self.assertIn("Ran 0 tests", run)

    def test_requirements_are_pinned(self):
        lines = (ROOT / "tests" / "requirements-ci.txt").read_text(encoding="utf-8").split()
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r"^[A-Za-z0-9_.-]+==\d")


if __name__ == "__main__":
    unittest.main()
