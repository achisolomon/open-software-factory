"""Stop hook: send the Team Lead back when its last message ends with an untagged question.

Blocks only in a factory project's main session, when the final paragraph of the
last assistant text ends with "?" and holds no owner tag, and the Stop was not
already caused by this hook. Anything unexpected passes with no output.
"""

import json
import os
import sys

from ask_guard import OWNER_TAGS
from factory_scope import factory_roots

REASON = (
    "Blocked: your last message ends with a question that has no owner tag. "
    "If this needs the owner (requirement, prod, gate, cost, contact, delete), re-ask with the tag. "
    "Otherwise decide it yourself, record it in `decisions.md` with `by: team-lead`, "
    "and report it in the next status."
)


def last_assistant_text(transcript_path):
    last = ""
    with open(transcript_path, encoding="utf-8") as lines:
        for line in lines:
            entry = json.loads(line)
            message = entry.get("message") if entry.get("type") == "assistant" else None
            content = message.get("content") if isinstance(message, dict) else None
            if isinstance(content, str):
                content = [{"type": "text", "text": content}]
            text = "\n".join(str(b.get("text") or "") for b in content or []
                             if isinstance(b, dict) and b.get("type") == "text").strip()
            if text:
                last = text
    return last


def is_untagged_question(text):
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paragraphs:
        return False
    final = paragraphs[-1]
    return final.rstrip("*_`\"') \t").endswith("?") and not any(tag in final.lower() for tag in OWNER_TAGS)


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("agent_id") or payload.get("stop_hook_active"):
            return 0
        if not factory_roots(str(payload.get("cwd") or os.getcwd())):
            return 0
        if not is_untagged_question(last_assistant_text(str(payload.get("transcript_path") or ""))):
            return 0
    except (ValueError, AttributeError, TypeError, RecursionError, OSError):
        return 0  # fail open: an unreadable transcript is not ours to judge
    print(json.dumps({"decision": "block", "reason": REASON}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
