"""PermissionRequest hook: answers the permission dialog for routine non-prod Bash work on the owner's behalf.

The owner's rule (2026-12-11): nothing asks except a production change, deleting or transferring an issue, deleting a
repo, a foreign repo, or deleting main, develop or a prod branch. gate.py and approvals.py already encode it as
PreToolUse hooks, but a dialog still opens when settings have no allow rule or a command retries outside the sandbox.
This hook answers allow only when (1) the command is one plain git or gh command of a fixed class, and (2) gate.py and
approvals.py, run on the same command, both stay silent (or allow). Everything else prints nothing, so the owner's
normal prompt opens. Any fault prints nothing. Kill switch: the file <state home>/cos-approve-off.

Every call is logged to <state home>/attention/prompts.jsonl: the shape (program and subcommand), never the command.
"""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from approval_ledger import allow, home_dir  # noqa: E402
from approvals import single_simple_command  # noqa: E402

HOOKS = Path(__file__).resolve().parent
PRE_HOOKS = ("gate.py", "approvals.py")
HOOK_TIMEOUT = 5
OFF_FILE = "cos-approve-off"
GIT_SUBS = {"add", "commit", "fetch", "pull", "switch", "checkout", "branch", "tag", "push", "merge", "rebase",
            "restore", "rm", "mv", "status", "log", "diff", "show", "rev-parse"}
GIT_SUB_SUBS = {"worktree": {"add", "remove", "prune", "list"}, "stash": {"push", "apply", "list", "show"}}
GH_SUBS = {"issue", "pr", "label", "project", "api", "search"}
GH_SUB_SUBS = {"release": {"create", "edit", "view", "list"}, "run": {"view", "list", "watch", "rerun"},
               "repo": {"view"}}
GH_REPO_FLAGS = ("-R", "--repo")
GH_FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")


def state_home():
    """Always <account home>/.software-factory: a hook never honors SOFTWARE_FACTORY_HOME."""
    return home_dir() / ".software-factory"


def program_shape(words):
    """(in class, shape) for one plain command. The shape is program plus subcommand, never an argument."""
    program = os.path.basename(words[0])
    if program == "git":
        rest = words[1:]
        if rest[:1] == ["-C"] and len(rest) >= 2:
            rest = rest[2:]
        if not rest or rest[0].startswith("-"):
            return False, program
        sub = rest[0]
        if sub in GIT_SUB_SUBS:
            second = rest[1] if len(rest) > 1 else ""
            return second in GIT_SUB_SUBS[sub], f"git {sub} {second}".strip()
        return sub in GIT_SUBS, f"git {sub}"
    if program == "gh":
        rest = words[1:]
        if rest[:1] and rest[0] in GH_REPO_FLAGS and len(rest) >= 2:
            rest = rest[2:]
        if not rest or rest[0].startswith("-"):
            return False, program
        sub = rest[0]
        if sub == "api":
            return True, f"gh api {api_method(rest[1:])}"
        if sub in GH_SUB_SUBS:
            second = rest[1] if len(rest) > 1 else ""
            return second in GH_SUB_SUBS[sub], f"gh {sub} {second}".strip()
        return sub in GH_SUBS, f"gh {sub}"
    return False, program


def api_method(args):
    for i, arg in enumerate(args):
        if arg in ("-X", "--method") and i + 1 < len(args):
            return args[i + 1].upper()
        if arg.startswith("--method="):
            return arg.split("=", 1)[1].upper()
        if arg.startswith("-X") and len(arg) > 2:
            return arg[2:].upper()
    return "POST" if any(arg in GH_FIELD_FLAGS for arg in args) else "GET"


def pre_hook_says_no(name, payload, env):
    """True when a PreToolUse hook asks, denies, fails, times out or prints anything but allow."""
    pre = {**payload, "hook_event_name": "PreToolUse"}
    try:
        done = subprocess.run([sys.executable, str(HOOKS / name)], input=json.dumps(pre), capture_output=True,
                              text=True, env=env, timeout=HOOK_TIMEOUT)
        if done.returncode != 0:
            return True
        if not done.stdout.strip():
            return False
        return json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"] != "allow"
    except Exception:
        return True


def judge(payload, env):
    """(decision, reason, shape) for one PermissionRequest."""
    tool = payload.get("tool_name")
    if tool != "Bash":
        return "owner", "non-bash", str(tool)
    if (state_home() / OFF_FILE).exists():
        return "owner", "kill-switch", "bash"
    words = single_simple_command(str((payload.get("tool_input") or {}).get("command") or ""))
    if not words:
        return "owner", "not-plain", "complex"
    in_class, shape = program_shape(words)
    if not in_class:
        return "owner", "not-in-class", shape
    if pre_hook_says_no("gate.py", payload, env):
        return "owner", "gate-ask", shape
    if pre_hook_says_no("approvals.py", payload, env):
        return "owner", "approvals-ask", shape
    return "cos-allow", "rule-allows", shape


def log_call(payload, decision, reason, shape):
    """One JSON line, mode 0600. A write failure changes nothing."""
    try:
        folder = state_home() / "attention"
        folder.mkdir(parents=True, exist_ok=True)
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "cwd": str(payload.get("cwd") or ""),
                "session_id": str(payload.get("session_id") or ""), "agent_type": payload.get("agent_type") or "main",
                "tool_name": str(payload.get("tool_name") or ""), "shape": shape,
                "sandbox_off": (payload.get("tool_input") or {}).get("dangerouslyDisableSandbox") is True,
                "decision": decision, "reason": reason}
        fd = os.open(folder / "prompts.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a") as handle:
            handle.write(json.dumps(line) + "\n")
    except Exception:
        pass


def decide(payload, env=None):
    """The PermissionRequest output for one request, or None for silence."""
    try:
        decision, reason, shape = judge(payload, env or os.environ.copy())
    except Exception:
        decision, reason, shape = "owner", "error", "unknown"
    log_call(payload, decision, reason, shape)
    return allow() if decision == "cos-allow" else None


def main():
    try:
        payload = json.load(sys.stdin)
        out = decide(payload) if isinstance(payload, dict) else None
        if out:
            print(json.dumps(out))
    except Exception:  # silence: the owner gets the stock prompt
        pass


if __name__ == "__main__":
    main()
