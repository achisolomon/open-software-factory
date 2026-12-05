"""Approvals ledger: replay an owner yes to the same kind of permission request (RT-008).

Hook modes (stdin is the hook payload):
  request  PermissionRequest. Prints "allow" only when the request has the same shape as one the owner approved
           before and nothing on the never list matches. A factory subagent's new request is denied with a message
           that routes it to the Team Lead. Anything else passes through to the owner, with a context message.
  ran      PostToolUse and PostToolUseFailure. A tool that ran after a pass-through is an owner yes: its shape is
           recorded as approved. A denied or abandoned prompt never runs, so it is never recorded.
  clear    PreToolUse (all tools). Drops a pending row for the same input, so a refused request cannot become a yes
           when the same input later runs by another route (an auto-mode classifier, another hook).

Owner commands (same file, so the user-level copy in ~/.claude is one file): list, revoke, log, on, off, check.

The feature is off until `on` writes <state>/approvals/settings.json. Any fault prints nothing, so the owner gets the
stock prompt. When in doubt the ledger does not match. This file needs nothing from the plugin: gate.py is used as a
second layer on top of the never list below, and a Bash request is never allowed when it cannot be loaded. It never
writes a settings file or updatedPermissions.
"""

import argparse
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pwd
import re
import shlex
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit

VERSION = "1"
PENDING_TTL = 600  # seconds; an owner who answers later loses a recording, never gains an approval
TEXT_LIMIT = 200
MESSAGE_LIMIT = 600
DIGEST_LIMIT = 1 << 20
LOCK_LIMIT = 16 << 20  # lockfiles are often bigger than a script
GUARDED_FOLDERS = ("approvals",)  # folders under the state home that the user settings must deny to the sandbox; not
# overlay: that deny would block `retro-check apply` in the daily retro
MCP_INPUT_LIMIT = 4096
FACTORY_PREFIX = "software-factory:"
MARKER = Path("docs") / "factory" / "status.md"
MANAGED_DIRS = [Path("/Library/Application Support/ClaudeCode"), Path("/etc/claude-code")]

ROUTE_MESSAGE = ("Software Factory approvals: not yet approved by the owner. Return Status: blocked to the Team Lead "
                 "with Needs: run {what}, why and target.")
