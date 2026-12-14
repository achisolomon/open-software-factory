"""PreToolUse hook on AskUserQuestion: do not ask the owner to merge, release or approve a PR whose checks are not green.

If a question (text, header, option labels or descriptions) names a PR (`#123`, `PR 123`, a github pull URL) next to
a merge, release or approve word, run `gh pr checks <n>`. Any fail or pending check denies the question. Any problem
with gh (missing, slow, error) passes: we never block on our own failure.
"""

import json
import os
import re
import subprocess
import sys

from factory_scope import factory_roots

GH_TIMEOUT_SECONDS = 20
RED_BUCKETS = ("fail", "pending", "cancel")  # cancel: a cancelled run is not green either
PR_REF = re.compile(r"(?:/pull/|\bPR\s*#?|#)(\d+)\b", re.I)
ACTION_WORD = re.compile(r"\b(?:merg\w*|releas\w*|approv\w*)\b", re.I)
REASON = ("PR #{number} has {count} checks not green ({names}). "
          "Fix or quarantine the failing part, wait for green, then ask.")


def question_text(question):
    parts = [str(question.get("question") or ""), str(question.get("header") or "")]
    for option in question.get("options") or []:
        if isinstance(option, dict):
            parts += [str(option.get("label") or ""), str(option.get("description") or "")]
    return "\n".join(parts)


def mentioned_prs(questions):
    """PR numbers, in order, from questions that also carry a merge, release or approve word."""
    numbers = []
    for question in questions:
        text = question_text(question) if isinstance(question, dict) else ""
        if ACTION_WORD.search(text):
            numbers += [n for n in PR_REF.findall(text) if n not in numbers]
    return numbers


def not_green(number, cwd):
    """Names of failing or pending checks; empty when green or when gh cannot tell us."""
    try:
        result = subprocess.run(
            ["gh", "pr", "checks", number, "--json", "name,state,bucket"],
            capture_output=True, text=True, timeout=GH_TIMEOUT_SECONDS, cwd=cwd)
        # gh exits 8 while checks are pending; its JSON is still on stdout.
        checks = json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    if not isinstance(checks, list):
        return []
    return [str(c.get("name")) for c in checks if isinstance(c, dict) and c.get("bucket") in RED_BUCKETS]


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("agent_id"):
            return 0
        questions = (payload.get("tool_input") or {}).get("questions")
        cwd = str(payload.get("cwd") or os.getcwd())
        if not isinstance(questions, list) or not factory_roots(cwd):
            return 0
        for number in mentioned_prs(questions):
            names = not_green(number, cwd)
            if names:
                print(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "PreToolUse", "permissionDecision": "deny",
                    "permissionDecisionReason": REASON.format(number=number, count=len(names), names=", ".join(names)),
                }}))
                return 0
    except Exception:  # noqa: BLE001 - fail open
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
