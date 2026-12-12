"""PreToolUse hook: deny an AskUserQuestion the Team Lead should have decided itself.

A question is denied only when all three hold, in a factory project's main session:
it has a `(Recommended)` option, it starts with no owner tag, and no owner word
appears in its text, header, option labels or option descriptions. Anything
unexpected passes with no output.
"""

import json
import os
import re
import sys

from factory_scope import factory_roots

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


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("agent_id"):
            return 0
        questions = (payload.get("tool_input") or {}).get("questions")
        if not isinstance(questions, list):
            return 0
        if not factory_roots(str(payload.get("cwd") or os.getcwd())):
            return 0
        triggering = next((q for q in questions if is_decidable(q)), None)
    except (ValueError, AttributeError, TypeError, RecursionError, OSError):
        return 0  # fail open: a malformed question is not ours to judge
    if triggering is None:
        return 0
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": REASON.format(
            header=str(triggering.get("header") or triggering.get("question"))[:HEADER_LIMIT]),
    }}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
