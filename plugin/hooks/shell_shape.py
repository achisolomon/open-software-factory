"""PreToolUse hook (Bash): a factory subagent gets the corrected command when it sends a blocked shell shape.

Contract rule 9.15 ("Shell form") bans three shapes because a permission rule cannot match them:
a `cd <dir> && <cmd>` chain, a shell variable as the path of `git -C`, `terraform -chdir=` or `npm --prefix`,
and a `for` or `while` loop around `git`, `gh`, `gcloud` or `terraform`. A bare block message made agents retry
the same chain, so the deny reason here holds the command to run instead. The main session is not checked.
"""

import json
from pathlib import Path
import re
import sys

FACTORY_AGENTS = {path.stem for path in (Path(__file__).resolve().parents[1] / "agents").glob("*.md")}

CD_CHAIN = re.compile(r"""^\s*cd\s+("[^"]*"|'[^']*'|[^\s;&|]+)\s*(?:&&|;)\s*([\s\S]+)$""")
DIRECTORY_FLAG = {"git": "git -C {dir} {rest}", "npm": "npm --prefix {dir} {rest}",
                  "terraform": "terraform -chdir={dir} {rest}", "gh": "gh -R <owner/repo> {rest}"}
VARIABLE_PATH = re.compile(r"""\b(git\s+-C\s+|npm\s+--prefix\s+|terraform\s+-chdir=)("?)\$(?:\{(\w+)\}|(\w+))\2""")
LOOP = re.compile(r"\b(?:for|while)\b([\s\S]*?)\bdo\b([\s\S]*?)\bdone\b")
LOOP_ITEMS = re.compile(r"\bfor\s+(\w+)\s+in\s+([^;$`()\n]+?)\s*[;\n]")
TOOL_CALL = re.compile(r"\b(?:git|gh|gcloud|terraform)\b")


def after_cd_chain(command):
    match = CD_CHAIN.match(command)
    if not match:
        return None
    directory, rest = match.group(1), match.group(2).strip()
    tool, _, arguments = rest.partition(" ")
    if tool in DIRECTORY_FLAG:
        return DIRECTORY_FLAG[tool].format(dir=directory, rest=arguments.strip()).strip()
    return f"{rest}  (no cd: give every path as an absolute path under {directory})"


def after_variable_path(command):
    if not VARIABLE_PATH.search(command):
        return None
    return VARIABLE_PATH.sub(lambda m: f"{m.group(1)}<literal path of ${m.group(3) or m.group(4)}>", command)


def after_loop(command):
    match = LOOP.search(command)
    if not match or not TOOL_CALL.search(match.group(2)):
        return None
    body = match.group(2).strip().rstrip(";").strip()
    items = LOOP_ITEMS.search(command[match.start():])
    if items:
        first = items.group(2).split()[0]
        body = re.sub(r"\$\{?%s\}?" % re.escape(items.group(1)), first, body)
        return f"one call per item, each a separate Bash call. First item: {body}"
    return f"one call per item, each a separate Bash call. The loop body is: {body}"


def corrected(command):
    """The command to run instead, or None when the command has none of the three blocked shapes."""
    for fix in (after_cd_chain, after_loop, after_variable_path):
        result = fix(command)
        if result:
            return result
    return None


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or not payload.get("agent_id"):
            return 0  # the main session is the user's own and is not checked
        prefix, _, name = str(payload.get("agent_type") or "").rpartition(":")
        if prefix not in ("", "software-factory") or name not in FACTORY_AGENTS:
            return 0
        fixed = corrected(str((payload.get("tool_input") or {}).get("command") or ""))
        if not fixed:
            return 0
    except Exception:
        return 0  # never break the session over a checker fault
    reason = f"Software Factory: shell form (contract 9.15). Run instead: {fixed}"
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
