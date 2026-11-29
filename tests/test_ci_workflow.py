"""The CI workflow must keep its safety rules (issue 21). Text checks, so no PyYAML needed."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")


class CiWorkflowTests(unittest.TestCase):
    def test_triggers_are_pull_request_push_main_and_dispatch(self):
        head = WORKFLOW.split("\npermissions:", 1)[0]
        for trigger in ("pull_request:", "push:", "branches: [main]", "workflow_dispatch:"):
            self.assertIn(trigger, head)

    def test_never_uses_pull_request_target(self):
        self.assertNotIn("pull_request_target", WORKFLOW)

    def test_token_is_read_only(self):
        self.assertRegex(WORKFLOW, r"(?m)^permissions:\n  contents: read\n")
        self.assertEqual(len(re.findall(r"(?m)^\s*permissions:", WORKFLOW)), 1)

    def test_checkout_keeps_no_credentials(self):
        self.assertIn("persist-credentials: false", WORKFLOW)

    def test_every_action_is_pinned_to_a_full_sha_with_a_version_comment(self):
        uses = re.findall(r"(?m)^\s*-?\s*uses:\s*(\S+)(.*)$", WORKFLOW)
        self.assertTrue(uses)
        for ref, rest in uses:
            self.assertRegex(ref, r"@[0-9a-f]{40}$", ref)
            self.assertRegex(rest, r"#\s*v\d", ref)

    def test_matrix_and_job_names_match_the_required_check_names(self):
        self.assertIn('python: ["3.9", "3.13"]', WORKFLOW)
        self.assertIn("name: test (${{ matrix.python }})", WORKFLOW)

    def test_skipped_tests_fail_the_job(self):
        self.assertIn('grep -q "skipped="', WORKFLOW)

    def test_requirements_are_pinned(self):
        lines = (ROOT / "tests" / "requirements-ci.txt").read_text(encoding="utf-8").split()
        self.assertTrue(lines)
        for line in lines:
            self.assertRegex(line, r"^[A-Za-z0-9_.-]+==\d")


if __name__ == "__main__":
    unittest.main()
