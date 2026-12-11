"""PermissionRequest hook: answers the permission dialog for routine non-prod Bash work on the owner's behalf.

The owner's rule (2026-12-11): nothing asks except a production change, deleting or transferring an issue, deleting a
repo, a foreign repo, or deleting main, develop or a prod branch. gate.py and approvals.py already encode it as
PreToolUse hooks, but a dialog still opens when settings have no allow rule or a command retries outside the sandbox.

gate.py was written so its silence meant "the sandbox and the owner's dialog still decide". Here silence becomes an
allow, possibly outside the sandbox, so this hook adds its own checks first (security review T-COS-1):
- the session folder is inside a Software Factory project, and every `git -C` folder is that project or one of its
  worktrees (B1, M1);
- no Bash ask rule of the user or the project matches (m3);
- no git flag that runs other code (B2), and for push, fetch, pull or any request with the sandbox off, a repo with no
  hook and no config key that runs a program (B2);
- a push goes to origin, and every origin push URL is under a trusted owner (M1);
- no local move or delete of a protected branch (m1);
- every file gh reads is a regular project or scratch file, never a dotfile or stdin (B3);
- no `gh --hostname`, GH_HOST or GH_ENTERPRISE_TOKEN (M3).
Then gate.py and approvals.py, run on the same command, must both stay silent (or allow). Everything else prints
nothing, so the owner's normal prompt opens. Any fault prints nothing. Kill switch: the file <state home>/cos-approve-off.

Every call is logged to <state home>/attention/prompts.jsonl: the shape (fixed words only), never the command.
"""

import fnmatch
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from approval_ledger import allow, home_dir  # noqa: E402
from approvals import single_simple_command  # noqa: E402
from factory_scope import factory_roots  # noqa: E402
import gate  # noqa: E402

HOOKS = Path(__file__).resolve().parent
HOOK_TIMEOUT = 5
GIT_TIMEOUT = 5
OFF_FILE = "cos-approve-off"
GIT_SUBS = {"add", "commit", "fetch", "pull", "switch", "checkout", "branch", "tag", "push", "merge", "rebase",
            "restore", "rm", "mv", "status", "log", "diff", "show", "rev-parse"}
GIT_SUB_SUBS = {"worktree": {"add", "remove", "prune", "list"}, "stash": {"push", "apply", "list", "show"}}
GH_SUBS = {"issue", "pr", "label", "project", "api", "search"}
GH_SUB_SUBS = {"release": {"create", "edit", "view", "list"}, "run": {"view", "list", "watch"}, "repo": {"view"}}
GH_REPO_FLAGS = ("-R", "--repo")
GH_FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")
API_METHODS = {"GET", "POST", "PATCH", "PUT", "DELETE"}
SHAPE_WORDS = ({"git", "gh", "bash", "complex", "unknown", "other"} | GIT_SUBS | set(GIT_SUB_SUBS) | GH_SUBS
               | set(GH_SUB_SUBS) | API_METHODS | set().union(*GIT_SUB_SUBS.values(), *GH_SUB_SUBS.values()))

# git options that run another program or read a template (B2). git accepts any unambiguous prefix of a long option,
# so a word that is a prefix of one of these counts as it.
GIT_REFUSED_LONG = ("--config-env", "--exec", "--exec-path", "--upload-pack", "--receive-pack", "--strategy",
                    "--gpg-sign", "--ext-diff", "--textconv", "--template")
# Short letters with that meaning only in these subcommands (`git status -s` and `git log -S` are harmless).
GIT_REFUSED_SHORT = {"rebase": {"x", "s", "S"}, "merge": {"s", "S"}, "pull": {"s", "S"}, "commit": {"S"}}
NETWORK_SUBS = {"push", "fetch", "pull"}
JUDGED_SCOPES = {"local", "worktree", "command"}  # global and system config is the owner's and outside the sandbox
EXEC_CONFIG = re.compile(
    r"core\.(hookspath|fsmonitor|sshcommand|pager|editor|gitproxy)|sequence\.editor|diff\.external|.+\.textconv"
    r"|diff\..+\.command|merge\..+\.driver|gpg\.program|gpg\..+\.program|filter\..+\.(clean|smudge|process)"
    r"|alias\..+|remote\..+\.(uploadpack|receivepack)", re.S)
CREDENTIAL_HELPER = re.compile(r"credential(\..+)?\.helper", re.S)
SAFE_HELPER = re.compile(r"|osxkeychain|store|cache|!gh auth git-credential|!\S*/gh auth git-credential")
BRANCH_MOVE_LONG = ("--force", "--delete", "--move", "--copy")
BRANCH_MOVE_SHORT = set("fDdMmCc")
FORCE_CREATE = {"checkout": ("-B", None), "switch": ("-C", "--force-create")}