ORIGIN = re.compile(r"(?:^|[@/])github\.com[:/]([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.I)
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
WRAPPERS = {"sudo", "doas", "env", "command", "builtin", "exec", "time", "nohup", "nice", "ionice", "timeout",
            "stdbuf", "caffeinate", "xargs", "parallel", "npx", "bunx", "coproc", "watch", "if", "then", "do", "while"}

_hook_running = False  # True inside the three hook modes: they never honor SOFTWARE_FACTORY_HOME

# ---- never list (D-8): checked before the ledger on every request ------------------------------------------------

GIT = r"\bgit(?:\s+(?:-C\s+\S+|-c\s+\S+|--?[\w=./-]+))*\s+"
GH = r"\bgh(?:\s+(?:(?:-R|--repo)[\s=]\S+|--?[\w-]+))*\s+"
CMD = r"(?:^|[;&|(`\n]|\$\()\s*(?:rtk\s+)?"
EXTERNAL = "irreversible or external (contract rule 9.7)"
LOCAL = "a local destructive action (contract rule 9.12)"
MACHINE = "a command that touches credentials, identity, messages or the machine"
BASH_NEVER = [(re.compile(pattern), why) for pattern, why in [
    (GIT + r"(?:push|tag|rebase|filter-branch|filter-repo|update-ref|replace|send-email|imap-send)\b", EXTERNAL),
    (GIT + r"commit\b[^\n]*--amend", EXTERNAL),
    (GIT + r"reflog\s+expire", EXTERNAL),
    (GIT + r"(?:clean|reset\b[^\n]*--hard|stash\s+(?:drop|clear)|worktree\s+remove\b[^\n]*--force)", LOCAL),
    (GIT + r"branch\b[^\n]*\s-\w*D", LOCAL),
    (GH + r"pr\s+(?:merge|create|close)\b", EXTERNAL),
    (GH + r"(?:release|secret|variable|auth|ssh-key|gpg-key)\b", EXTERNAL),
    (GH + r"gist\s+(?!view\b|list\b|clone\b)\w", EXTERNAL),
    (r"\bgit\b[^\n]*--(?:upload-pack|receive-pack|exec)\b", MACHINE),
    (GH + r"repo\s+(?!view\b|list\b|clone\b)\w", EXTERNAL),
    (GH + r"[\w-]+\s+delete\b", EXTERNAL),
    (GH + r"api\b[^\n]*(?:\s-X|--method|\s-f\b|\s-F\b|--field|--raw-field|--input|graphql)", EXTERNAL),
    (r"\b(?:terraform|tofu)\b[^\n]*\b(?:apply|destroy|state\s+(?:push|rm|mv))\b", EXTERNAL),
    (r"\bkubectl\b[^\n]*\bapply\b|\bhelm\b[^\n]*\bupgrade\b", EXTERNAL),
    (r"\b(?:firebase|gcloud|cf|vercel|netlify|wrangler|flyctl|fly)\b[^\n]*\b(?:deploy|publish)\b|--prod\b", EXTERNAL),
    (r"\bgcloud\b[^\n]*\b(?:auth|secrets|iam|billing|ssh|scp)\b|\bsupabase\b[^\n]*\bdelete\b", EXTERNAL),
    (r"\b(?:npm|pnpm|yarn)\b[^\n]*\bpublish\b|\bdocker\b[^\n]*\bpush\b", EXTERNAL),
    (CMD + r"rm\b[^\n;&|]*\s-\w*[rR]|" + CMD + r"rm\b[^\n;&|]*--recursive", LOCAL),
    (CMD + r"(?:sudo|security|ssh|scp|ssh-keygen|crontab|launchctl|osascript|open|mail|sendmail|stripe|printenv)\b",
     MACHINE),
    (CMD + r"env\s*(?:$|[;&|)])", MACHINE),
    (CMD + r"(?:curl|wget)\b[^\n;&|]*\s(?:-[dFXTu]\S*|--data\S*|--form\S*|--request\S*|--upload-file\S*|--post-\S*"
           r"|--json\S*|--user\S*)(?:[\s=]|$)", "a request that sends data (contract rule 9.7)"),
]]
# Words after the program name that make a gcloud or firebase request never, as a word or a - or : part of one.
CLOUD_NEVER_WORDS = {
    "gcloud": {"auth", "secrets", "iam", "billing", "ssh", "scp", "deploy", "publish", "delete"},
    "firebase": {"deploy", "publish", "delete", "remove", "set"},
}
CREDENTIALS = re.compile(
    r"(?:^|[/\s'\"=])\.env(?:[.\s'\"]|$)|/\.ssh/|/\.aws/|/\.netrc|/\.npmrc|/\.pypirc|/\.docker/config\.json"
    r"|\.config/gcloud|/gcloud/|\.config/gh/|\.config/git/|(?:^|[/\s'\"=])\.(?:kube|gnupg)/|id_(?:rsa|ed25519|ecdsa)|\.(?:pem|key|p12|keystore)\b"
    r"|credential|secret|token|password|passwd|apikey|api_key|authorization|bearer|\bgh[po]_|\bxox[a-z]-|\bsk-", re.I)
PROTECTED = re.compile(
    r"settings(?:\.local)?\.json|managed-settings|hooks\.json|\.mcp\.json|(?:^|[/\s'\"])(?:CLAUDE|AGENTS)\.md"
    r"|(?:^|[/\s'\"])\.git(?:/|\s|$)|\.github/workflows/|\.claude/(?!worktrees(?:/|\b))"
    r"|\.software-factory/(?:approvals|overlay)")
MCP_SENDS = re.compile(r"send|reply|forward|draft|post|publish|share|invite|delete|remove|merge|push|release|deploy"
                       r"|pay|charge|refund|transfer|purchase|create_event|update_event"
                       r"|trash|erase|drop|truncate|destroy|wipe|execute|exec|eval|run", re.I)
NEVER_TOOLS = {"AskUserQuestion", "ExitPlanMode"}
NEVER_MODES = {"plan", "dontAsk", "bypassPermissions"}
RULE_GROUPS = {"Write": "Edit", "NotebookEdit": "Edit", "Glob": "Read", "Grep": "Read"}
FILE_TOOLS = {"Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path", "Read": "file_path"}
PATH_TOOLS = {"Glob": "path", "Grep": "path"}
EDIT_TOOLS = {"Edit", "Write", "NotebookEdit"}
# Files and folders whose edit runs code later (Team Lead Q1): an edit always prompts and is never recorded.
BUILD_FILES = {"package.json", "Makefile", "makefile", "GNUmakefile", "justfile", "Taskfile.yml", "Rakefile", ".envrc",
               "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "pyproject.toml", "setup.py", "setup.cfg",
               "tox.ini", "noxfile.py", "conftest.py", "Cargo.toml", "build.rs", "build.gradle", "build.gradle.kts",
               "pom.xml", ".pre-commit-config.yaml", ".gitmodules"}
BUILD_FOLDERS = {".husky", ".githooks", ".devcontainer", ".vscode", "scripts"}

# ---- state ---------------------------------------------------------------------------------------------------------


class Unsafe(Exception):
    """A state folder or file is a link, is not yours, or is writable by others: the ledger is not trusted."""


def home_dir():
    """The account database home, not $HOME (a project env block can change $HOME)."""
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def state_dir():
    """Hook modes: always <account home>/.software-factory. Owner commands: $SOFTWARE_FACTORY_HOME when it is not
    home, the root or inside a git work tree, else the same default."""
    default = home_dir() / ".software-factory"
    chosen = os.environ.get("SOFTWARE_FACTORY_HOME")
    if _hook_running or not chosen:
        return default
    real = Path(os.path.realpath(chosen))
    homes = {Path(os.path.realpath(home_dir())), Path(os.path.realpath(Path.home()))}
    unsafe = real in homes or real == Path(real.anchor) or any(
        (folder / ".git").exists() for folder in (real, *real.parents))
    return default if unsafe else Path(chosen)


def check_entry(path, want_dir):
    """True when path exists and is a plain folder or file of the current user with no group or other write bit,
    False when it is missing. Anything else (a link, another owner, a loose mode) raises Unsafe."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return False
    is_kind = stat.S_ISDIR if want_dir else stat.S_ISREG
    if not is_kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
        raise Unsafe(f"refusing {path}: it must be a plain {'folder' if want_dir else 'file'} owned by you with no "
                     "group or other write bit")
    return True


def approvals_dir():
    state = state_dir()
    check_entry(state, True)
    check_entry(state / "approvals", True)
    return state / "approvals"


def ensure_dirs(folder):
    """Create folder and the folders between it and the state folder, each private to the user."""
    state = state_dir()
    for part in reversed([p for p in (folder, *folder.parents) if p == state or state in p.parents]):
        if not check_entry(part, True):
            part.mkdir(mode=0o700)


def read_safe(path):
    check_entry(path, False)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd) as handle:
        return handle.read()


def append_json(path, row):
    ensure_dirs(path.parent)
    check_entry(path, False)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(json.dumps(row, sort_keys=True) + "\n")


def read_rows(path):
    try:
        lines = read_safe(path).splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def ledger_path():
    return approvals_dir() / "ledger.jsonl"


def pending_path(session_id):
    folder = approvals_dir() / "pending"
    check_entry(folder, True)
    return folder / (re.sub(r"[^\w.-]", "_", str(session_id or "none")) + ".jsonl")


def read_settings(enabled_only=True):
    try:
        data = json.loads(read_safe(approvals_dir() / "settings.json"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return data if data.get("enabled") is True or not enabled_only else None


def deny_write_entries():
    """The sandbox.filesystem.denyWrite strings of the user settings and the managed settings. Project settings are not
    read: an agent can edit them, so a line there proves nothing."""
    files = [home_dir() / ".claude" / "settings.json"]
    for base in MANAGED_DIRS:
        files += [base / "managed-settings.json", *sorted((base / "managed-settings.d").glob("*.json"))]
    entries = []
    for file in files:
        try:
            listed = json.loads(file.read_text())["sandbox"]["filesystem"]["denyWrite"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        entries += [e for e in listed if isinstance(e, str)] if isinstance(listed, list) else []
    return entries


def covers(entry, folder):
    """True when a denyWrite entry (an absolute path or ~/...) is the folder or one of its parents."""
    entry = str(home_dir()) + entry[1:] if entry.startswith("~/") else entry[1:] if entry.startswith("//") else entry
    if not os.path.isabs(entry):
        return False
    prefix = os.path.realpath(entry).rstrip(os.sep)
    real = os.path.realpath(folder)
    return real == prefix or real.startswith(prefix + os.sep)


def unguarded_folders():
    """The ledger folders (approvals) that the user settings do not deny to a sandboxed Bash call. A sandboxed
    agent that can write the ledger can forge an approval, so the hook does nothing until this list is empty."""
    entries, state = deny_write_entries(), state_dir()
    return [state / name for name in GUARDED_FOLDERS if not any(covers(entry, state / name) for entry in entries)]


def deny_write_lines():
    """The exact settings text that `on` prints: the guarded folders, written with ~ when they are under the home."""
    home, shown = str(home_dir()), []
    for name in GUARDED_FOLDERS:
        folder = str(state_dir() / name)
        shown.append("~" + folder[len(home):] if folder.startswith(home + os.sep) else folder)
    return f'"sandbox": {{"filesystem": {{"denyWrite": {json.dumps(shown)}}}}}'


def is_plugin_copy():
    here = os.path.abspath(__file__)
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    return "/plugins/cache/" in here or bool(root and here.startswith(os.path.abspath(root) + os.sep))


def is_factory_agent(payload):
    return str(payload.get("agent_type") or "").startswith(FACTORY_PREFIX)


def in_factory_project(cwd):
    folder = Path(cwd)
    return any((parent / MARKER).is_file() for parent in (folder, *folder.parents))


def in_scope(payload, settings):
    """False when this copy is not the named runner, or scope is `factory` outside a factory context."""
    if settings.get("runner", "plugin") != ("plugin" if is_plugin_copy() else "user"):
        return False
    if settings.get("scope") == "all":
        return True
    return is_factory_agent(payload) or in_factory_project(str(payload.get("cwd") or os.getcwd()))


def shape_id(shape):
    return hashlib.sha256(json.dumps(shape, sort_keys=True).encode()).hexdigest()[:12]


def active_shapes(rows):
    """{shape_id: {shape, first, last_auto, autos}} for shapes with an approved row and no later revoked row."""
    active = {}
    for row in rows:
        sid, event = row.get("shape_id"), row.get("event")
        if event == "approved":
            active.setdefault(sid, {"shape": row.get("shape"), "first": row.get("ts"), "last_auto": None, "autos": 0})
        elif event == "revoked":
            active.pop(sid, None)
        elif event == "auto" and sid in active:
            active[sid]["last_auto"] = row.get("ts")
            active[sid]["autos"] += 1
    return active


def log_event(event, shp, payload, text):
    append_json(ledger_path(), {
        "ts": time.time(), "event": event, "shape_id": shape_id(shp), "shape": shp,
        "session_id": payload.get("session_id"), "agent_type": payload.get("agent_type") or "main",
        "cwd": payload.get("cwd") or os.getcwd(), "text": text[:TEXT_LIMIT]})


# ---- request shape (what "such a request" means) ----------------------------------------------------------------


class Ineligible(Exception):
    """The request has no safe shape: it is never recorded and never replayed."""


def strip_text(command, prefixes):
    """command without leading transparent prefix words (an `rtk` rewrite, say)."""
    words = command.lstrip().split(None, 1)
    while words and words[0] in prefixes:
        command = words[1] if len(words) > 1 else ""
        words = command.lstrip().split(None, 1)
    return command


def simple_words(text):
    """The words of text when it is exactly one simple command, else None. Stricter than approvals.py's predicate
    (any quoted `$` or backslash also refuses), so the user copy needs no lexer."""
    text = text.strip()
    if not text or any(c in text for c in "$`\\\n"):
        return None
    bare, quote = [], None
    for char in text:
        if quote:
            quote = None if char == quote else quote
        elif char in "'\"":
            quote = char
        else:
            bare.append(char)
    if quote or any(c in "".join(bare) for c in ";&|<>(){}*?[]~#!"):
        return None
    try:
        words = shlex.split(text)
    except ValueError:
        return None
    if not words or ASSIGNMENT.match(words[0]) or os.path.basename(words[0]) in WRAPPERS:
        return None
    return words


def run_git(folder, *args):
    try:
        done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def repo_target(folder):
    """The main checkout of the repo holding folder (a linked worktree maps to it), else dir:<folder>."""
    real = os.path.realpath(folder)
    common = run_git(real, "rev-parse", "--git-common-dir")
    if not common:
        return f"dir:{real}"
    common = os.path.realpath(os.path.join(real, common))
    return os.path.dirname(common) if os.path.basename(common) == ".git" else common


def origin_slug(folder):
    match = ORIGIN.search(run_git(folder, "remote", "get-url", "origin") or "")
    return "/".join(match.groups()).lower() if match else None


def digest(path, limit=DIGEST_LIMIT):
    """SHA-256 of a file of at most limit bytes. Missing, unreadable, a folder or too big: ineligible."""
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit + 1)
    except OSError:
        raise Ineligible("a file that cannot be hashed") from None
    if len(data) > limit:
        raise Ineligible("a file that is too big to hash")
    return hashlib.sha256(data).hexdigest()


def parse_args(args, value_flags):
    """(flag names, positionals, {flag: value}). Values of flags in value_flags are taken; `--x=v` gives `--x`.
    A short value flag with its value glued on (-Rfoo) is ineligible: the value could not be told from a bundle."""
    flags, positionals, values, i = set(), [], {}, 0
    while i < len(args):
        arg, i = args[i], i + 1
        if arg == "--":
            flags.add("--")
            positionals.extend(args[i:])
            break
        if not arg.startswith("-") or arg == "-":
            positionals.append(arg)
            continue
        name, equals, value = arg.partition("=")
        if not equals and name in value_flags:
            if i >= len(args):
                raise Ineligible("a flag without its value")
            value, i = args[i], i + 1
        elif not equals and not arg.startswith("--") and any(len(f) == 2 and arg.startswith(f) for f in value_flags):
            raise Ineligible("a short flag with its value glued on")
        flags.add(name)
        if name in value_flags or equals:
            values.setdefault(name, value)
    return flags, positionals, values


GH_VALUE = {"-R", "--repo", "-X", "--method", "-H", "--header", "-q", "--jq", "-t", "--template", "-f", "-F",
            "--field", "--raw-field", "--input", "--hostname", "-L", "--limit"}
GH_BODY = {"-f", "-F", "--field", "--raw-field", "--input", "--hostname"}
NPM_VALUE = {"--prefix", "-C", "--dir", "--cwd", "-w", "--workspace"}
NPM_FOLDER_FLAGS = ("--prefix", "-C", "--dir", "--cwd")
DOCKER_VALUE = {"--context", "-c", "-H", "--host"}
KUBECTL_VALUE = {"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s", "--server", "--as",
                 "--as-group"}  # each one names a different target or identity
NPM_LOCKS = ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock")
# Programs that load no project-writable code. Outside the sandbox only these may be replayed, and npm only for reads:
# a sandboxed agent can rewrite a Makefile, a conftest or an imported module with no prompt (RT-008 #435).
SANDBOX_OFF_OK = {"gh", "git", "kubectl", "gcloud", "curl"}
NPM_READ_SUBS = {"ls", "list", "outdated", "view", "info"}
TABLE = {  # program: (subcommand words, value flags, flags whose value names the folder)
    "gh": (2, GH_VALUE, ()), "git": (1, set(), ()), "terraform": (1, set(), ()), "docker": (1, DOCKER_VALUE, ()),
    "kubectl": (2, KUBECTL_VALUE, ()), "npm": (1, NPM_VALUE, NPM_FOLDER_FLAGS),
    "pnpm": (1, NPM_VALUE, NPM_FOLDER_FLAGS), "yarn": (1, NPM_VALUE, NPM_FOLDER_FLAGS),
}
NPM_NAMES = {"npm", "pnpm", "yarn"}
ROOTED = {"npm", "pnpm", "yarn", "git", "terraform"}  # a path argument must stay inside the target folder
EXACT_SUBS = {"npm": {"run", "run-script", "test", "ci", "ls", "list", "outdated"}}  # other npm subs keep arguments
EXACT_SUBS["pnpm"] = EXACT_SUBS["yarn"] = EXACT_SUBS["npm"]
# A first word that hides a second one (or a target): the whole word list is the shape.
KEEP_ARGS = {"docker": {"run", "exec", "cp", "rm", "rmi", "kill", "stop", "prune", "remove", "down"},
             "kubectl": {"exec", "run", "cp", "debug", "attach"},
             "git": {"remote", "config", "checkout", "restore", "rm", "reset", "stash", "worktree", "submodule",
                     "branch"}}
TWO_WORD_SUBS = {"docker": {"volume", "network", "container", "image", "system", "builder", "context", "compose",
                            "plugin", "secret", "config", "node", "service", "stack", "swarm", "trust", "manifest",
                            "buildx"},
                 "terraform": {"state", "workspace"}}
DOCKER_DESTRUCTIVE = {"rm", "rmi", "kill", "stop", "prune", "remove", "down"}
CLOUD = {"gcloud": "gcloud-config:{}", "firebase": "firebase-default:{}"}
CLOUD_VALUE = {"--project", "-P"}
SCRIPT_RUNNERS = {"python", "python3", "node", "bash", "sh"}
INLINE_CODE = {"-c", "-e", "-m", "-p", "-i", "--eval", "--command", "-"}
MCP_READ_VERBS = ("get", "list", "read", "search", "find", "fetch", "describe", "view", "show", "count")
MCP_WRITE_WORDS = re.compile(
    r"sql|query|exec|execute|run|eval|shell|command|script|write|create|update|delete|replace|modify|archive|rename"
    r"|remove|insert|upsert|patch|trash|revoke|grant|assign|transfer|publish|deploy|apply|import|upload|install"
    r"|restart|cancel|submit|commit|trigger|dispatch|approve|merge")
MCP_WRITE_PARTS = {"set", "add", "put", "post", "move", "send", "push", "edit", "drop", "kill", "stop", "start", "open",
                   "close", "lock", "mark", "copy", "fork", "sync", "call", "rm", "mv"}  # short, so whole name parts only
MCP_TARGET_KEYS = ("owner", "repo", "org", "organization", "project", "project_id", "workspace", "account", "database",
                   "db", "server", "instance", "environment", "env", "team", "site", "bucket", "region", "host", "url")


def git_split(args):
    """(-C folder or None, the words after git's global options). Any other global option is ineligible."""
    folder, i = None, 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args):
            folder, i = args[i + 1], i + 2
        elif args[i] in ("--no-pager", "-P", "--no-optional-locks"):
            i += 1
        else:
            raise Ineligible("a git global option")
    return folder, args[i:]


def inside(path, cwd, root):
    real = os.path.realpath(os.path.join(cwd, path))
    return real == root or real.startswith(root + os.sep)


def check_paths(positionals, cwd, root):
    """Every path-looking argument must resolve inside the target folder."""
    for word in positionals:
        if (word.startswith(("/", ".")) or os.path.exists(os.path.join(cwd, word))) and not inside(word, cwd, root):
            raise Ineligible("a path outside the target")


def exact_shape(words, cwd):
    return {"sub": words[1:], "flags": [], "target": repo_target(cwd)}


def program_shape(name, words, cwd, env):
    """sub, flags and target for a program in TABLE (gh, git, npm and the like)."""
    count, value_flags, folder_flags = TABLE[name]
    args, folder = words[1:], None
    if name == "git":
        folder, args = git_split(args)
    flags, positionals, values = parse_args(args, value_flags)
    if "--" in flags and name != "git":
        raise Ineligible("--")
    if name == "git" and values:
        return exact_shape(words, cwd)  # --output=x and --upload-pack=x carry a value: only the identical command
    sub = positionals[:count]
    first = sub[:1]
    if name in EXACT_SUBS and first and first[0] not in EXACT_SUBS[name]:
        return exact_shape(words, cwd)
    if name in KEEP_ARGS and first and first[0] in KEEP_ARGS[name]:
        return exact_shape(words, cwd)
    if name == "gh" and (first == ["repo"] or any("://" in p or "github.com" in p for p in positionals)):
        return exact_shape(words, cwd)  # a repo or URL argument names the target: exact, so another one never matches
    if name in NPM_NAMES:
        sub = positionals[:2] if positionals[:1] in (["run"], ["run-script"]) else positionals[:1]
    if name in TWO_WORD_SUBS and first and first[0] in TWO_WORD_SUBS[name]:
        sub = positionals[:2]
    if name == "gh":
        return gh_shape(sub, flags, positionals, values, cwd, env)
    base = os.path.realpath(os.path.join(cwd, next((values[f] for f in folder_flags if f in values), folder or "")))
    if name == "terraform":
        chdir = next((a.partition("=")[2] for a in args if a.startswith("-chdir=")), "")
        base = os.path.realpath(os.path.join(cwd, chdir))
        flags.discard("-chdir")
    if name in ROOTED:
        check_paths(positionals[len(sub):], cwd, base)
    target = repo_target(base) if name in ("git", "docker", "kubectl") else base
    result = {"sub": sub, "flags": sorted(flags), "target": target}
    if name in ("docker", "kubectl"):
        result["opts"] = dict(sorted(values.items()))  # --context, --host and -n name a different target
    return result


def gh_shape(sub, flags, positionals, values, cwd, env):
    if sub[:1] == ["api"]:
        method = (values.get("-X") or values.get("--method") or "GET").upper()
        if method != "GET" or flags & GH_BODY:
            raise Ineligible("a gh api call that is not a plain GET")
        endpoint = re.sub(r"\d+", "{n}", positionals[1] if len(positionals) > 1 else "")
        sub = ["api", "GET", endpoint]
    repo = values.get("-R") or values.get("--repo") or env.get("GH_REPO") or origin_slug(cwd)
    return {"sub": sub, "flags": sorted(flags), "target": (repo or repo_target(cwd)).lower()}


def script_shape(words, cwd):
    """python, node, bash and sh: the script's real path, its content hash and its arguments. Inline code is exact."""
    args = words[1:]
    if any(a in INLINE_CODE for a in args) or not any(not a.startswith("-") for a in args):
        return {"sub": args, "flags": [], "target": repo_target(cwd)}
    script = next(a for a in args if not a.startswith("-"))
    path = os.path.realpath(os.path.join(cwd, script))
    rest = args[:args.index(script)] + [path] + args[args.index(script) + 1:]
    return {"sub": rest, "flags": [], "target": repo_target(cwd), "sha256": digest(path)}


def npm_folder(words, cwd):
    _, _, values = parse_args(words[1:], NPM_VALUE)
    return os.path.realpath(os.path.join(cwd, next((values[f] for f in NPM_FOLDER_FLAGS if f in values), "")))


def cloud_shape(name, words, cwd):
    """gcloud and firebase: every non-flag word is the sub. A flag followed by a bare word could hide a subcommand
    word (--quiet iam ...), so that request is exact. Only --project and -P are taken as the target."""
    args, sub, flags, project, i = words[1:], [], [], None, 0
    default = os.environ.get("CLOUDSDK_CONFIG", "default") if name == "gcloud" else repo_target(cwd)
    target = CLOUD[name].format(default)
    while i < len(args):
        arg, i = args[i], i + 1
        if not arg.startswith("-"):
            sub.append(arg)
            continue
        flag, equals, value = arg.partition("=")
        if flag in CLOUD_VALUE:
            if not equals:
                if i >= len(args):
                    raise Ineligible("a flag without its value")
                value, i = args[i], i + 1
            project = project or value
            continue
        flags.append(flag)
        if not equals and i < len(args) and not args[i].startswith("-"):
            return {"sub": args, "flags": [], "target": target}
    return {"sub": sub, "flags": sorted(flags), "target": project or target}


def excluded_command(command, cwd):
    """True when a sandbox.excludedCommands pattern covers the command (it then runs outside the sandbox), or when a
    settings file cannot be read (so it cannot be told). A plain pattern also covers the commands that extend it."""
    files, _ = settings_sources(cwd)
    for file in files:
        try:
            patterns = json.loads(file.read_text())["sandbox"]["excludedCommands"]
        except (FileNotFoundError, NotADirectoryError, KeyError):
            continue
        except (OSError, ValueError, TypeError):
            return True
        if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
            return True
        for spec in patterns:
            wider = spec.removesuffix("*").removesuffix(":").rstrip() + ":*"
            if bash_rule_matches(spec, [command]) or bash_rule_matches(wider, [command]):
                return True
    return False


def sandbox_enabled(cwd):
    """True only when a user or managed settings file sets sandbox.enabled to true and no source sets anything else.
    Claude Code's default is off, so a missing key, a string like "false" and an unreadable source all count as off
    (RT-008 #445). A project file cannot turn it on: an agent can write it."""
    files, _ = settings_sources(cwd)
    trusted, on = trusted_settings_files(), False
    for file in files:
        try:
            data = json.loads(file.read_text())
        except (FileNotFoundError, NotADirectoryError):
            continue
        except (OSError, ValueError):
            return False
        sandbox = data.get("sandbox") if isinstance(data, dict) else None
        if not isinstance(sandbox, dict) or "enabled" not in sandbox:
            continue
        if sandbox["enabled"] is not True:
            return False
        on = on or file in trusted
    return on


def could_be_git_dir(folder):
    """True when git might take the folder itself as a git dir (RT-008 #462): any HEAD entry (a broken link counts),
    a `commondir` entry, or a `refs` entry that is not a plain folder. Fail closed: no check of objects/."""
    refs = folder / "refs"
    return os.path.lexists(folder / "HEAD") or os.path.lexists(folder / "commondir") or (
        os.path.lexists(refs) and not stat.S_ISDIR(os.lstat(refs).st_mode))


def git_dir_is_plain(words, cwd):
    """True when git, run with these words, uses one real `.git` folder as both git dir and common dir: one -C at most,
    the nearest `.git` a folder that is not a link, with no `commondir` file in it (RT-008 #457). A `.git` file, a
    link or a commondir sends git to a config file elsewhere, which no hash covers."""
    folders = [words[i + 1] for i in range(1, len(words) - 1) if words[i] == "-C"]
    if words.count("-C") > 1 or len(folders) != words.count("-C"):
        return False
    start = Path(os.path.realpath(os.path.join(cwd, *folders)))
    entry = None
    for folder in (start, *start.parents):  # all the way up: git skips an invalid .git and keeps walking (#466)
        if could_be_git_dir(folder):
            return False
        if entry is None and os.path.lexists(folder / ".git"):
            entry = folder / ".git"
    if entry is None:
        return True  # no repo: git fails, it loads no repo config
    return is_valid_git_folder(entry)


def is_valid_git_folder(entry):
    """True for a real `.git` folder (no link) holding a plain HEAD file, objects/ and refs/ folders, no commondir."""
    def kind(name, check):
        try:
            return check(os.lstat(entry / name).st_mode)
        except OSError:
            return False
    return (kind("", stat.S_ISDIR) and kind("HEAD", stat.S_ISREG) and kind("objects", stat.S_ISDIR)
            and kind("refs", stat.S_ISDIR) and not os.path.lexists(entry / "commondir"))


def names_config_file(name, words, cwd):
    """True when the command loads a config or credential file that no hash covers (RT-008 #446)."""
    args = words[1:]
    if name == "kubectl":
        return any(a == "--kubeconfig" or a.startswith("--kubeconfig=") for a in args)
    if name == "curl":
        return any(a == "--config" or a.startswith("--config=") or re.match(r"-[^-]*K", a) for a in args)
    if name == "gcloud":
        return any(a == "--flags-file" or a.startswith("--flags-file=") for a in args)
    return name == "git" and not git_dir_is_plain(words, cwd)


def runs_no_project_code(name, words, cwd):
    """True for a program that loads nothing a sandboxed agent could have rewritten (see SANDBOX_OFF_OK)."""
    if "/" in words[0] or names_config_file(name, words, cwd):
        return False
    if name in NPM_NAMES:
        return (parse_args(words[1:], NPM_VALUE)[1][:1] or [""])[0] in NPM_READ_SUBS
    return name in SANDBOX_OFF_OK


def bash_shape(tool_input, cwd, env, prefixes):
    command = strip_text(str(tool_input.get("command") or ""), prefixes)
    words = simple_words(command)
    if not words:
        return None
    name = os.path.basename(words[0])
    program = os.path.realpath(os.path.join(cwd, words[0])) if "/" in words[0] else words[0]
    off = tool_input.get("dangerouslyDisableSandbox") is True or excluded_command(command, cwd) \
        or not sandbox_enabled(cwd)
    if off and not runs_no_project_code(name, words, cwd):
        raise Ineligible("project code that runs outside the sandbox")
    shp = {"tool": "Bash", "program": program, "sandbox": "off" if off else "on"}
    if name in TABLE:
        shp.update(program_shape(name, words, cwd, env))
        if name in NPM_NAMES:  # pre and post scripts run too, so the whole package.json and the lockfile are hashed
            folder = npm_folder(words, cwd)
            shp["sha256"] = digest(os.path.join(folder, "package.json"))
            shp["locks"] = {lock: digest(os.path.join(folder, lock), LOCK_LIMIT) for lock in NPM_LOCKS
                            if os.path.lexists(os.path.join(folder, lock))}
    elif name in SCRIPT_RUNNERS:
        shp.update(script_shape(words, cwd))
    elif name in CLOUD:
        shp.update(cloud_shape(name, words, cwd))
    else:
        shp.update({"sub": words[1:], "flags": [], "target": repo_target(cwd)})
        if "/" in words[0]:
            shp["sha256"] = digest(program)
    return shp


def file_folder(cwd, raw):
    """The real folder of a file path. A symlinked file, or a link in the folder part that leads elsewhere, is
    ineligible."""
    full = os.path.join(cwd, raw)
    real = os.path.realpath(full)
    if os.path.islink(full) or os.path.dirname(real) != os.path.realpath(os.path.dirname(full)):
        raise Ineligible("a symlinked path")
    return os.path.dirname(real)


def mcp_shape(tool_name, tool_input):
    """A read-verb tool is shaped by its target arguments only. Every other MCP tool is exact: the whole input."""
    name = tool_name.rpartition("__")[2]
    action = name.lower()
    parts = {part.lower() for part in re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", name)}  # snake_case and camelCase
    if action.startswith(MCP_READ_VERBS) and not MCP_WRITE_WORDS.search(action) and not parts & MCP_WRITE_PARTS:
        args = {}
        for key in MCP_TARGET_KEYS:
            if key in tool_input:
                if not isinstance(tool_input[key], (str, int, float, bool, type(None))):
                    raise Ineligible("a target argument that is not a scalar")
                args[key] = tool_input[key]
        return {"tool": tool_name, "args": args}
    blob = json.dumps(tool_input, sort_keys=True, default=str)
    if len(blob) > MCP_INPUT_LIMIT:
        raise Ineligible("an MCP input that is too big")
    return {"tool": tool_name, "input": blob}


def shape(tool_name, tool_input, cwd, env, prefixes=()):
    """The canonical shape of a request, or None when it has no safe shape."""
    try:
        if tool_name == "Bash":
            return bash_shape(tool_input, cwd, env, prefixes)
        if tool_name in FILE_TOOLS:
            return {"tool": tool_name, "folder": file_folder(cwd, str(tool_input.get(FILE_TOOLS[tool_name]) or ""))}
        if tool_name in PATH_TOOLS:
            full = os.path.join(cwd, str(tool_input.get("path") or ""))
            if os.path.islink(full):
                raise Ineligible("a symlinked folder")
            return {"tool": tool_name, "folder": os.path.realpath(full)}
        if tool_name == "WebFetch":
            return {"tool": tool_name, "host": urlsplit(str(tool_input.get("url") or "")).netloc.lower()}
        if tool_name.startswith("mcp__"):
            return mcp_shape(tool_name, tool_input)
        return {"tool": tool_name}
    except Ineligible:
        return None


def describe(shp):
    if shp.get("tool") != "Bash":
        return " ".join([shp["tool"], *(str(v) for k, v in shp.items() if k != "tool")])
    text = " ".join([os.path.basename(shp["program"]), *shp.get("sub", []), *shp.get("flags", [])])
    return f"{text} @ {shp['target']}" + (" (sandbox off)" if shp.get("sandbox") == "off" else "") \
        + (" (content of the entry file only)" if shp.get("sha256") else "")


# ---- never list --------------------------------------------------------------------------------------------------


class GateUnavailable(Exception):
    """gate.py cannot be found, imported or run: a Bash request is then never auto-allowed."""


def load_gate():
    """gate.py as a module (named _sf_gate): next to this file, under CLAUDE_PLUGIN_ROOT, else the newest plugin cache
    copy. The first file found is the one used; if it fails, there is no fall back to an older copy."""
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    cached = sorted((Path.home() / ".claude" / "plugins" / "cache").glob("*/software-factory/*/hooks/gate.py"),
                    key=lambda p: p.stat().st_mtime)
    for candidate in [Path(__file__).resolve().parent / "gate.py", *([Path(root) / "hooks" / "gate.py"] if root else []),
                      *reversed(cached)]:
        if candidate.is_file():
            return import_gate(candidate)
    raise GateUnavailable("no gate.py found")


def import_gate(candidate):
    folder = str(candidate.parent)  # gate imports factory_scope from its own folder
    sys.path.insert(0, folder)
    try:
        spec = importlib.util.spec_from_file_location("_sf_gate", candidate)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception as error:
        raise GateUnavailable(f"gate.py failed to load: {error}") from error
    finally:
        sys.path.remove(folder)


def gate_reason(payload, command, cwd):
    """The gate's first finding for this command, or None. A gate that is missing, will not import or raises is a
    never reason: without it too many shapes collide."""
    try:
        gate = load_gate()
        state = {"env_loaded": False, "remote": False, "text": command, "payload": {**payload, "agent_id": "ledger"}}
        agent = str(payload.get("agent_type") or "").replace(FACTORY_PREFIX, "") if is_factory_agent(payload) else ""
        findings = gate.scan(command, (cwd, agent, state))  # agent_id set: approvals.classify never calls out to gh
    except Exception:
        return "the gate is unavailable"
    return f"{findings[0][2] or 'a gate finding'}" if findings else None


def normalized(command):
    """The command as its words, quotes removed and the program of each simple command reduced to its basename, so
    `"rm" -rf` and `/bin/rm -rf` read like `rm -rf`. None when the lexer cannot read it."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    out, at_program = [], True
    for token in tokens:
        if at_program and "/" in token and not token.startswith("-"):
            token = os.path.basename(token)
        at_program = bool(re.fullmatch(r"[;&|()<>]+", token)) or token in WRAPPERS or token == "rtk"
        out.append(shlex.quote(token) if re.search(r"\s", token) else token)
    return " ".join(out)


def cloud_reason(words):
    for i, word in enumerate(words):
        banned = CLOUD_NEVER_WORDS.get(os.path.basename(word))
        if banned and any(banned & set(re.split(r"[-:=/.]", later.lower())) for later in words[i + 1:]):
            return EXTERNAL
    return None


def bash_never_reason(command):
    words = normalized(command)
    for text in (command, words or ""):
        for pattern, why in BASH_NEVER:
            if pattern.search(text):
                return why
    try:
        return cloud_reason(shlex.split(words or ""))
    except ValueError:
        return None


def request_text(tool_name, tool_input, cwd):
    """The command, path and URL fields of a request (never file contents) with each path also resolved."""
    fields = [str(tool_input[k]) for k in ("command", "file_path", "notebook_path", "path", "url", "pattern")
              if tool_input.get(k)]
    for key in ("file_path", "notebook_path", "path"):
        if tool_input.get(key):
            fields.append(os.path.realpath(os.path.join(cwd, str(tool_input[key]))))
    return " ".join(fields)


def resolved_words(command, cwd):
    """Each non-flag word of a command as an absolute real path (~ expanded), to catch `cp -R approvals` run from
    inside the state folder."""
    try:
        words = shlex.split(command)[1:]
    except ValueError:
        return []
    return [os.path.realpath(os.path.join(cwd, os.path.expanduser(w))) for w in words if not w.startswith("-")]


def build_file_reason(real):
    parts = Path(real).parts
    if os.path.basename(real) in BUILD_FILES or BUILD_FOLDERS & set(parts[:-1]):
        return "a build, hook or script file that runs code later"
    return None


# ---- ask rules (D-8 item 7) ---------------------------------------------------------------------------------------


def settings_sources(cwd):
    """(settings files, project roots): user, managed, and .claude/settings*.json of every folder from cwd up, of the
    main checkout and of CLAUDE_PROJECT_DIR. A --settings file or another inline source cannot be seen."""
    roots = []
    for start in (Path(cwd), Path(os.path.realpath(cwd))):
        roots += [p for p in (start, *start.parents) if p not in roots]
    main = repo_target(cwd)
    extra = [main] if not main.startswith("dir:") else []
    extra += [os.environ["CLAUDE_PROJECT_DIR"]] if os.environ.get("CLAUDE_PROJECT_DIR") else []
    roots += [Path(p) for p in extra if Path(p) not in roots]
    files = trusted_settings_files()
    for root in roots:
        files += [root / ".claude" / "settings.json", root / ".claude" / "settings.local.json"]
    return list(dict.fromkeys(files)), roots


def trusted_settings_files():
    """The user and managed settings files: the ones an agent cannot write."""
    files = [home / ".claude" / "settings.json" for home in (home_dir(), Path.home())]
    for base in MANAGED_DIRS:
        files += [base / "managed-settings.json", *sorted((base / "managed-settings.d").glob("*.json"))]
    return list(dict.fromkeys(files))


def bash_rule_matches(spec, texts):
    prefix_rule = spec.endswith(":*")
    if prefix_rule and any(t.startswith(spec[:-2]) for t in texts):
        return True
    if not prefix_rule and any(fnmatch.fnmatchcase(t, spec) if "*" in spec else t == spec for t in texts):
        return True
    body = spec[:-2] if prefix_rule else spec.rstrip("*") if spec.endswith("*") else spec
    prefix_rule = prefix_rule or body != spec
    try:
        rule_words = shlex.split(body)
        command_words = [shlex.split(t) for t in texts]
    except ValueError:
        return True
    rule_words[:1] = [os.path.basename(w) for w in rule_words[:1]]
    for words in command_words:
        words[:1] = [os.path.basename(w) for w in words[:1]]
        if (words[:len(rule_words)] if prefix_rule else words) == rule_words:
            return True
        if "*" in body and fnmatch.fnmatchcase(" ".join(words), spec):
            return True
    return False


def file_rule_matches(spec, candidates, roots):
    """An Edit or Read rule against the request path, as given and as resolved. `./x` and `x` are relative to a
    project root, `//x` is absolute, `~/x` is home, `/x` is relative to a project root (gitignore style)."""
    if spec.startswith("//"):
        patterns = [spec[1:]]
    elif spec.startswith("~/"):
        patterns = [os.path.expanduser(spec)]
    else:
        relative = spec[2:] if spec.startswith("./") else spec.lstrip("/")
        patterns = [relative, *(os.path.join(str(root), relative) for root in roots), "*" + spec.lstrip("/*")]
        patterns += [spec] if spec.startswith("/") else []
    patterns = [p.replace("**", "*") for p in patterns]
    names = [*candidates, *(os.path.relpath(c, str(root)) for c in candidates for root in roots)]
    return any(fnmatch.fnmatchcase(name, pattern) for name in names for pattern in patterns)


def rule_matches(rule, payload, texts, candidates, roots):
    """True when one `ask` rule covers the request. A rule that cannot be read counts as a match."""
    parsed = re.fullmatch(r"([^()]+?)(?:\((.*)\))?", str(rule).strip(), re.S)
    if not parsed:
        return True
    tool, spec = parsed.groups()
    name = payload.get("tool_name", "")
    if not (RULE_GROUPS.get(tool, tool) == RULE_GROUPS.get(name, name) or (tool.startswith("mcp__") and name.startswith(tool))):
        return False
    if spec is None:
        return True
    if name == "Bash":
        return bash_rule_matches(spec, texts)
    if name == "WebFetch" and spec.startswith("domain:"):
        host = (urlsplit(str((payload.get("tool_input") or {}).get("url") or "")).hostname or "").lower()
        domain = spec[len("domain:"):].lower()
        return host == domain or host.endswith("." + domain)
    if candidates is None:
        return True
    return file_rule_matches(spec, candidates, roots)


def ask_rule_reason(payload, command, prefixes):
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = str(payload.get("cwd") or os.getcwd())
    path = next((str(tool_input[k]) for k in (*FILE_TOOLS.values(), "path") if tool_input.get(k)), None)
    candidates = None if path is None else list(dict.fromkeys(
        [os.path.normpath(os.path.join(cwd, path)), os.path.realpath(os.path.join(cwd, path))]))
    files, roots = settings_sources(cwd)
    texts = [command, strip_text(command, prefixes)]
    for file in files:
        try:
            raw = file.read_text()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return f"an unreadable settings file ({file.name}), so an ask rule may apply"
        try:
            rules = json.loads(raw)["permissions"]["ask"]
        except KeyError:
            continue
        except (ValueError, TypeError):
            return f"an unreadable settings file ({file.name}), so an ask rule may apply"
        if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
            return f"an ask list that cannot be read ({file.name}), so an ask rule may apply"
        if any(rule_matches(rule, payload, texts, candidates, roots) for rule in rules):
            return "matches one of your own ask rules"
    return None


def never_reason(payload, prefixes=()):
    """Why this request is never auto-allowed (and never recorded), or None."""
    tool_name = str(payload.get("tool_name") or "")
    tool_input = payload.get("tool_input") if isinstance(payload.get("tool_input"), dict) else {}
    cwd = str(payload.get("cwd") or os.getcwd())
    if payload.get("permission_mode") in NEVER_MODES or os.environ.get("RETRO_HEADLESS") \
            or str(payload.get("agent_type") or "").endswith("retro"):
        return "plan, dontAsk, bypass or retro session: always the owner"
    if tool_name in NEVER_TOOLS:
        return "a question or plan approval only the owner can answer"
    command = strip_text(str(tool_input.get("command") or ""), prefixes) if tool_name == "Bash" else ""
    if tool_name == "Bash":
        why = bash_never_reason(command)
        if why:
            return why
        why = gate_reason(payload, command, cwd)
        if why:
            return f"the gate asks: {why}"
    text = request_text(tool_name, tool_input, cwd)
    if CREDENTIALS.search(text):
        return "credentials or secrets"
    state = state_dir()
    protected_text = " ".join([text, *resolved_words(command, cwd)]) if tool_name == "Bash" else text
    if PROTECTED.search(protected_text) or re.search(re.escape(str(state)) + r"/(?:approvals|overlay)(?:/|\b)", text) \
            or any(w == str(state) or w.startswith(str(state) + os.sep) for w in resolved_words(command, cwd)):
        return "agent, Claude, git or CI settings"
    homes = {os.path.realpath(home) for home in (Path.home(), home_dir())}
    path = next((str(tool_input[k]) for k in (*FILE_TOOLS.values(), "path") if tool_input.get(k)), None)
    real = os.path.realpath(os.path.join(cwd, path)) if path else None
    home_pattern = "|".join(["~", r"\$HOME", *(re.escape(h) for h in homes)])
    if (real and os.path.dirname(real) in homes and os.path.basename(real).startswith(".")) or re.search(
            r"(?:" + home_pattern + r")/\.[^/\s'\"]+(?:\s|$|['\"])", command):
        return "a dotfile in your home folder"
    if tool_name in EDIT_TOOLS and real and build_file_reason(real):
        return build_file_reason(real)
    if tool_name.startswith("mcp__") and MCP_SENDS.search(tool_name.rpartition("__")[2]):
        return "an MCP tool that sends, shares, deletes, runs or pays"
    return ask_rule_reason(payload, command, prefixes)


# ---- hook modes ---------------------------------------------------------------------------------------------------


def request_key(payload, prefixes):
    tool_input = dict(payload.get("tool_input") or {})
    if isinstance(tool_input.get("command"), str):
        tool_input["command"] = strip_text(tool_input["command"], prefixes)
    blob = json.dumps([payload.get("session_id"), payload.get("agent_id"), payload.get("tool_name"), tool_input],
                      sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def request_label(payload, prefixes):
    tool_input = payload.get("tool_input") or {}
    value = tool_input.get("command") or tool_input.get("file_path") or tool_input.get("url") \
        or tool_input.get("path") or payload.get("tool_name")
    return strip_text(str(value), prefixes) if payload.get("tool_name") == "Bash" else str(value)


def context(payload, prefixes, risk, shp, active):
    """A pass-through output: a systemMessage with the context the owner needs, no decision. The agent's own words
    come last, quoted and on one line, so they cannot pass for one of the hook's fields."""
    tool_input = payload.get("tool_input") or {}
    role = str(payload.get("agent_type") or "").replace(FACTORY_PREFIX, "") or "main session"
    close = [(sum(shp.get(k) == v for k, v in meta["shape"].items()), meta) for meta in active.values()
             if shp and meta["shape"].get("tool") == shp.get("tool") and meta["shape"].get("program") == shp.get("program")]
    earlier = "none"
    if close:
        best = max(close, key=lambda pair: pair[0])[1]
        earlier = f"{describe(best['shape'])}, {time.strftime('%Y-%m-%d', time.localtime(best['first']))}"
    target = (shp or {}).get("target") or (shp or {}).get("folder") or (shp or {}).get("host") or "unknown"
    tail = f" Answering yes records shape {shape_id(shp)}; revoke with approvals-ledger revoke {shape_id(shp)}." if shp else ""
    label = " ".join(request_label(payload, prefixes).split())[:TEXT_LIMIT]
    said = " ".join(str(tool_input.get("description") or "no reason given").split()).replace('"', "'")[:150]
    message = (f"Software Factory approvals: {role} asks for {payload.get('tool_name')}: {label}. "
               f"Target: {target}. Risk: {risk}. Closest earlier yes: {earlier}.{tail} The agent wrote: \"{said}\"")
    return {"systemMessage": message[:MESSAGE_LIMIT]}


def deny(label):
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {
        "behavior": "deny", "message": ROUTE_MESSAGE.format(what=label), "interrupt": False}}}


