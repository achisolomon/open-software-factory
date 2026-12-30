"""SessionStart hook (matcher compact): give a compacted Team Lead a short resume card, and stop a compaction loop.

Only speaks in projects that run the factory (docs/factory/status.md exists), and never to a subagent.
The card stays small and indexes the two long rule files by line range: telling a compacted session to re-read them
whole refilled the context, so it compacted again. A session that compacts again soon after the last time is told to
hand over and stop. The last compaction time per session is kept under the state dir. Fails open.
"""

import json
import os
from pathlib import Path
import re
import sys
import time

from factory_scope import factory_roots
from handover_due import TAIL_STEPS, TEMPLATE, tail_lines
from retro_overlay import parse_time

LOOP_SECONDS = 30 * 60
LOOP_REPLIES = 3
CARD = """This session was compacted. If you are the Software Factory Team Lead, do NOT re-read {lead} or {contract} whole (that refills the context and compacts it again). Continue from the summary and from disk:
1. Read `## In flight` and `## Background processes` in: {status}.
2. Reconcile every row before any new dispatch. Never re-dispatch work that already has a report on disk. Full procedure: the section "Resume after compaction or restart" (or /software-factory:resume).

Always:
- Specialists do the work; you delegate.
- Ask the owner first for every gate, anything that reaches prod, spending, deleting data, contacting people, credentials, security exceptions and requirements; read the section "Hard rules" before any push, merge, deploy or delete.
- Every dispatch sets `model`.
- Read the section "Delegating" before your first dispatch, and the contract section for a gate or reply format when you need it.

Team table (start every status with it; read the section "Team table" before building it if unsure):
| Status | Agent | Agent ID | Model | Worktree | Issue | Task | Since / last update |
|---|---|---|---|---|---|---|---|
- Status is running, done, to do or blocked. Use real agent IDs and the models the agents actually run on.
- List a Workflow's agents under its workflow row. Issue is a clickable link. Shell processes go in a separate Background processes table.
- A lane summary (Lane | Tasks) never replaces this table."""
STOP = """If you are the Software Factory Team Lead, STOP. This session keeps compacting. Do not continue the task, start no dispatch and run no checks.
1. Using the summary and {status}, write the handover from {template} to {project}/docs/factory/handovers/<YYYY-MM-DD>-<short-goal>.md. If you already wrote one for this loop, update that file; do not create another. List running agents and processes in the handover, and do not act on their later notifications.
2. Say `handover written: <path>`, tell the owner to start a fresh session with it, and end your turn."""
OWNER_NOTE = "This session keeps compacting, so replace it with a fresh session started from its handover."


def section_index(path, level):
    """One `heading: offset N, limit M` line per heading of this level, or "" when the file cannot be read."""
    try:
        from overlay import _headings  # late, so a broken overlay costs the index, not the card
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except Exception:  # noqa: BLE001 - fail open
        return ""
    heads = [(i, depth, title) for i, depth, title in _headings(lines) if depth <= level]
    ends = [i for i, _, _ in heads[1:]] + [len(lines)]
    rows = [f"{title}: offset {i + 1}, limit {end - i}" for (i, depth, title), end in zip(heads, ends) if depth == level]
    return "\n".join([f"Sections of {path} (one Read call each):", *rows]) if rows else ""


def replies_since(transcript, since):
    """Main-thread model replies after `since`, or None when the transcript cannot tell."""
    if not isinstance(transcript, str):  # open() takes an int as a file descriptor and would close stdout
        return None
    try:
        lines = tail_lines(transcript, TAIL_STEPS[-1])
        cut = os.path.getsize(transcript) > TAIL_STEPS[-1]
    except (OSError, TypeError, ValueError):
        return None
    replies, oldest = set(), None
    for line in lines:
        try:
            entry = json.loads(line)
            when = parse_time(entry["timestamp"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        oldest = when if oldest is None else min(oldest, when)
        message = entry.get("message")
        if (when > since and entry.get("type") == "assistant" and not entry.get("isSidechain")
                and isinstance(message, dict) and message.get("model") != "<synthetic>" and message.get("id")):
            replies.add(str(message["id"]))
    covered = oldest is not None and (not cut or oldest <= since)
    return len(replies) if covered or len(replies) > LOOP_REPLIES else None


def in_loop(session_id, transcript, now):
    """Record this compaction and say whether it follows the previous one too closely."""
    from overlay import make_dir, read_text_safe, state_dir, write_text_safe  # late: main() catches a broken one
    folder = state_dir() / "compactions"
    make_dir(folder)
    marker = folder / (re.sub(r"[^A-Za-z0-9_-]", "", session_id) or "unknown")
    try:
        previous = float(read_text_safe(marker, limit=64))
    except (OSError, ValueError):
        previous = None
    write_text_safe(marker, f"{now}\n")
    if previous is None or not 0 < previous <= now:
        return False
    if now - previous <= LOOP_SECONDS:
        return True
    replies = replies_since(transcript, previous)
    return replies is not None and replies <= LOOP_REPLIES


def main():
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            payload = {}
        if payload.get("agent_id"):
            return 0
        projects = factory_roots(str(payload.get("cwd") or os.getcwd()))
        if not projects:
            return 0
        status = ", ".join(str(p / "docs" / "factory" / "status.md") for p in projects)
        session_id = str(payload.get("session_id") or "")
        try:
            loop = bool(session_id) and in_loop(session_id, payload.get("transcript_path"), time.time())
        except Exception:  # noqa: BLE001 - a broken guard must not cost the card
            loop = False
        output = {}
        if loop:
            text = STOP.format(status=status, template=TEMPLATE, project=projects[0])
            output["systemMessage"] = OWNER_NOTE
        else:
            root = os.environ.get("CLAUDE_PLUGIN_ROOT") or str(Path(__file__).resolve().parents[1])
            lead = f"{root}/agents/team-lead.md"
            contract = f"{root}/reference/handoff-contract.md"
            parts = [CARD.format(lead=lead, contract=contract, status=status),
                     section_index(lead, 1), section_index(contract, 2)]
            text = "\n\n".join(part for part in parts if part)
        output["hookSpecificOutput"] = {"hookEventName": "SessionStart", "additionalContext": text}
    except Exception:  # noqa: BLE001 - fail open
        return 0
    print(json.dumps(output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