GH_FILE_FLAGS = ("--body-file", "--notes-file", "--input")
GH_SHORT_FILE_GROUPS = {"issue", "pr", "release"}  # there -F is --body-file or --notes-file
GH_SHORT_F = re.compile(r"-[A-Za-z]*F(.*)", re.S)
RELEASE_VALUE_FLAGS = {"-n", "--notes", "-t", "--title", "--target", "--discussion-category", "--notes-start-tag",
                       "-F", "--notes-file", "-R", "--repo"}
GH_HOST_ENV = ("GH_HOST", "GH_ENTERPRISE_TOKEN")
ALLOWED_DOT_PARTS = {".software-factory-tmp"}


def state_home():
    """Always <account home>/.software-factory: a hook never honors SOFTWARE_FACTORY_HOME."""
    return home_dir() / ".software-factory"


def user_settings():
    return home_dir() / ".claude" / "settings.json"


def scratch_roots():
    """Claude Code's per-user temp folder; it holds every session scratchpad."""
    uid = os.getuid()
    return {Path(os.path.realpath(f"/tmp/claude-{uid}")), Path(os.path.realpath(f"/private/tmp/claude-{uid}"))}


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
        rest = gh_args(words)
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


def gh_args(words):
    """The gh words after the program and a leading -R/--repo pair."""
    rest = words[1:]
    return rest[2:] if rest[:1] and rest[0] in GH_REPO_FLAGS and len(rest) >= 2 else rest


def api_method(args):
    for i, arg in enumerate(args):
        if arg in ("-X", "--method") and i + 1 < len(args):
            return args[i + 1].upper()
        if arg.startswith("--method="):
            return arg.split("=", 1)[1].upper()
        if arg.startswith("-X") and len(arg) > 2:
            return arg[2:].upper()
    return "POST" if any(arg in GH_FIELD_FLAGS for arg in args) else "GET"


def safe_shape(shape):
    """The shape with every word outside the fixed vocabulary replaced by "other" (no private names in reports)."""
    return " ".join(word if word in SHAPE_WORDS else "other" for word in str(shape).split()) or "other"


def inside(path, folders):
    return any(path == folder or folder in path.parents for folder in folders)


def git_lines(repo, *args):
    """stdout lines of `git -C repo args`, or None when git fails or times out (callers fail closed)."""
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.splitlines() if done.returncode == 0 else None


def factory_checkouts(cwd):
    """The factory project folder that holds cwd and its git worktrees (real paths), or an empty set when cwd is in
    no factory project. A workspace folder with projects below it does not count (B1)."""
    here = Path(os.path.realpath(cwd))
    roots = [root for root in factory_roots(here) if inside(here, {root})]
    if not roots:
        return set()
    listed = git_lines(roots[0], "worktree", "list", "--porcelain") or []
    return {roots[0]} | {Path(os.path.realpath(line[len("worktree "):])) for line in listed
                         if line.startswith("worktree ")}


def ask_rule_files(cwd, env, checkouts):
    """The user's settings, then the shared and local settings of the factory checkout holding cwd, of cwd itself and
    of Claude Code's project folder."""
    here = Path(os.path.realpath(cwd))
    projects = {here} | {checkout for checkout in checkouts if inside(here, {checkout})}
    if env.get("CLAUDE_PROJECT_DIR"):
        projects.add(Path(os.path.realpath(env["CLAUDE_PROJECT_DIR"])))
    return [user_settings(), *(p / ".claude" / name for p in sorted(projects)
                               for name in ("settings.json", "settings.local.json"))]


def ask_globs(files):
    """Bash ask rules as globs, read the way retro-scan's load_ask_globs reads them. A missing file has no rules; an
    unreadable one raises, so the request falls to the owner."""
    globs = []
    for path in files:
        try:
            text = path.read_text()
        except FileNotFoundError:
            continue
        rules = (json.loads(text).get("permissions") or {}).get("ask") or []
        for rule in rules:
            if rule == "Bash":
                globs.append("*")
            elif isinstance(rule, str) and rule.startswith("Bash(") and rule.endswith(")"):
                globs.append(rule[5:-1].replace(":*", "*"))
    return globs


def ask_match(command, globs):
    """The first glob that matches a segment of command, as retro-scan's ask_match does, else None."""
    for seg in re.split(r"&&|\|\||;|\|", command):
        seg = re.sub(r"^([A-Za-z_][A-Za-z0-9_]*=\S*\s+)+", "", seg.strip())
        for glob in globs:
            if fnmatch.fnmatchcase(seg, glob):
                return glob
    return None


