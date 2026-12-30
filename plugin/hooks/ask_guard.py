"""PreToolUse hook: deny an AskUserQuestion the Team Lead should have decided itself.

A question is denied only when all three hold, in a factory project's main session:
it has a `(Recommended)` option, it starts with no owner tag, and no owner word
appears in its text, header, option labels or option descriptions. Anything
unexpected passes with no output.

Under `Approvals: no-wait` only a question that starts with [prod] passes, for every
agent: the Team Lead decides the rest and records it.
"""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from factory_scope import factory_roots
try:
    from approvals import no_wait_facts
except Exception:  # without approvals.py nothing is opted in: the usual question rules apply
    def no_wait_facts(cwd):
        return []
from prior_answer import deny_reason, find_prior_answer

INBOX_TIMEOUT = 6  # seconds in total across all questions; the inbox is a convenience and must never hold up a question

OWNER_TAGS = ("[requirement]", "[prod]", "[gate]", "[cost]", "[contact]", "[delete]")
_STEMS = ("gate", "approve", "prod", "production", "deploy", "release", "publish", "merge", "delete", "drop",
          "remove", "cost", "spend", "pay", "contact", "email", "send", "secret", "credential")
# Each word also matches simple endings; an e-ending word also matches its "-ing" form (delete, deleting).
_FORMS = _STEMS + tuple(stem[:-1] + "ing" for stem in _STEMS if stem.endswith("e"))
OWNER_WORDS = re.compile(r"\b(?:" + "|".join(_FORMS) + r")(?:s|es|d|ed|ing)?\b|\$", re.I)
TAG_PADDING = " \t\r\n*_\"'"
HEADER_LIMIT = 80
ACCEPTED_TAGS_TEXT = (
    "Accepted tags (exactly one of): " + " ".join(OWNER_TAGS) + ". "
    "Example: \"" + OWNER_TAGS[0] + " Should the export include archived rows?\" "
)
REASON = (
    "Blocked: the question '{header}' has a recommended option and no owner tag. "
    "If this touches a requirement, prod, a gate, cost, contact or deletion, re-ask with the tag instead. "
    "Put the tag first in the question text. " + ACCEPTED_TAGS_TEXT +
    "Do not combine tags or add a prefix such as 'owner:'. "
    "Otherwise pick the recommended option, write it to `decisions.md` with `by: team-lead (recommended)`, "
    "and put it in the next status."
)

NO_WAIT_TAG = "[prod]"
NO_WAIT_REASON = (
    "Blocked: this project runs with `Approvals: no-wait`, so nobody answers questions that do not touch production. "
    "Decide it now: take the best option, write it to `docs/factory/decisions.md` with `by: team-lead (no-wait)` and one "
    "line of reasoning, and carry on. A subagent returns the options and its pick to the Team Lead instead. If it does "
    "change production, do not wait for it either: file it with `owner-inbox add --project <root> --tag [prod] --text "
    "<exact command or change> --why <reason> --link <page>` and carry on with other work."
)


def question_texts(question):
    yield str(question.get("question") or "")
    yield str(question.get("header") or "")
    for option in question.get("options") or []:
        if isinstance(option, dict):
            yield str(option.get("label") or "")
            yield str(option.get("description") or "")


def is_decidable(question):
    if not isinstance(question, dict):
        return False
    options = question.get("options")
    if not isinstance(options, list) or not any(
            isinstance(o, dict) and "(Recommended)" in str(o.get("label") or "") for o in options):
        return False
    if str(question.get("question") or "").lstrip(TAG_PADDING).lower().startswith(OWNER_TAGS):
        return False
    return not any(OWNER_WORDS.search(text) for text in question_texts(question))


def owner_tag(question):
    """The owner tag the question text starts with, or None."""
    text = str(question.get("question") or "").lstrip(TAG_PADDING).lower()
    return next((tag for tag in OWNER_TAGS if text.startswith(tag)), None)


def find_hit(questions, roots):
    """The first record line that already answers one of the questions, or None."""
    for q in questions:
        if isinstance(q, dict):
            options = " ".join(list(question_texts(q))[2:])  # option labels and descriptions
            hit = find_prior_answer(f"{q.get('question') or ''} {q.get('header') or ''}", roots, options)
            if hit:
                return hit
    return None


def record_in_inbox(questions, root, session):
    """Best effort: file each tagged question in the owner inbox. Never blocks, never prints."""
    script = Path(__file__).resolve().parents[1] / "scripts" / "owner-inbox"
    deadline = time.monotonic() + INBOX_TIMEOUT
    for q in questions:
        tag = owner_tag(q) if isinstance(q, dict) else None
        remaining = deadline - time.monotonic()
        if not tag or remaining <= 0:
            continue
        command = [sys.executable, str(script), "add", "--project", str(root), "--tag", tag,
                   f"--text={q.get('question')}"]
        try:
            subprocess.run(command + (["--session", session] if session else []),
                           capture_output=True, timeout=remaining, check=False)
        except (OSError, subprocess.SubprocessError):
            return


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
        no_wait = bool(no_wait_facts(str(payload.get("cwd") or os.getcwd())))
        if payload.get("agent_id") and not no_wait:
            return 0
        questions = (payload.get("tool_input") or {}).get("questions")
        if no_wait and not (isinstance(questions, list) and questions
                            and all(isinstance(q, dict) and owner_tag(q) == NO_WAIT_TAG for q in questions)):
            deny(NO_WAIT_REASON)
            return 0
        if not isinstance(questions, list):
            return 0
        roots = factory_roots(str(payload.get("cwd") or os.getcwd()))
        if not roots:
            return 0
        hit = find_hit(questions, roots)
        triggering = next((q for q in questions if is_decidable(q)), None)
    except (ValueError, AttributeError, TypeError, RecursionError, OSError):
        return 0  # fail open: a malformed question is not ours to judge
    if hit:
        deny(deny_reason(hit))
    elif triggering is not None:
        deny(REASON.format(header=str(triggering.get("header") or triggering.get("question"))[:HEADER_LIMIT]))
    else:
        record_in_inbox(questions, roots[0], str(payload.get("session_id") or ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