def allow():
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}


def decide(payload):
    """The PermissionRequest output for one request, or None for silence. The only place that answers allow, and
    only after the never list said no and the shape matched an active approval."""
    settings = read_settings()
    if not settings or not in_scope(payload, settings) or unguarded_folders():
        return None
    prefixes = tuple(settings.get("strip_prefixes") or ())
    why = never_reason(payload, prefixes)
    active = active_shapes(read_rows(ledger_path()))
    if why:
        return context(payload, prefixes, why, None, active)
    cwd = str(payload.get("cwd") or os.getcwd())
    shp = shape(str(payload.get("tool_name") or ""), payload.get("tool_input") or {}, cwd, os.environ, prefixes)
    label = request_label(payload, prefixes)
    if shp and shape_id(shp) in active:
        log_event("auto", shp, payload, label)
        return allow()
    if payload.get("agent_id") and is_factory_agent(payload):
        return deny(label)
    if shp:
        append_json(pending_path(payload.get("session_id")), {
            "ts": time.time(), "key": request_key(payload, prefixes), "shape": shp, "text": label[:TEXT_LIMIT]})
    return context(payload, prefixes, "new kind of request", shp, active)


def consume_pending(path, key, everything=False):
    """Remove and return the fresh pending row with this key (all of them when everything); older rows are dropped."""
    check_entry(path, False)
    with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), "r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        rows = []
        for line in handle.read().splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        fresh = [r for r in rows if isinstance(r, dict) and time.time() - r.get("ts", 0) < PENDING_TTL]
        hits = [r for r in fresh if r.get("key") == key]
        hit = hits[-1] if hits else None
        fresh = [r for r in fresh if r not in (hits if everything else hits[-1:])]
        handle.seek(0)
        handle.truncate()
        handle.write("".join(json.dumps(r) + "\n" for r in fresh))
    return hit