def long_prefix_of(word, options):
    """True when word (before any "=") is one of options or an unambiguous-looking prefix git would expand to it."""
    name = word.partition("=")[0]
    return name.startswith("--") and len(name) > 2 and any(option.startswith(name) for option in options)


def git_flag_refused(sub, rest):
    """True for a git option that runs another program or a template (B2)."""
    letters = GIT_REFUSED_SHORT.get(sub, set())
    for word in rest:
        if long_prefix_of(word, GIT_REFUSED_LONG):
            return True
        if word.startswith("-") and not word.startswith("--") and set(word[1:]) & letters:
            return True
    return False


def protected(name):
    return bool(gate.PROTECTED_BRANCH.fullmatch(name.removeprefix("refs/heads/")))


def moves_protected_branch(sub, rest):
    """True for a local move or delete of a protected branch (m1): branch -f/-d/-D/-m/-M/-c/-C naming one (or a
    rename of the current branch), checkout -B or switch -C to one, and a fetch or pull refspec that is forced or
    lands on one."""
    if sub == "branch":
        flags = [w for w in rest if w.startswith("-")]
        names = [w for w in rest if not w.startswith("-")]
        moving = any(long_prefix_of(w, BRANCH_MOVE_LONG) or (not w.startswith("--") and set(w[1:]) & BRANCH_MOVE_SHORT)
                     for w in flags)
        renames_current = any(long_prefix_of(w, ("--move",)) or (not w.startswith("--") and set(w[1:]) & set("mM"))
                              for w in flags) and len(names) < 2
        return bool(moving) and (renames_current or any(protected(n) for n in names))
    if sub in FORCE_CREATE:
        short, long_name = FORCE_CREATE[sub]
        for i, word in enumerate(rest):
            following = rest[i + 1] if i + 1 < len(rest) else ""
            if word == short or (long_name and word == long_name):
                if protected(following):
                    return True
            elif word.startswith(short) and len(word) > 2 and protected(word[2:]):
                return True
            elif long_name and word.startswith(long_name + "=") and protected(word.partition("=")[2]):
                return True
        return False
    if sub in ("fetch", "pull"):
        return any(w.startswith("+") or (":" in w and protected(w.rpartition(":")[2]))
                   for w in rest if not w.startswith("-"))
    return False


def push_target_trusted(repo, rest, cwd):
    """True when a push names origin and every origin push URL is a GitHub repo of a trusted owner (M1)."""
    positional = [w for w in rest if not w.startswith("-")]
    if positional[:1] != ["origin"]:
        return False
    urls = git_lines(repo, "remote", "get-url", "--push", "--all", "origin")
    return bool(urls) and all(gate.push_url_trusted(url, cwd) for url in urls)


def repo_clean(repo):
    """True when git in repo runs no hook and no config-named program (B2). Any git failure counts as unclean."""
    common = git_lines(repo, "rev-parse", "--git-common-dir")
    config = git_lines(repo, "config", "--list", "--show-origin", "--show-scope")
    if not common or config is None:
        return False
    hooks = Path(repo, common[0]) / "hooks"
    try:
        if any(not name.endswith(".sample") for name in os.listdir(hooks)):
            return False
    except FileNotFoundError:
        pass
    except OSError:
        return False
    for line in config:
        scope, _, rest = line.partition("\t")
        key, _, value = rest.partition("\t")[2].partition("=")
        if scope not in JUDGED_SCOPES:
            continue
        key = key.lower()
        if EXEC_CONFIG.fullmatch(key) or (CREDENTIAL_HELPER.fullmatch(key) and not SAFE_HELPER.fullmatch(value)):
            return False
    return True


def git_reason(words, payload, cwd, checkouts):
    """Why a git command gets no answer, or None."""
    repo, rest = Path(os.path.realpath(cwd)), words[1:]
    if rest[:1] == ["-C"]:
        repo, rest = Path(os.path.realpath(os.path.join(cwd, rest[1]))), rest[2:]
        if not inside(repo, checkouts):
            return "outside-project"
    sub, rest = rest[0], rest[1:]
    if git_flag_refused(sub, rest):
        return "exec-flag"
    if moves_protected_branch(sub, rest):
        return "protected-branch"
    if sub == "push" and not push_target_trusted(repo, rest, cwd):
        return "push-target"
    sandbox_off = (payload.get("tool_input") or {}).get("dangerouslyDisableSandbox") is True
    if (sandbox_off or sub in NETWORK_SUBS) and not repo_clean(repo):
        return "unclean-repo"
    return None


