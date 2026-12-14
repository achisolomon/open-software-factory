"""The AskUserQuestion hook denies small choices the Team Lead should decide itself."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock


HOOK = Path(__file__).resolve().parents[1] / "plugin" / "hooks" / "ask_guard.py"


def question(text="Which test runner?", header="Runner", options=(("pytest (Recommended)", "Fast"), ("unittest", "Stdlib"))):
    return {"question": text, "header": header,
            "options": [{"label": label, "description": desc} for label, desc in options]}


class AskGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)
        # A tagged question that passes is filed in the owner inbox; keep that out of the real state folder.
        patch = unittest.mock.patch.dict("os.environ", {"SOFTWARE_FACTORY_HOME": str(self.project / "state")})
        patch.start()
        self.addCleanup(patch.stop)
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("# Status\n")

    def tearDown(self):
        self.tmp.cleanup()

    def ask(self, *questions, cwd=None, **extra):
        payload = {"tool_name": "AskUserQuestion", "tool_input": {"questions": list(questions)},
                   "cwd": cwd or str(self.project), **extra}
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True)

    def assertPasses(self, result):
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_denies_untagged_recommended_question_naming_header(self):
        result = self.ask(question())
        self.assertEqual(result.returncode, 0)
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        reason = decision["permissionDecisionReason"]
        self.assertIn("Runner", reason)
        self.assertIn("If this touches a requirement, prod, a gate, cost, contact or deletion, re-ask with the tag instead.", reason)
        self.assertIn("decisions.md", reason)
        self.assertIn("next status", reason)

    def test_reason_lists_every_accepted_tag_with_an_example(self):
        sys.path.insert(0, str(HOOK.parent))
        self.addCleanup(sys.path.remove, str(HOOK.parent))
        from ask_guard import OWNER_TAGS
        reason = json.loads(self.ask(question()).stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        for tag in OWNER_TAGS:
            self.assertIn(tag, reason)
        self.assertIn("Example:", reason)
        self.assertNotIn("—", reason)

    def test_empty_agent_id_is_main_session(self):
        self.assertIn("deny", self.ask(question(), agent_id="").stdout)

    def test_reason_names_the_triggering_question_only(self):
        tagged = question("[prod] Ship it?", header="Tagged")
        result = self.ask(tagged, question(header="Second"))
        self.assertIn("Second", result.stdout)
        self.assertNotIn("Tagged", result.stdout)

    def test_tagged_questions_pass(self):
        for tag in ("[requirement]", "[prod]", "[gate]", "[cost]", "[contact]", "[delete]"):
            self.assertPasses(self.ask(question(f"{tag} Which runner?")))

    def test_question_without_recommended_option_passes(self):
        self.assertPasses(self.ask(question(options=(("pytest", ""), ("unittest", "")))))

    def test_non_factory_folder_passes(self):
        with tempfile.TemporaryDirectory() as plain:
            self.assertPasses(self.ask(question(), cwd=plain))

    def test_subagent_payload_passes(self):
        self.assertPasses(self.ask(question(), agent_id="a1", agent_type="software-factory:software-developer"))

    def test_team_lead_subagent_passes(self):
        self.assertPasses(self.ask(question(), agent_id="a2", agent_type="software-factory:team-lead"))

    def test_malformed_input_passes(self):
        for raw in ("not json", "null", "[1]", '{"tool_input": [1]}', '{"tool_input": {"questions": "x"}}',
                    '{"tool_input": {"questions": [1, {"options": 5}]}}'):
            result = subprocess.run([sys.executable, str(HOOK)], input=raw, capture_output=True, text=True)
            self.assertPasses(result)

    def test_owner_word_questions_pass(self):
        gate = question("Approve Gate 2?", "Gate 2", (("Approve (Recommended)", ""), ("Reject", "")))
        delete = question("Delete the old bucket?", "Bucket", (("Yes (Recommended)", ""), ("No", "")))
        spend = question("Spend $40/month on X?", "Budget", (("Yes (Recommended)", ""), ("No", "")))
        for q in (gate, delete, spend):
            self.assertPasses(self.ask(q))

    def test_owner_word_only_in_option_description_passes(self):
        self.assertPasses(self.ask(question(options=(("pytest (Recommended)", "Needs a release first"), ("unittest", "")))))

    def test_owner_word_with_simple_endings_passes(self):
        for text in ("Which secrets file?", "Which costs apply?", "Is it deployed?", "Which merges first?",
                     "Was it released?", "Is it deleting rows?", "Is it sending mail?"):
            self.assertPasses(self.ask(question(text)))

    def test_owner_word_inside_a_longer_word_with_other_ending_is_denied(self):
        for text in ("Which payload format?", "Which sender name?", "Which dropdown style?"):
            self.assertIn("deny", self.ask(question(text)).stdout, text)

    def test_tag_is_case_insensitive_and_ignores_padding(self):
        for text in ("[PROD] Which runner?", "  [prod] Which runner?", "**[prod]** Which runner?",
                     '"[gate]" Which runner?', "_[cost]_ Which runner?"):
            self.assertPasses(self.ask(question(text)))

    def test_long_header_is_truncated_in_reason(self):
        result = self.ask(question(header="H" * 200))
        reason = json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertIn("H" * 80, reason)
        self.assertNotIn("H" * 81, reason)

    def test_deeply_nested_json_passes(self):
        raw = "[" * 100000 + "]" * 100000
        self.assertPasses(subprocess.run([sys.executable, str(HOOK)], input=raw, capture_output=True, text=True))

    def test_owner_word_inside_a_longer_word_does_not_count(self):
        self.assertIn("deny", self.ask(question("Which approvals style?", "Style")).stdout)


if __name__ == "__main__":
    unittest.main()
