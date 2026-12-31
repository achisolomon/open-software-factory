"""PreToolUse hook on AskUserQuestion: do not ask the owner to merge, release or approve a PR whose checks are not green.

If a question (text, header, option labels or descriptions) names a PR (`PR 123`, `PR #123`, a github pull URL, or
`#123` in text that also says "PR" or "pull request") next to a merge, release or approve word, run
`gh pr checks [--repo o/r] -- <n>` for at most MAX_PRS PRs, or read the same checks through GitHub's REST API where
gh pr is refused (a Claude cloud session). Any fail or pending check denies the question. Any problem with gh (missing,
slow, error) passes: we never block on our own failure.
"""

import json
import os
import re
import subprocess
import sys

import approvals
from factory_scope import factory_roots
import gh_rest

GH_TIMEOUT_SECONDS = 8
MAX_PRS = 2
RED_BUCKETS = ("fail", "pending", "cancel")  # cancel: a cancelled run is not green either
PR_URL = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)\b", re.I)
PR_REF = re.compile(r"(?:\bPR\s*#?|#)(\d+)\b", re.I)
PR_WORD = re.compile(r"\bPR\b|pull request|/pull/", re.I)  # a bare #N next to "release" is not a PR mention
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
    """(repo or None, number) pairs, in order, at most MAX_PRS, from questions with a PR word and an action word."""
    found = []
    for question in questions:
        text = question_text(question) if isinstance(question, dict) else ""
        if not (ACTION_WORD.search(text) and PR_WORD.search(text)):
            continue
        refs = list(PR_URL.findall(text)) + [(None, n) for n in PR_REF.findall(PR_URL.sub(" ", text))]
        for ref in refs:
            if ref not in found:
                found.append(ref)
    return found[:MAX_PRS]


def not_green(repo, number, cwd):
    """Names of failing or pending checks; empty when green or when gh cannot tell us."""
    if gh_rest.cloud():
        return rest_not_green(repo, number, cwd)
    repo_args = ["--repo", repo] if repo else []
    try:
        result = subprocess.run(
            ["gh", "pr", "checks", *repo_args, "--json", "name,state,bucket", "--", number],
            capture_output=True, text=True, timeout=GH_TIMEOUT_SECONDS, cwd=cwd)
        # gh exits 8 while checks are pending; its JSON is still on stdout.
        checks = json.loads(result.stdout)
    except ValueError:
        return rest_not_green(repo, number, cwd)
    except (OSError, subprocess.SubprocessError):
        return []
    if not isinstance(checks, list):
        return []
    return [str(c.get("name")) for c in checks if isinstance(c, dict) and c.get("bucket") in RED_BUCKETS]


def rest_not_green(repo, number, cwd):
    """not_green() through REST. gh fills in {owner}/{repo} from the checkout in cwd."""
    slug, deadline = repo or "{owner}/{repo}", approvals.Deadline(GH_TIMEOUT_SECONDS)
    try:
        view = approvals.read_pull(slug, number, "gh", cwd, os.environ, deadline)
        checks = approvals.read_checks(slug, view["headRefOid"], "gh", cwd, os.environ, deadline)
    except Exception:  # noqa: BLE001 - fail open
        return []
    return [str(c["name"]) for c in checks if not approvals.check_passed(c)]


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("agent_id"):
            return 0
        questions = (payload.get("tool_input") or {}).get("questions")
        cwd = str(payload.get("cwd") or os.getcwd())
        if not isinstance(questions, list) or not factory_roots(cwd):
            return 0
        for repo, number in mentioned_prs(questions):
            names = not_green(repo, number, cwd)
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
