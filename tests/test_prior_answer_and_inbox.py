"""Prior-answer check in both question hooks, and the owner-inbox script."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PLUGIN = Path(__file__).resolve().parents[1] / "plugin"
sys.path.insert(0, str(PLUGIN / "hooks"))
ASK = PLUGIN / "hooks" / "ask_guard.py"
STOP = PLUGIN / "hooks" / "question_guard.py"
INBOX = PLUGIN / "scripts" / "owner-inbox"
DECISION = "- 2026-12-01 Which database engine for shop checkout storage? -> Postgres (by: owner)\n"
TAGGED = "[requirement] Should shop checkout storage use another database engine?"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "state"
        self.project = Path(tmp.name) / "shop"
        (self.project / "docs" / "factory").mkdir(parents=True)
        (self.project / "docs" / "factory" / "status.md").write_text("# Status\n")
        self.env = {**os.environ, "SOFTWARE_FACTORY_HOME": str(self.home)}

    def decisions(self, text=DECISION):
        (self.project / "docs" / "factory" / "decisions.md").write_text(text)

    def run_hook(self, hook, payload):
        payload = {"cwd": str(self.project), **payload}
        return subprocess.run([sys.executable, str(hook)], input=json.dumps(payload), capture_output=True,
                              text=True, env=self.env)

    def ask(self, text):
        q = {"question": text, "header": "Q", "options": [{"label": "a", "description": ""}]}
        return self.run_hook(ASK, {"tool_input": {"questions": [q]}, "session_id": "s1"})

    def inbox(self, *args, cwd=None):
        return subprocess.run([sys.executable, str(INBOX), *args], capture_output=True, text=True, env=self.env,
                              cwd=cwd or self.project)


class PriorAnswerTests(Base):
    def test_ask_denies_tagged_question_matching_a_decision_and_quotes_it(self):
        self.decisions()
        out = json.loads(self.ask(TAGGED).stdout)["hookSpecificOutput"]
        self.assertEqual(out["permissionDecision"], "deny")
        self.assertIn("decisions.md:1:", out["permissionDecisionReason"])
        self.assertIn("Postgres", out["permissionDecisionReason"])
        self.assertIn("Checked:", out["permissionDecisionReason"])

    def test_ask_passes_unrelated_question(self):
        self.decisions()
        self.assertEqual(self.ask("[gate] Merge the release branch today?").stdout, "")

    def test_ask_passes_when_question_says_checked(self):
        self.decisions()
        self.assertEqual(self.ask(TAGGED + " Checked: that line is about the old shop.").stdout, "")

    def test_ask_passes_without_decisions_file(self):
        self.assertEqual(self.ask(TAGGED).stdout, "")

    def test_same_task_id_plus_two_words_matches(self):
        self.decisions("- 2026-12-01 T-012 uses the sandbox runner (by: owner)\n")
        self.assertIn("deny", self.ask("[requirement] Should T-012 keep the sandbox runner?").stdout)
        self.assertEqual(self.ask("[requirement] Should T-013 keep the sandbox runner?").stdout, "")
        self.assertEqual(self.ask("[requirement] Should T-012 keep the sandbox?").stdout, "")

    def test_three_shared_words_are_not_enough(self):
        self.decisions("- 2026-12-01 Postgres engine chosen for checkout (by: owner)\n")
        self.assertEqual(self.ask("[requirement] Which database engine, Postgres checkout?").stdout, "")

    def test_four_shared_words_below_sixty_percent_coverage_do_not_match(self):
        self.decisions(DECISION)
        long_question = ("[requirement] Should shop checkout storage database engine support invoices, refunds, "
                         "shipping labels, warehouse picking and analytics exports?")
        self.assertEqual(self.ask(long_question).stdout, "")

    def test_suffixes_are_ignored_when_comparing(self):
        self.decisions("- 2026-12-01 Engine, database, checkout, storage chosen: Postgres (by: owner)\n")
        self.assertIn("deny", self.ask("[requirement] Engines? databases? checkouts? storages?").stdout)

    def test_prod_gate_cost_delete_questions_are_never_answered_by_a_record(self):
        self.decisions(DECISION)
        for tag in ("[prod]", "[gate]", "[cost]", "[delete]"):
            with self.subTest(tag=tag):
                self.assertEqual(self.ask(TAGGED.replace("[requirement]", tag)).stdout, "")
        self.assertEqual(self.run_hook(STOP, {"last_assistant_message": TAGGED.replace("[requirement]", "[prod]")}
                                       ).stdout, "")

    def test_untagged_and_contact_questions_can_match(self):
        self.decisions()
        self.assertIn("deny", self.ask(TAGGED.replace("[requirement] ", "")).stdout)
        self.assertIn("deny", self.ask(TAGGED.replace("[requirement]", "[contact]")).stdout)

    def test_checked_needs_a_word_boundary_and_may_sit_in_an_option(self):
        self.decisions()
        self.assertIn("deny", self.ask(TAGGED + " Rechecked: nothing").stdout)
        self.assertEqual(self.ask(TAGGED + " CHECKED: other shop").stdout, "")
        q = {"question": TAGGED, "header": "Q", "options": [{"label": "a", "description": "Checked: not it"}]}
        self.assertEqual(self.run_hook(ASK, {"tool_input": {"questions": [q]}}).stdout, "")

    def test_non_utf8_decisions_file_does_not_break_the_hook(self):
        (self.project / "docs" / "factory" / "decisions.md").write_bytes(b"\xff\xfe junk\n" + DECISION.encode())
        result = self.ask(TAGGED)
        self.assertEqual(result.stderr, "")
        self.assertIn("decisions.md:2:", json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"])

    def test_stop_hook_blocks_tagged_final_question_matching_a_decision(self):
        self.decisions()
        result = self.run_hook(STOP, {"last_assistant_message": "Status.\n\n" + TAGGED})
        self.assertIn("decisions.md:1:", json.loads(result.stdout)["reason"])

    def test_stop_hook_passes_checked_and_loop_and_no_record(self):
        self.decisions()
        self.assertEqual(self.run_hook(STOP, {"last_assistant_message": TAGGED + " Checked: other shop."}).stdout, "")
        self.assertEqual(self.run_hook(STOP, {"last_assistant_message": TAGGED, "stop_hook_active": True}).stdout, "")
        (self.project / "docs" / "factory" / "decisions.md").unlink()
        self.assertEqual(self.run_hook(STOP, {"last_assistant_message": TAGGED}).stdout, "")


class OwnerInboxTests(Base):
    def add(self, text="[gate] Merge?", project=None):
        result = self.inbox("add", "--project", str(project or self.project), "--tag", "[gate]", "--text", text,
                            "--session", "s1")
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def test_tagged_question_that_passes_is_filed_by_the_hook(self):
        self.ask("[gate] Merge the release branch today?")
        self.assertIn("Merge the release branch", self.inbox("list", "--all").stdout)

    def test_denied_question_is_not_filed(self):
        self.decisions()
        self.ask(TAGGED)
        self.assertIn("0 open", self.inbox("list", "--all").stdout)

    def test_list_groups_by_project_oldest_first_with_summary_line(self):
        other = Path(self.project.parent) / "blog"
        other.mkdir()
        first, second = self.add("first question", other), self.add("second question")
        lines = self.inbox("list", "--all").stdout.splitlines()
        self.assertEqual(lines[0], "Owner inbox: 2 open, oldest 0m")
        self.assertIn(str(other.resolve()), lines[1])
        self.assertTrue(lines[2].lstrip().startswith(first))
        self.assertTrue(lines[4].lstrip().startswith(second))

    def test_list_without_all_shows_only_current_project(self):
        other = Path(self.project.parent) / "blog"
        other.mkdir()
        self.add("shop question")
        self.add("blog question", other)
        out = self.inbox("list").stdout
        self.assertIn("shop question", out)
        self.assertNotIn("blog question", out)

    def test_answer_appends_to_decisions_and_closes_item(self):
        item = self.add("Which runner?")
        self.assertEqual(self.inbox("answer", item, "--text", "pytest").returncode, 0)
        record = (self.project / "docs" / "factory" / "decisions.md").read_text()
        self.assertRegex(record, r'^- \d{4}-\d{2}-\d{2} \[inbox %s\] Q: "Which runner\?" A: "pytest" \(by: owner\)\n$' % item)
        self.assertIn("0 open", self.inbox("list", "--all").stdout)

    def test_answer_escapes_double_quotes_and_deny_text_quotes_the_answer_part(self):
        item = self.add('Use "strict" mode? ' + "padding " * 30)
        self.inbox("answer", item, "--text", 'yes, "strict"')
        record = (self.project / "docs" / "factory" / "decisions.md").read_text()
        self.assertIn('Q: "Use \\"strict\\" mode?', record)
        self.assertIn('A: "yes, \\"strict\\""', record)
        import prior_answer
        reason = prior_answer.deny_reason((Path("decisions.md"), 1, record.strip()))
        self.assertIn('A: "yes, \\"strict\\""', reason)

    def test_answer_refuses_a_project_that_is_not_a_factory_folder(self):
        elsewhere = Path(self.project.parent) / "plain"
        elsewhere.mkdir()
        item = self.add("Which runner?", elsewhere)
        result = self.inbox("answer", item, "--text", "pytest")
        self.assertEqual(result.returncode, 2)
        self.assertFalse((elsewhere / "docs" / "factory" / "decisions.md").exists())
        gone = Path(self.project.parent) / "gone"
        gone.mkdir()
        item = self.add("Which linter?", gone)
        gone.rmdir()
        self.assertEqual(self.inbox("answer", item, "--text", "ruff").returncode, 2)

    def test_add_does_not_duplicate_an_open_item_with_the_same_text(self):
        first, second = self.add("Merge now?"), self.add("Merge  now?")
        self.assertEqual(first, second)
        self.assertIn("1 open", self.inbox("list", "--all").stdout)
        other = Path(self.project.parent) / "blog"
        other.mkdir()
        self.assertNotEqual(first, self.add("Merge now?", other))

    def test_hook_files_the_question_with_text_equals_form(self):
        self.ask("[requirement] --weird starts with dashes?")
        self.assertIn("--weird starts", self.inbox("list", "--all").stdout)

    def test_clear_removes_item_without_touching_decisions(self):
        item = self.add()
        self.assertEqual(self.inbox("clear", item).returncode, 0)
        self.assertIn("0 open", self.inbox("list", "--all").stdout)
        self.assertFalse((self.project / "docs" / "factory" / "decisions.md").exists())

    def test_unknown_id_fails(self):
        self.assertEqual(self.inbox("answer", "nope", "--text", "x").returncode, 1)
        self.assertEqual(self.inbox("clear", "nope").returncode, 1)


if __name__ == "__main__":
    unittest.main()
