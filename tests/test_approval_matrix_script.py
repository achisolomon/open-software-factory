"""Unit test for scripts/approval-matrix with a fake settings file (T-ISSUE-2)."""

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "approval-matrix"


def load():
    loader = importlib.machinery.SourceFileLoader("approval_matrix", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("approval_matrix", loader))
    loader.exec_module(module)
    return module


class ApprovalMatrixScriptTests(unittest.TestCase):
    def run_script(self, settings):
        module = load()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps(settings))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = module.main(["--settings", str(path)])
        return code, out.getvalue()

    def test_ask_and_deny_rules_are_named_and_secrets_are_not_printed(self):
        code, out = self.run_script({
            "env": {"TOKEN": "s3cret-value"},
            "permissions": {"allow": ["Bash(gh *)", "Bash(git *)", "Bash(terraform *)"],
                            "ask": ["Bash(gh issue close *)"], "deny": ["Bash(git push origin --delete *)"]}})
        self.assertEqual(code, 1)
        self.assertIn("issue-close-comment: ask rule Bash(gh issue close *)", out)
        self.assertIn("push-delete-feature: deny rule Bash(git push origin --delete *)", out)
        self.assertNotIn("issue-create:", out)
        self.assertNotIn("s3cret-value", out)

    def test_no_allow_rule_for_an_excluded_command_is_not_allowed(self):
        code, out = self.run_script({"sandbox": {"enabled": True, "excludedCommands": ["gh", "git push"]},
                                     "permissions": {"allow": ["Bash(terraform *)"]}})
        self.assertEqual(code, 1)
        self.assertIn("issue-create: not allowed", out)
        self.assertIn("push-feature: not allowed", out)
        self.assertNotIn("terraform-apply-dev:", out)

    def test_full_allow_is_clean(self):
        code, out = self.run_script({"permissions": {"allow": ["Bash"]}})
        self.assertEqual(code, 0)
        self.assertIn("0 of ", out)


if __name__ == "__main__":
    unittest.main()
