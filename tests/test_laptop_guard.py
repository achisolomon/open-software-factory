"""laptop_guard.py keeps factory work off a laptop marked SOFTWARE_FACTORY_REMOTE_ONLY."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HOOK = Path(__file__).resolve().parents[1] / "plugin" / "hooks" / "laptop_guard.py"


def run(payload, flag="1", arg=None):
    env = {k: v for k, v in os.environ.items() if k != "SOFTWARE_FACTORY_REMOTE_ONLY"}
    if flag is not None:
        env["SOFTWARE_FACTORY_REMOTE_ONLY"] = flag
    return subprocess.run([sys.executable, str(HOOK), *([arg] if arg else [])], input=json.dumps(payload),
                          capture_output=True, text=True, env=env)


class LaptopGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.project = Path(self.tmp.name) / "shop"
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("# Status\n")
        self.empty = Path(self.tmp.name) / "empty"
        self.empty.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, tool, tool_input, cwd=None, **kw):
        return run({"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.project)}, **kw)

    def test_blocks_factory_work(self):
        cases = [
            ("Agent", {"subagent_type": "software-factory:software-developer", "model": "sonnet"}),
            ("Task", {"subagent_type": "triage-classifier", "model": "haiku"}),
            ("Skill", {"skill": "software-factory:team-lead"}),
            ("Skill", {"skill": "software-factory:build", "args": "fix login"}),
            ("Skill", {"skill": "team-lead"}),
            ("Skill", {"skill": "review"}),
            ("Workflow", {"script": "export const meta = {}"}),
        ]
        for tool, tool_input in cases:
            result = self.call(tool, tool_input)
            self.assertEqual(result.returncode, 2, (tool, tool_input))
            self.assertIn('"factory shop"', result.stderr)
            self.assertIn("SOFTWARE_FACTORY_REMOTE_ONLY=0", result.stderr)

    def test_factory_agent_blocked_outside_project(self):
        result = self.call("Agent", {"subagent_type": "software-factory:team-lead"}, cwd=self.empty)
        self.assertEqual(result.returncode, 2)
        self.assertIn("the factory session for this repo", result.stderr)

    def test_typed_slash_command(self):
        for prompt in ("/software-factory:build fix login", "  /team-lead status", "/review"):
            result = run({"prompt": prompt, "cwd": str(self.project)}, arg="prompt")
            self.assertEqual(result.returncode, 2, prompt)
            self.assertIn('"factory shop"', result.stderr)
        for prompt, cwd in (("/review", self.empty), ("/software-factory:status", self.project),
                            ("fix the /build page", self.project), ("", self.project)):
            result = run({"prompt": prompt, "cwd": str(cwd)}, arg="prompt")
            self.assertEqual((result.returncode, result.stderr), (0, ""), prompt)
        self.assertEqual(run({"prompt": "/software-factory:build x", "cwd": str(self.project)}, flag="0",
                             arg="prompt").returncode, 0)

    def test_allows_light_or_foreign_work(self):
        cases = [
            ("Agent", {"subagent_type": "Explore", "model": "haiku"}, None),
            ("Agent", {"subagent_type": "other-plugin:software-developer"}, None),
            ("Agent", {"subagent_type": "software-factory:retro", "model": "sonnet"}, None),
            ("Skill", {"skill": "software-factory:status"}, None),
            ("Skill", {"skill": "software-factory:retro"}, None),
            ("Skill", {"skill": "review"}, self.empty),
            ("Skill", {"skill": "code-review"}, None),
            ("Workflow", {"script": "x"}, self.empty),
            ("Bash", {"command": "ls"}, None),
            ("Agent", "not a dict", None),
        ]
        for tool, tool_input, cwd in cases:
            result = self.call(tool, tool_input, cwd=cwd)
            self.assertEqual((result.returncode, result.stderr), (0, ""), (tool, tool_input))

    def test_off_unless_flag_on(self):
        for flag in (None, "", "0", "false", "off", "no"):
            result = self.call("Skill", {"skill": "software-factory:team-lead"}, flag=flag)
            self.assertEqual(result.returncode, 0, flag)
        for flag in ("1", "true", "YES", " on "):
            self.assertEqual(self.call("Skill", {"skill": "software-factory:team-lead"}, flag=flag).returncode, 2, flag)

    def test_session_start(self):
        out = json.loads(run({"source": "startup", "cwd": str(self.project)}, arg="start").stdout)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "SessionStart")
        self.assertIn('"factory shop"', out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(run({"source": "startup", "cwd": str(self.empty)}, arg="start").stdout, "")
        self.assertEqual(run({"source": "startup", "cwd": str(self.project)}, flag="0", arg="start").stdout, "")

    def test_bad_input_passes(self):
        env = {**os.environ, "SOFTWARE_FACTORY_REMOTE_ONLY": "1"}
        for raw in ("not json", "[]", "null"):
            result = subprocess.run([sys.executable, str(HOOK)], input=raw, capture_output=True, text=True, env=env)
            self.assertEqual((result.returncode, result.stderr), (0, ""), raw)


if __name__ == "__main__":
    unittest.main()
