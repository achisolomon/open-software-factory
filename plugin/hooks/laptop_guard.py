"""Keep factory work off a laptop that the owner marked as a client of an always-on factory host.

Off unless the environment sets SOFTWARE_FACTORY_REMOTE_ONLY to 1, true, yes or on (set it in the `env` of the
laptop's ~/.claude/settings.json only, never on the host). When on:

- `start` (SessionStart): in a factory project, tells the session that factory work runs on the host.
- `prompt` (UserPromptSubmit): blocks a typed /team-lead, /build, /review or /resume (they expand inline and
  never call the Skill tool).
- no argument (PreToolUse): denies a dispatch of a factory agent (except retro), a Workflow in a factory
  project, and the team-lead, build, review and resume skills, with a message that says where to start instead.

Status, health and retro stay usable on the laptop. `claude --agent software-factory:team-lead` gets only the
start message (no subagent can be dispatched, but nothing stops inline work). To run here anyway, start Claude
with SOFTWARE_FACTORY_REMOTE_ONLY=0. Any fault lets the call through.
"""

import json
import os
from pathlib import Path
import re
import sys

from factory_scope import factory_roots

FLAG = "SOFTWARE_FACTORY_REMOTE_ONLY"
# The retro agent only reads sessions and writes reports, so it stays usable on the laptop.
WORK_AGENTS = {path.stem for path in (Path(__file__).resolve().parents[1] / "agents").glob("*.md")} - {"retro"}
WORK_SKILLS = {"team-lead", "build", "review", "resume"}
SLASH = re.compile(r"\s*/([\w:-]+)")


def remote_only():
    return os.environ.get(FLAG, "").strip().lower() in {"1", "true", "yes", "on"}


def where(payload):
    roots = factory_roots(str(payload.get("cwd") or os.getcwd()))
    return roots[0].name if roots else None


def message(repo):
    session = f'the session for {repo} ("factory {repo}")' if repo else "the factory session for this repo"
    return (
        f"This computer is a client of the always-on factory host ({FLAG} is on), so factory work does not run "
        f"here. Do not do the work inline instead. Tell the user to start it on the host: open claude.ai/code or "
        f"the Claude app, pick {session}, and send the same request there. "
        f"To run it on this computer anyway, the user starts Claude with {FLAG}=0."
    )


def factory_name(value, prefix_needed):
    prefix, _, name = str(value or "").rpartition(":")
    if prefix == "software-factory":
        return name
    return name if not prefix and not prefix_needed else None


def work_skill(name, payload):
    # A bare "review" or "build" may be another plugin's skill: count it as ours only in a factory project.
    return (factory_name(name, True) in WORK_SKILLS
            or (factory_name(name, False) in WORK_SKILLS and where(payload) is not None))


def blocked(payload):
    if sys.argv[1:] == ["prompt"]:
        match = SLASH.match(str(payload.get("prompt") or ""))
        return bool(match) and work_skill(match.group(1), payload)
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return False
    if tool in ("Agent", "Task"):
        return factory_name(tool_input.get("subagent_type"), False) in WORK_AGENTS
    if tool == "Skill":
        return work_skill(tool_input.get("skill"), payload)
    if tool == "Workflow":
        return where(payload) is not None
    return False


def main():
    if not remote_only():
        return 0
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return 0
        if sys.argv[1:] == ["start"]:
            repo = where(payload)
            if repo:
                print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                         "additionalContext": message(repo)}}))
            return 0
        if not blocked(payload):
            return 0
        repo = where(payload)
    except Exception:
        return 0
    print(f"Blocked: factory work runs on the factory host. {message(repo)}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
