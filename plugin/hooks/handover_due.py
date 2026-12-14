"""UserPromptSubmit and PostToolUse hook: at about 20% context, tell the main session to write its handover.

Context used is read from the last main-thread assistant entry of the transcript:
input_tokens + cache_read_input_tokens + cache_creation_input_tokens. It fires once per session (a marker file
under the state dir), only in a factory project's main session. Any error passes silently (fail open).
"""

import json
import os
import re
import sys
from pathlib import Path

from factory_scope import factory_roots

DEFAULT_THRESHOLD = 200_000  # 20% of a 1M window
TAIL_STEPS = (512 * 1024, 2 * 1024 * 1024, 4 * 1024 * 1024)  # shortcut: only the end is read; nothing in 4 MB means skip
USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
TEMPLATE = Path(__file__).resolve().parents[1] / "reference" / "handover-template.md"
MESSAGE = (
    "Context is at about 20% ({used} tokens used). Write the handover for the next session now, without being asked. "
    "Fill in {template} (goal issue as a full link, Done, Next step, worktrees to take over, resources the next "
    "session may clear marked safe or keep, owner questions open). Save it to "
    "{project}/docs/factory/handovers/<YYYY-MM-DD>-<short-goal>.md. Say \"handover written: <path>\" in your next "
    "message and suggest the owner start a fresh session with it."
)


def threshold():
    try:
        return int(os.environ.get("SOFTWARE_FACTORY_HANDOVER_TOKENS") or DEFAULT_THRESHOLD)
    except ValueError:
        return DEFAULT_THRESHOLD


def tail_lines(path, tail_bytes):
    with open(path, "rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        handle.seek(max(0, size - tail_bytes))
        data = handle.read()
    return data.decode("utf-8", errors="replace").splitlines()


def context_used(path):
    """Tokens at the last main-thread assistant entry; the tail grows when a long tool result hides it."""
    for tail_bytes in TAIL_STEPS:
        used = context_in_tail(tail_lines(path, tail_bytes))
        if used is not None:
            return used
    return None


def context_in_tail(lines):
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # the first line of a tail read may be cut in half
        if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isSidechain"):
            continue
        usage = (entry.get("message") or {}).get("usage")
        if isinstance(usage, dict):
            return sum(int(usage.get(key) or 0) for key in USAGE_KEYS)
    return None


def claim_marker(session_id):
    """True the first time it is called for this session, False after."""
    from overlay import make_dir, state_dir  # imported late: only needed once the threshold is crossed
    folder = state_dir() / "handover-due"
    make_dir(folder)
    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", session_id) or "unknown"
    try:
        os.close(os.open(folder / safe_id, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError:
        return False
    return True


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or payload.get("agent_id"):
            return 0
        transcript = payload.get("transcript_path")
        session_id = str(payload.get("session_id") or "")
        if not transcript or not session_id:
            return 0
        roots = factory_roots(str(payload.get("cwd") or os.getcwd()))
        if not roots:
            return 0
        used = context_used(transcript)
        if used is None or used < threshold() or not claim_marker(session_id):
            return 0
        event = str(payload.get("hook_event_name") or "UserPromptSubmit")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": MESSAGE.format(
            used=used, template=TEMPLATE, project=roots[0])}}))
    except Exception:  # noqa: BLE001 - fail open: never block a session on our own failure
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
