"""Stop hook: send the Team Lead back when its last message ends with an untagged question.

Blocks only in a factory project's main session, when the final paragraph of the
last assistant text ends with "?" and holds no owner tag, and the Stop was not
already caused by this hook. Anything unexpected passes with no output.
"""

import json
import os
import sys

from ask_guard import ACCEPTED_TAGS_TEXT, NO_WAIT_REASON, NO_WAIT_TAG, OWNER_TAGS, no_wait_facts, record_in_inbox
from factory_scope import factory_roots
from prior_answer import deny_reason, find_prior_answer

REASON = (
    "Blocked: your last message ends with a question that has no owner tag. "
    "If this needs the owner (requirement, prod, gate, cost, contact, delete), re-ask with the tag "
    "in the final paragraph. " + ACCEPTED_TAGS_TEXT +
    "Do not combine tags or add a prefix such as 'owner:'. "
    "Otherwise decide it yourself, record it in `decisions.md` with `by: team-lead`, "
    "and report it in the next status."
)


def last_assistant_text(transcript_path):
    """Text of the final assistant entry of the main thread; "" when a user entry or a text-less entry ends it."""
    last = ""
    with open(transcript_path, encoding="utf-8") as lines:
        for line in lines:
            entry = json.loads(line)
            if entry.get("isSidechain") or entry.get("type") not in ("user", "assistant"):
                continue
            message = entry.get("message") if entry["type"] == "assistant" else None
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            last = "\n".join(str(b.get("text") or "") for b in content or []
                             if isinstance(b, dict) and b.get("type") == "text").strip()
    return last


def final_message(payload):
    # The payload field is current; the transcript may lag the turn, so it is only the fallback.
    message = payload.get("last_assistant_message")
    if isinstance(message, str) and message.strip():
        return message
    return last_assistant_text(str(payload.get("transcript_path") or ""))


def final_question(text):
    """The final paragraph when it ends with "?", else None."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paragraphs:
        return None
    final = paragraphs[-1]
    if final.endswith("```"):
        return None  # a closed code block is not a question to the owner
    return final if final.rstrip("*_`\"') \t").endswith("?") else None


def is_untagged_question(text):
    final = final_question(text)
    return final is not None and not any(tag in final.lower() for tag in OWNER_TAGS)


def no_wait_answer(question, root, session):
    """Under `Approvals: no-wait` a [prod] question goes to the owner inbox and the turn may end; any other is sent back."""
    if question and NO_WAIT_TAG in question.lower():
        text = f"{NO_WAIT_TAG} {question[:question.lower().index(NO_WAIT_TAG)]}{question[question.lower().index(NO_WAIT_TAG) + len(NO_WAIT_TAG):]}"
        record_in_inbox([{"question": text}], root, session)
    elif question:
        print(json.dumps({"decision": "block", "reason": NO_WAIT_REASON}))
    return 0


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("agent_id") or payload.get("stop_hook_active"):
            return 0
        roots = factory_roots(str(payload.get("cwd") or os.getcwd()))
        if not roots:
            return 0
        message = final_message(payload)
        if no_wait_facts(str(payload.get("cwd") or os.getcwd())):
            return no_wait_answer(final_question(message), roots[0], str(payload.get("session_id") or ""))
        if is_untagged_question(message):
            reason = REASON
        else:
            question = final_question(message)
            hit = find_prior_answer(question, roots) if question else None
            if hit is None:
                return 0
            reason = deny_reason(hit)
    except (ValueError, AttributeError, TypeError, RecursionError, OSError):
        return 0  # fail open: an unreadable transcript is not ours to judge
    print(json.dumps({"decision": "block", "reason": reason}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