def record_ran(payload):
    """A tool ran after a pass-through: the owner said yes. Returns early, touching nothing, with no pending file."""
    path = pending_path(payload.get("session_id"))
    if not os.path.lexists(path):
        return
    settings = read_settings()
    if not settings or not in_scope(payload, settings) or unguarded_folders():
        return
    hit = consume_pending(path, request_key(payload, tuple(settings.get("strip_prefixes") or ())))
    if hit and shape_id(hit["shape"]) not in active_shapes(read_rows(ledger_path())):
        log_event("approved", hit["shape"], payload, hit.get("text", ""))


def clear_pending(payload):
    """PreToolUse: forget a pending row for this exact input. Runs even when the feature is off or out of scope."""
    path = pending_path(payload.get("session_id"))
    if not os.path.lexists(path):
        return
    settings = read_settings(enabled_only=False) or {}
    consume_pending(path, request_key(payload, tuple(settings.get("strip_prefixes") or ())), everything=True)


def run_hook(mode):
    global _hook_running
    _hook_running = True
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            return
        if mode == "request":
            out = decide(payload)
            if out:
                print(json.dumps(out))
        elif mode == "clear":
            clear_pending(payload)
        else:
            record_ran(payload)
    except Exception:  # silence: the owner gets the stock prompt
        pass
    finally:
        _hook_running = False


