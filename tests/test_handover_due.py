"""The handover_due hook tells a main session to write its handover once, at about 20% context."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HOOK = Path(__file__).resolve().parents[1] / "plugin" / "hooks" / "handover_due.py"
TEMPLATE = Path(__file__).resolve().parents[1] / "plugin" / "reference" / "handover-template.md"


def assistant(input_tokens, cache_read=0, cache_create=0, **extra):
    return {"type": "assistant", "message": {"usage": {
        "input_tokens": input_tokens, "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_create, "output_tokens": 5}}, **extra}


class HandoverDueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name).resolve()
        self.project = root / "shop"
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("# Status\n")
        self.state = root / "state"
        self.transcript = root / "t.jsonl"

    def tearDown(self):
        self.tmp.cleanup()

    def run_hook(self, entries, session_id="s1", threshold=None, **extra):
        self.transcript.write_text("\n".join(json.dumps(e) for e in entries) + "\n")
        payload = {"hook_event_name": "UserPromptSubmit", "session_id": session_id, "cwd": str(self.project),
                   "transcript_path": str(self.transcript), **extra}
        env = {**os.environ, "SOFTWARE_FACTORY_HOME": str(self.state)}
        env.pop("SOFTWARE_FACTORY_HANDOVER_TOKENS", None)
        if threshold is not None:
            env["SOFTWARE_FACTORY_HANDOVER_TOKENS"] = str(threshold)
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True,
                              text=True, env=env)

    def test_fires_at_threshold_summing_all_three_token_counts(self):
        result = self.run_hook([assistant(10, cache_read=150_000, cache_create=50_000)])
        context = json.loads(result.stdout)["hookSpecificOutput"]
        self.assertEqual(context["hookEventName"], "UserPromptSubmit")
        self.assertIn("handover written: <path>", context["additionalContext"])
        self.assertIn("docs/factory/handovers/", context["additionalContext"])
        self.assertIn(str(TEMPLATE), context["additionalContext"])
        self.assertEqual(result.stderr, "")

    def test_silent_below_threshold(self):
        self.assertEqual(self.run_hook([assistant(100_000)]).stdout, "")

    def test_env_threshold_overrides_default(self):
        self.assertIn("additionalContext", self.run_hook([assistant(1_000)], threshold=500).stdout)
        self.assertEqual(self.run_hook([assistant(1_000)], session_id="s2", threshold=5_000).stdout, "")

    def test_uses_last_assistant_entry_not_the_biggest(self):
        self.assertEqual(self.run_hook([assistant(900_000), assistant(1_000)]).stdout, "")

    def test_fires_once_per_session_but_again_for_a_new_one(self):
        big = [assistant(300_000)]
        self.assertIn("additionalContext", self.run_hook(big).stdout)
        self.assertEqual(self.run_hook(big).stdout, "")
        self.assertIn("additionalContext", self.run_hook(big, session_id="other").stdout)

    def test_subagent_payload_is_ignored(self):
        self.assertEqual(self.run_hook([assistant(300_000)], agent_id="a1").stdout, "")

    def test_sidechain_entries_are_skipped(self):
        self.assertEqual(self.run_hook([assistant(1_000), assistant(300_000, isSidechain=True)]).stdout, "")

    def test_non_factory_project_is_ignored(self):
        outside = Path(self.tmp.name) / "plain"
        outside.mkdir()
        self.assertEqual(self.run_hook([assistant(300_000)], cwd=str(outside)).stdout, "")

    def test_fails_open_on_missing_transcript_and_bad_json(self):
        self.assertEqual(self.run_hook([assistant(300_000)], transcript_path="/nonexistent/x.jsonl").stdout, "")
        result = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    def test_reads_a_large_transcript_from_the_end(self):
        filler = [{"type": "user", "message": "x" * 1000}] * 2000
        self.assertIn("additionalContext", self.run_hook(filler + [assistant(300_000)]).stdout)

    def test_widens_the_tail_when_a_long_tool_result_hides_the_last_assistant_entry(self):
        filler = [{"type": "user", "message": "x" * 1000}] * 1000  # about 1 MB after the entry, more than 512 KB
        self.assertIn("additionalContext", self.run_hook([assistant(300_000)] + filler).stdout)

    def test_marker_filename_cannot_escape_the_marker_folder(self):
        self.assertIn("additionalContext", self.run_hook([assistant(300_000)], session_id="../x").stdout)
        self.assertTrue((self.state / "handover-due" / "x").is_file())
        self.assertFalse((self.state / "x").exists())

    def test_template_has_every_required_section(self):
        text = TEMPLATE.read_text()
        for heading in ("Goal issue", "Done", "Next step", "Worktrees to take over",
                        "Resources the next session may clear", "Owner questions open"):
            self.assertIn(f"## {heading}", text)
        self.assertNotIn("—", text)


if __name__ == "__main__":
    unittest.main()
