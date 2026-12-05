"""RT-010: the Gmail send guard hook. It does nothing without the marker, and in a marked run it allows only the
prepared digest mail. No mail is sent: the hook only reads files and prints a decision."""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

HOOKS = Path(__file__).resolve().parents[1] / "plugin" / "hooks"
RUN_ID = "0123456789abcdef0123456789abcdef"
SEND = "mcp__claude_ai_Gmail__send_message"
OWNER = ["one@example.com", "two@example.com"]
MAIL = {"to": OWNER, "subject": "Retro digest 2026-12-04", "body": "plain text\nline two", "htmlBody": "<p>html</p>"}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def load():
    sys.path.insert(0, str(HOOKS))
    spec = importlib.util.spec_from_file_location("gmail_send_guard_under_test", HOOKS / "gmail_send_guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class GuardTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.approvals = self.state / "approvals"
        self.approvals.mkdir(mode=0o700)
        self.write("email.json", {"enabled": True, "to": OWNER})
        self.write(f"digest-send-{RUN_ID}.json", {f: sha(MAIL[f]) for f in ("subject", "body", "htmlBody")})
        self.guard = load()

    def write(self, name, data):
        (self.approvals / name).write_text(json.dumps(data))
        (self.approvals / name).chmod(0o600)

    def run_hook(self, payload, marker=RUN_ID):
        env = {"SOFTWARE_FACTORY_HOME": str(self.state)}
        if marker is not None:
            env[self.guard.MARKER_ENV] = marker
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                contextlib.redirect_stdout(out):
            if marker is None:
                os.environ.pop(self.guard.MARKER_ENV, None)  # an outer run of this suite may have set it
            self.assertEqual(self.guard.main(), 0)
        return json.loads(out.getvalue()) if out.getvalue() else None

    def pre(self, tool_name=SEND, **changes):
        return {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": dict(MAIL, **changes)}

    def decision(self, output):
        return output["hookSpecificOutput"]["permissionDecision"]

    def verdict_lines(self):
        return (self.approvals / f"digest-send-{RUN_ID}.verdict").read_text().splitlines()


class MarkedRunTests(GuardTestCase):
    def test_the_prepared_mail_is_allowed_and_the_answer_is_noted(self):
        self.assertEqual(self.decision(self.run_hook(self.pre())), "allow")
        self.assertEqual(self.verdict_lines(), ["allowed"])
        self.assertEqual((self.approvals / f"digest-send-{RUN_ID}.verdict").stat().st_mode & 0o777, 0o600)

    def test_a_joined_recipient_entry_is_compared_as_its_split_set(self):
        self.assertEqual(self.decision(self.run_hook(self.pre(to=["one@example.com; two@example.com"]))), "allow")

    def test_a_wrong_recipient_is_denied(self):
        output = self.run_hook(self.pre(to=["one@example.com", "other@example.com"]))
        self.assertEqual(self.decision(output), "deny")
        self.assertEqual(self.verdict_lines(), ["denied: the recipients are not the owner's list"])

    def test_an_extra_recipient_is_denied(self):
        self.assertEqual(self.decision(self.run_hook(self.pre(to=[*OWNER, "extra@example.com"]))), "deny")

    def test_a_missing_recipient_and_a_string_instead_of_a_list_are_denied(self):
        self.assertEqual(self.decision(self.run_hook(self.pre(to=["one@example.com"]))), "deny")
        self.assertEqual(self.decision(self.run_hook(self.pre(to="one@example.com, two@example.com"))), "deny")

    def test_cc_bcc_attachments_and_a_draft_id_are_denied(self):
        for extra in ({"cc": ["x@example.com"]}, {"bcc": ["x@example.com"]}, {"attachments": [{"content": "AA=="}]},
                      {"draftId": "d1"}, {"replyThreadId": "t1"}):
            with self.subTest(extra=extra):
                payload = self.pre()
                payload["tool_input"].update(extra)
                self.assertEqual(self.decision(self.run_hook(payload)), "deny")
                (self.approvals / f"digest-send-{RUN_ID}.verdict").unlink()

    def test_a_changed_subject_is_denied(self):
        output = self.run_hook(self.pre(subject="Retro digest 2026-12-04 (edited)"))
        self.assertEqual(self.decision(output), "deny")
        self.assertEqual(self.verdict_lines(), ["denied: subject is not the prepared digest"])

    def test_a_changed_body_is_denied_by_one_character(self):
        output = self.run_hook(self.pre(body="plain text\nline twp"))
        self.assertEqual(self.decision(output), "deny")
        self.assertEqual(self.verdict_lines(), ["denied: body is not the prepared digest"])

    def test_a_changed_or_added_html_body_is_denied(self):
        self.assertEqual(self.decision(self.run_hook(self.pre(htmlBody="<p>html</p><a>x</a>"))), "deny")

    def test_a_missing_body_is_denied(self):
        payload = self.pre()
        del payload["tool_input"]["body"]
        self.assertEqual(self.decision(self.run_hook(payload)), "deny")

    def test_any_other_gmail_tool_is_denied(self):
        for name in ("create_draft", "forward", "reply", "trash_message", "get_message"):
            with self.subTest(name=name):
                output = self.run_hook(self.pre(tool_name=f"mcp__claude_ai_Gmail__{name}"))
                self.assertEqual(self.decision(output), "deny")
                (self.approvals / f"digest-send-{RUN_ID}.verdict").unlink()

    def test_a_tool_outside_gmail_is_denied_and_leaves_no_answer_behind(self):
        for name in ("mcp__claude_ai_Google_Calendar__create_event", "Glob", "Agent"):
            with self.subTest(name=name):
                self.assertEqual(self.decision(self.run_hook(self.pre(tool_name=name))), "deny")
                self.assertFalse((self.approvals / f"digest-send-{RUN_ID}.verdict").exists())
        self.assertEqual(self.decision(self.run_hook(self.pre())), "allow")

    def test_tool_search_is_left_to_the_normal_flow_so_the_deferred_send_schema_can_load(self):
        self.assertIsNone(self.run_hook(self.pre(tool_name="ToolSearch")))
        self.assertFalse((self.approvals / f"digest-send-{RUN_ID}.verdict").exists())

    def test_of_two_parallel_sends_that_both_passed_the_first_look_only_one_is_allowed(self):
        with mock.patch.object(self.guard, "already_answered", return_value=False):
            first = self.run_hook(self.pre())
            second = self.run_hook(self.pre())
        self.assertEqual([self.decision(first), self.decision(second)], ["allow", "deny"])
        self.assertEqual(self.verdict_lines(), ["allowed", "denied: one mail per run"])

    def test_a_second_send_in_the_same_run_is_denied_and_the_first_answer_stays_first(self):
        self.assertEqual(self.decision(self.run_hook(self.pre())), "allow")
        self.assertEqual(self.decision(self.run_hook(self.pre())), "deny")
        self.assertEqual(self.verdict_lines(), ["allowed", "denied: one mail per run"])

    def test_the_owner_list_is_read_from_the_email_file_not_from_the_prepared_file(self):
        self.write("email.json", {"enabled": True, "to": ["changed@example.com"]})
        self.assertEqual(self.decision(self.run_hook(self.pre())), "deny")

    def test_a_missing_loose_or_linked_email_file_denies(self):
        email = self.approvals / "email.json"
        email.chmod(0o666)
        self.assertEqual(self.decision(self.run_hook(self.pre())), "deny")
        email.unlink()
        self.assertEqual(self.decision(self.run_hook(self.pre())), "deny")

    def test_a_missing_prepared_file_denies(self):
        (self.approvals / f"digest-send-{RUN_ID}.json").unlink()
        self.assertEqual(self.decision(self.run_hook(self.pre())), "deny")

    def test_a_marker_that_is_not_a_plain_run_id_denies_and_writes_nothing(self):
        output = self.run_hook(self.pre(), marker="../../x")
        self.assertEqual(self.decision(output), "deny")
        self.assertEqual(sorted(p.name for p in self.approvals.iterdir()), ["digest-send-" + RUN_ID + ".json", "email.json"])

    def test_a_payload_that_is_not_json_denies(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"SOFTWARE_FACTORY_HOME": str(self.state), self.guard.MARKER_ENV: RUN_ID}), \
                mock.patch.object(sys, "stdin", io.StringIO("not json")), contextlib.redirect_stdout(out):
            self.guard.main()
        self.assertEqual(json.loads(out.getvalue())["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_the_result_of_the_send_is_noted_after_an_allow(self):
        self.run_hook(self.pre())
        self.run_hook({"hook_event_name": "PostToolUse", "tool_name": SEND, "tool_input": MAIL})
        self.assertEqual(self.verdict_lines(), ["allowed", "sent"])

    def test_a_failed_send_is_noted(self):
        self.run_hook(self.pre())
        self.run_hook({"hook_event_name": "PostToolUseFailure", "tool_name": SEND, "tool_input": MAIL})
        self.assertEqual(self.verdict_lines(), ["allowed", "send-failed"])

    def test_a_result_with_no_earlier_answer_is_not_noted(self):
        self.run_hook({"hook_event_name": "PostToolUse", "tool_name": SEND, "tool_input": MAIL})
        self.assertFalse((self.approvals / f"digest-send-{RUN_ID}.verdict").exists())


class UnmarkedSessionTests(GuardTestCase):
    def test_without_the_marker_the_hook_prints_nothing_and_writes_nothing(self):
        for payload in (self.pre(), self.pre(to=["anyone@example.com"]), self.pre(tool_name="mcp__claude_ai_Gmail__forward")):
            with self.subTest(tool=payload["tool_name"]):
                self.assertIsNone(self.run_hook(payload, marker=None))
        self.assertEqual(sorted(p.name for p in self.approvals.iterdir()), ["digest-send-" + RUN_ID + ".json", "email.json"])

    def test_an_empty_marker_counts_as_no_marker(self):
        self.assertIsNone(self.run_hook(self.pre(to=["anyone@example.com"]), marker=""))


class RecipientSplitTests(GuardTestCase):
    def test_commas_and_semicolons_split_and_blanks_drop(self):
        self.assertEqual(self.guard.split_recipients(["a, b;c", " ", "d"]), ["a", "b", "c", "d"])

    def test_a_value_that_is_not_a_list_of_strings_gives_none(self):
        for value in ("a", None, ["a", 5], {"a": 1}):
            self.assertIsNone(self.guard.split_recipients(value))


class HookRegistrationTests(unittest.TestCase):
    def test_hooks_json_registers_the_guard_for_every_tool_and_the_send_results(self):
        hooks = json.loads((HOOKS / "hooks.json").read_text())["hooks"]
        found = {event: [group["matcher"] for group in groups if any("gmail_send_guard.py" in h["command"] for h in group["hooks"])]
                 for event, groups in hooks.items()}
        self.assertEqual(found["PreToolUse"], [""])  # every tool: the guard denies the ones outside Gmail in a marked run
        self.assertEqual(found["PostToolUse"], [SEND])
        self.assertEqual(found["PostToolUseFailure"], [SEND])


if __name__ == "__main__":
    unittest.main()