# ---- owner commands -------------------------------------------------------------------------------------------------


def day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else "-"


def cmd_list(_):
    print(f"approval-ledger version {VERSION}")
    for sid, meta in active_shapes(read_rows(ledger_path())).items():
        print(f"{sid}  {describe(meta['shape'])}  approved {day(meta['first'])}  last auto {day(meta['last_auto'])}"
              f"  auto uses {meta['autos']}")
    return 0


def cmd_revoke(args):
    active = active_shapes(read_rows(ledger_path()))
    chosen = list(active) if args.id == "all" else [args.id] if args.id in active else []
    if not chosen:
        print(f"no active approval with id {args.id}", file=sys.stderr)
        return 1
    for sid in chosen:
        log_event("revoked", active[sid]["shape"], {"session_id": "cli", "agent_type": "owner"}, "")
        print(f"revoked {sid}")
    return 0


def cmd_log(args):
    cutoff = time.time() - args.days * 86400
    autos = [r for r in read_rows(ledger_path()) if r.get("event") == "auto" and r.get("ts", 0) >= cutoff]
    for row in sorted(autos, key=lambda r: r["ts"], reverse=True):
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(row["ts"]))
        print(f"{stamp}  {row['shape_id']}  {row.get('agent_type')}  {row.get('text')}")
    return 0


