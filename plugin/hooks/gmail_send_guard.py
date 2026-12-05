"""PreToolUse hook (every tool): lets the daily digest mail leave, and nothing else (RT-010).

The hook acts only when the environment holds RETRO_DIGEST_SEND, a run id that retro-digest sets for its one headless
call. Without it the hook does nothing, so normal sessions are untouched. With it, a tool outside Gmail is denied (and
not noted), and one call is allowed: send_message
with recipients equal to the `to` of <state>/approvals/email.json, and a subject, body and htmlBody whose SHA-256 equal
the ones retro-digest wrote to <state>/approvals/digest-send-<run id>.json before the call. Any other field, any other
Gmail tool, a second send and any fault is denied. The answer ("allowed" or "denied: <fixed reason>") and then the
result ("sent" or "send-failed", noted on PostToolUse and PostToolUseFailure) go to digest-send-<run id>.verdict, which
retro-digest reads.
"""

import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import approval_ledger  # noqa: E402

MARKER_ENV = "RETRO_DIGEST_SEND"
RUN_ID = re.compile(r"[0-9a-f]{32}")
GMAIL_PREFIX = "mcp__claude_ai_Gmail__"
SEND_TOOL = GMAIL_PREFIX + "send_message"
SCHEMA_TOOL = "ToolSearch"
ALLOWED_FIELDS = {"to", "subject", "body", "htmlBody"}
ADDRESS_SEPARATORS = re.compile(r"[,;]")


class Denied(Exception):
    """The reason is a fixed word of this file: it is logged and shown, so it never holds mail text."""


def split_recipients(entries):
    """The addresses in a `to` list, one entry may hold several joined by a comma or a semicolon. None when the value is
    not a list of strings. Used by the sender too, so the limit counts addresses, not entries."""
    if not isinstance(entries, list) or not all(isinstance(entry, str) for entry in entries):
        return None
    return [part.strip() for entry in entries for part in ADDRESS_SEPARATORS.split(entry) if part.strip()]


def sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_json(path):
    data = json.loads(approval_ledger.read_safe(path))
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


def check(tool_name, tool_input, run_id):
    """Raises Denied unless this call is the prepared digest mail."""
    if tool_name != SEND_TOOL:
        raise Denied("only send_message may run during the digest send")
    if not isinstance(tool_input, dict) or not set(tool_input) <= ALLOWED_FIELDS:
        raise Denied("a field that is not to, subject, body or htmlBody")
    folder = approval_ledger.approvals_dir()
    try:
        recipients = split_recipients(read_json(folder / "email.json").get("to"))
        expected = read_json(folder / f"digest-send-{run_id}.json")
    except (OSError, ValueError, approval_ledger.Unsafe):
        raise Denied("the owner's email file or the prepared digest cannot be read") from None
    if recipients is None or sorted(recipients) != sorted(split_recipients(tool_input.get("to")) or []):
        raise Denied("the recipients are not the owner's list")
    for field in ("subject", "body", "htmlBody"):
        wanted, given = expected.get(field), tool_input.get(field)
        if (wanted is None) != (given is None) or (given is not None and (
                not isinstance(given, str) or sha256(given) != wanted)):
            raise Denied(f"{field} is not the prepared digest")


def write_verdict(run_id, verdict, claim=False):
    """Append, so the first line stays the first answer of the run: the launcher reads that one. A claim creates the
    file with O_EXCL and raises FileExistsError when another call got there first: of two parallel sends, one is allowed."""
    path = approval_ledger.approvals_dir() / f"digest-send-{run_id}.verdict"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_EXCL if claim else os.O_APPEND) | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(verdict + "\n")


def already_answered(run_id):
    return os.path.lexists(approval_ledger.approvals_dir() / f"digest-send-{run_id}.verdict")


def decision(permission, reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": permission,
                                   "permissionDecisionReason": reason}}


def record_result(run_id, payload):
    """PostToolUse and PostToolUseFailure: note whether the connector took the allowed mail."""
    if payload.get("tool_name") == SEND_TOOL and already_answered(run_id):
        write_verdict(run_id, "sent" if payload.get("hook_event_name") == "PostToolUse" else "send-failed")


def main():
    run_id = os.environ.get(MARKER_ENV)
    if not run_id:
        return 0  # a normal session: nothing to do
    try:
        payload = json.load(sys.stdin)
        if not RUN_ID.fullmatch(run_id):
            raise Denied("the run id is not valid")
        if str(payload.get("hook_event_name")).startswith("PostToolUse"):
            try:
                record_result(run_id, payload)
            except Exception:
                pass  # the launcher reads a missing "sent" as a failed send
            return 0
        tool_name = str(payload.get("tool_name"))
        if tool_name == SCHEMA_TOOL:
            return 0  # connector tools are deferred: the call needs this tool to load the send schema. It acts on nothing.
        if not tool_name.startswith(GMAIL_PREFIX):  # a tool outside Gmail (a calendar create): no run answer
            print(json.dumps(decision("deny", "Software Factory: only send_message may run during the digest send.")))
            return 0
        if already_answered(run_id):
            raise Denied("one mail per run")
        check(tool_name, payload.get("tool_input"), run_id)
        try:
            write_verdict(run_id, "allowed", claim=True)
        except FileExistsError:
            raise Denied("one mail per run") from None
        print(json.dumps(decision("allow", "the prepared digest mail")))
        return 0
    except Denied as err:
        verdict, note = decision("deny", f"Software Factory: {err}."), f"denied: {err}"
    except Exception as err:  # fail closed: any fault in the marked run is a refusal
        verdict, note = decision("deny", "Software Factory: the digest send guard failed."), f"denied: {type(err).__name__}"
    try:
        if RUN_ID.fullmatch(run_id):  # the id is a file name part: never write with one that is not a plain id
            write_verdict(run_id, note)
    except Exception:
        pass  # the launcher reads a missing verdict as a failed send
    print(json.dumps(verdict))
    return 0


if __name__ == "__main__":
    sys.exit(main())
