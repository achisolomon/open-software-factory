"""The Stop hook blocks a final message that ends with a question the Team Lead should decide itself."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HOOK = Path(__file__).resolve().parents[1] / "plugin" / "hooks" / "question_guard.py"
BLOCKED_QUESTIONS = (
    "Do you approve deferring the zoom Major #1662 to a follow-up, so I can merge PR 1654 into dev now?",
    "Should I remove this session's 8 clean worktrees?",
    "Want me to message the #1159 session?",
    "I kept the worktrees until you decide on cleanup. Do you want them removed?",
)


class QuestionGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name)
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("# Status\n")
        self.transcript = self.project / "transcript.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def write_transcript(self, *texts):
        lines = [json.dumps({"type": "user", "message": {"role": "user", "content": "go"}})]
        lines += [json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": t}]}})
                  for t in texts]
        self.transcript.write_text("\n".join(lines) + "\n")

    def stop(self, *texts, cwd=None, transcript_path=None, **extra):
        if texts:
            self.write_transcript(*texts)
        payload = {"hook_event_name": "Stop", "cwd": cwd or str(self.project),
                   "transcript_path": transcript_path or str(self.transcript), **extra}
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True)

    def assertPasses(self, result):
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_blocks_the_real_untagged_questions(self):
        for question in BLOCKED_QUESTIONS:
            with self.subTest(question=question):
                result = self.stop("Status: PR is green.\n\n" + question)
                self.assertEqual(result.returncode, 0)
                decision = json.loads(result.stdout)
                self.assertEqual(decision["decision"], "block")
                self.assertIn("decisions.md", decision["reason"])
                self.assertIn("re-ask with the tag", decision["reason"])

    def test_reason_lists_every_accepted_tag_with_an_example(self):
        sys.path.insert(0, str(HOOK.parent))
        self.addCleanup(sys.path.remove, str(HOOK.parent))
        from ask_guard import OWNER_TAGS
        reason = json.loads(self.stop(BLOCKED_QUESTIONS[1]).stdout)["reason"]
        for tag in OWNER_TAGS:
            self.assertIn(tag, reason)
        self.assertIn("Example:", reason)
        self.assertNotIn("—", reason)

    def test_uses_the_last_assistant_message(self):
        self.assertPasses(self.stop("Want me to message the #1159 session?", "Done, merged."))

    def test_tagged_question_passes(self):
        self.assertPasses(self.stop("[prod] Promote release 2.1 to production now?"))

    def test_question_outside_the_final_paragraph_passes(self):
        self.assertPasses(self.stop("Should I remove the worktrees?\n\nI removed them and logged it."))

    def test_stop_hook_active_passes(self):
        self.assertPasses(self.stop("Should I remove the worktrees?", stop_hook_active=True))

    def test_subagent_passes(self):
        self.assertPasses(self.stop("Should I remove the worktrees?", agent_id="agent-1"))

    def test_non_factory_cwd_passes(self):
        with tempfile.TemporaryDirectory() as plain:
            self.assertPasses(self.stop("Should I remove the worktrees?", cwd=plain))

    def test_missing_transcript_passes(self):
        self.assertPasses(self.stop(transcript_path=str(self.project / "absent.jsonl")))

    def test_bad_transcript_passes(self):
        self.transcript.write_text("not json\n")
        self.assertPasses(self.stop())

    def write_entries(self, *entries):
        self.transcript.write_text("\n".join(json.dumps(e) for e in entries) + "\n")

    @staticmethod
    def said(text, **extra):
        return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}, **extra}

    def test_payload_message_wins_over_a_lagging_transcript(self):
        self.assertPasses(self.stop("Should I delete?", last_assistant_message="All done."))
        result = self.stop("All done.", last_assistant_message="Should I delete?")
        self.assertEqual(json.loads(result.stdout)["decision"], "block")

    def test_empty_payload_message_falls_back_to_the_transcript(self):
        result = self.stop("Should I delete?", last_assistant_message="  ")
        self.assertEqual(json.loads(result.stdout)["decision"], "block")

    def test_final_tool_use_only_message_passes(self):
        self.write_entries(self.said("Should I delete?"),
                           {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash"}]}})
        self.assertPasses(self.stop())

    def test_question_before_the_last_user_entry_passes(self):
        self.write_entries(self.said("Should I delete?"), {"type": "user", "message": {"content": "yes"}})
        self.assertPasses(self.stop())

    def test_sidechain_entries_are_skipped(self):
        self.write_entries(self.said("All done."), self.said("Should I delete?", isSidechain=True))
        self.assertPasses(self.stop())

    def test_closing_punctuation_after_the_question_mark_still_blocks(self):
        for text in ("Should I remove them (the clean ones?)", "**Should I remove them?**"):
            with self.subTest(text=text):
                self.assertEqual(json.loads(self.stop(text).stdout)["decision"], "block")

    def test_closed_code_block_ending_in_a_question_mark_passes(self):
        self.assertPasses(self.stop("Run this:\n\n```\nwhy is it red?\n```"))

    def test_hebrew_question_blocks_unless_tagged(self):
        self.assertEqual(json.loads(self.stop("למחוק את ה-worktrees?").stdout)["decision"], "block")
        self.assertPasses(self.stop("[prod] לקדם לפרודקשן?"))

    def test_question_mark_inside_a_url_passes(self):
        self.assertPasses(self.stop("See https://example.com/page?id=1 for the report."))

    def test_bad_payload_passes(self):
        result = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True)
        self.assertPasses(result)


if __name__ == "__main__":
    unittest.main()