def no_hidden_part(parts):
    """True when no path part starts with "." except .software-factory-tmp and .claude/worktrees."""
    skip = False
    for i, part in enumerate(parts):
        if skip:
            skip = False
        elif part == ".claude" and parts[i + 1:i + 2] == ("worktrees",):
            skip = True
        elif part.startswith(".") and part not in ALLOWED_DOT_PARTS:
            return False
    return True


def readable_file_ok(path, cwd, checkouts):
    """True for a regular file inside the project (or its worktrees) or the Claude temp folder, with no hidden part."""
    if path in ("", "-"):
        return False
    real = Path(os.path.realpath(os.path.join(cwd, path)))
    try:
        if not stat.S_ISREG(real.stat().st_mode):
            return False
    except OSError:
        return False
    for base in (*sorted(checkouts), *sorted(scratch_roots())):
        if inside(real, {base}) and no_hidden_part(real.relative_to(base).parts):
            return True
    return False


def gh_file_paths(rest):
    """Every local file gh would read for this command (B3); "-" stands for stdin or a missing value."""
    group, paths = rest[0], []
    for i, word in enumerate(rest):
        following = rest[i + 1] if i + 1 < len(rest) else "-"
        name, eq, value = word.partition("=")
        value = value if eq else following
        short = None if word.startswith("--") else GH_SHORT_F.fullmatch(word)
        if name in GH_FILE_FLAGS:
            paths.append(value)
        elif group == "api" and (name == "--field" or short):
            field = value if name == "--field" else (short[1] or following)
            if field.partition("=")[2].startswith("@"):
                paths.append(field.partition("=")[2][1:])
        elif group in GH_SHORT_FILE_GROUPS and short:
            paths.append(short[1] or following)
    if rest[:2] == ["release", "create"]:
        paths += release_assets(rest[2:])
    return paths


def release_assets(args):
    """The asset paths of `gh release create <tag> [<file>[#label]]...`; an unknown flag's value counts as a path."""
    positional, skip = [], False
    for word in args:
        if skip:
            skip = False
        elif word.startswith("-"):
            skip = word in RELEASE_VALUE_FLAGS
        else:
            positional.append(word.partition("#")[0])
    return positional[1:]


def gh_reason(words, env, cwd, checkouts):
    """Why a gh command gets no answer, or None."""
    if any(env.get(name) for name in GH_HOST_ENV):
        return "gh-host"
    rest = gh_args(words)
    if any(long_prefix_of(w, ("--hostname",)) for w in words):
        return "gh-host"
    if not all(readable_file_ok(path, cwd, checkouts) for path in gh_file_paths(rest)):
        return "file-arg"
    return None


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
    command = str((payload.get("tool_input") or {}).get("command") or "")
    words = single_simple_command(command)
    if not words:
        return "owner", "not-plain", "complex"
    in_class, shape = program_shape(words)
    if not in_class:
        return "owner", "not-in-class", shape
    cwd = str(payload.get("cwd") or "")
    checkouts = factory_checkouts(cwd) if cwd else set()
    if not checkouts:
        return "owner", "not-factory", shape
    if ask_match(command, ask_globs(ask_rule_files(cwd, env, checkouts))):
        return "owner", "user-ask-rule", shape
    is_git = os.path.basename(words[0]) == "git"
    reason = git_reason(words, payload, cwd, checkouts) if is_git else gh_reason(words, env, cwd, checkouts)
    if reason:
        return "owner", reason, shape
    if pre_hook_says_no("gate.py", payload, env):
        return "owner", "gate-ask", shape
    # approvals.py can only allow or stay silent (it is silent on its own errors), so this rarely says no. It stays
    # because a pinned `gh pr merge` is cleared by its allow, and a crash there must still reach the owner.
    if pre_hook_says_no("approvals.py", payload, env):
        return "owner", "approvals-ask", shape
    return "cos-allow", "rule-allows", shape


def log_call(payload, decision, reason, shape):
    """One JSON line, mode 0600, never through a symlink. A write failure changes nothing."""
    try:
        folder = state_home() / "attention"
        folder.mkdir(parents=True, exist_ok=True)
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "cwd": str(payload.get("cwd") or ""),
                "session_id": str(payload.get("session_id") or ""), "agent_type": payload.get("agent_type") or "main",
                "tool_name": str(payload.get("tool_name") or ""), "shape": safe_shape(shape),
                "sandbox_off": (payload.get("tool_input") or {}).get("dangerouslyDisableSandbox") is True,
                "decision": decision, "reason": reason}
        # O_NONBLOCK: a planted FIFO fails to open instead of hanging the dialog
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(folder / "prompts.jsonl", flags, 0o600)
        with os.fdopen(fd, "a") as handle:
            if stat.S_ISREG(os.fstat(fd).st_mode):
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