def cmd_on(args):
    folder = approvals_dir()
    ensure_dirs(folder)
    settings = {"enabled": True, "scope": args.scope, "runner": args.runner, "strip_prefixes": args.strip_prefix}
    temp = folder / f".settings.{os.getpid()}.tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        handle.write(json.dumps(settings, indent=2) + "\n")
    os.replace(temp, folder / "settings.json")
    print(f"approvals ledger on ({args.scope}, runner {args.runner})")
    print("Also add the PreToolUse hook `approval_ledger.py clear` (empty matcher) to the same settings file.")
    if unguarded_folders():
        print("The hook stays inert until your user settings (~/.claude/settings.json) deny sandbox writes to the ledger.")
        print(f"Add this to that file (or add the path to your existing sandbox.filesystem.denyWrite):\n  {deny_write_lines()}")
    else:
        print("Sandbox write deny lines for the ledger: present.")
    print("Not seen: ask rules passed with --settings. A WebFetch yes covers the whole host.")
    return 0


def cmd_off(_):
    try:
        os.unlink(approvals_dir() / "settings.json")  # never follows a link
    except FileNotFoundError:
        pass
    print("approvals ledger off")
    return 0


def cmd_check(args):
    """approved <id> (exit 0), new (exit 1) or never: <reason> (exit 2). Reads the ledger; ignores the on switch."""
    cwd = os.getcwd()
    if args.tool:
        payload = {"tool_name": args.tool, "tool_input": {"file_path": args.path or ""}, "cwd": cwd}
    else:
        words = [w for w in args.command if w != "--"]
        payload = {"tool_name": "Bash", "tool_input": {"command": words[0] if len(words) == 1 else shlex.join(words)},
                   "cwd": cwd}
    settings = read_settings() or {}
    prefixes = tuple(settings.get("strip_prefixes") or ())
    print(f"approval-ledger version {VERSION}", file=sys.stderr)
    print("sandbox write deny lines for the ledger: " + ("missing, so the hook is inert (run `on` for the lines)"
                                                         if unguarded_folders() else "present"), file=sys.stderr)
    print("sandbox: " + ("on" if sandbox_enabled(cwd) else "off (not enabled in user or managed settings)"),
          file=sys.stderr)
    why = never_reason(payload, prefixes)
    if why:
        print(f"never: {why}")
        return 2
    shp = shape(payload["tool_name"], payload["tool_input"], cwd, os.environ, prefixes)
    if shp and shape_id(shp) in active_shapes(read_rows(ledger_path())):
        print(f"approved {shape_id(shp)}")
        return 0
    print("new")
    return 1


def build_parser():
    parser = argparse.ArgumentParser(prog="approval-ledger")
    sub = parser.add_subparsers(dest="command_name", required=True)
    sub.add_parser("list").set_defaults(run=cmd_list)
    revoke = sub.add_parser("revoke")
    revoke.add_argument("id")
    revoke.set_defaults(run=cmd_revoke)
    log = sub.add_parser("log")
    log.add_argument("--days", type=int, default=7)
    log.set_defaults(run=cmd_log)
    on = sub.add_parser("on")
    on.add_argument("--scope", choices=("all", "factory"), default="factory")
    on.add_argument("--runner", choices=("user", "plugin"), default="plugin")
    on.add_argument("--strip-prefix", action="append", default=[])
    on.set_defaults(run=cmd_on)
    sub.add_parser("off").set_defaults(run=cmd_off)
    check = sub.add_parser("check")
    check.add_argument("--tool")
    check.add_argument("--path")
    check.add_argument("command", nargs=argparse.REMAINDER)
    check.set_defaults(run=cmd_check)
    return parser


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] in (["request"], ["ran"], ["clear"]):
        run_hook(argv[0])
        return 0
    args = build_parser().parse_args(argv)
    try:
        return args.run(args)
    except Unsafe as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
