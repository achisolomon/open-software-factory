"""PermissionRequest hook: answers the permission dialog for routine non-prod Bash work on the owner's behalf.

The owner's rule (2026-12-11): nothing asks except a production change, deleting or transferring an issue, deleting a
repo, a foreign repo, or deleting main, develop or a prod branch. gate.py and approvals.py already encode it as
PreToolUse hooks, but a dialog still opens when settings have no allow rule or a command retries outside the sandbox.

gate.py was written so its silence meant "the sandbox and the owner's dialog still decide". Here silence becomes an
allow, possibly outside the sandbox, so this hook adds its own checks first (security review T-COS-1, rounds 1 and 2).
They are allowlists where they can be:
- the session folder (and every `git -C` folder) is the factory project's own repo: its git common dir is the real
  .git folder of the nearest factory project (docs/factory/status.md) at or above it, so a nested or separate repo
  never counts; trusted owners come from that project's origin;
- no Bash ask rule of the user or the project matches the parsed command;
- git that runs outside the sandbox is never answered (owner, 2026-12-11): any git request with the sandbox off, and
  every `git push`, which the owner's settings exclude from the sandbox;
- no git flag that runs other code; for fetch and pull, no git hook, only allowlisted local and worktree config keys,
  and origin only; no local move or delete of a protected branch;
- gh pr update-branch and gh run rerun only as `<number> -R <origin>` (rerun may add --failed), and only when
  approvals.py proves it: the PR head, or the run (a pull_request or merge_group CI run), is non-prod;
- gh never names a host other than github.com, and never reads a local file: a body or notes file in the project is
  read here and passed inline (updatedInput); any other file argument gets no answer.
- gh workflow and gh variable answer only list and view, list and get; enable, disable, set and delete ask;
- gh workflow run only as `<workflow> --ref <branch> -R <origin> [-f key=value]...`, and only when approvals.py
  proves every input is plain text that names no prod target, the ref is a branch listed non-prod, the workflow sits in
  an explicit non-prod `dir:` entry and no prod one,
  and its file on the ref is the same blob as on the default branch (a dev deploy; prod still asks);
- mkdir [-p] <path>... answers only when every path (no "..") resolves, links followed, inside the factory root (also
  with the sandbox off: it only creates folders in the root);
- npm answers only as `npm --prefix <dir> ci|install|test|run|run-script`, dir inside the factory root with no .npmrc
  up to the root, sandbox known on (the user or a managed settings file sets sandbox.enabled true; project and local
  files can only turn it off; no excludedCommands entry covers it), no registry, config, prefix, global,
  location, workspace, install-strategy or script-shell option, and --ignore-scripts on ci and install;
- a plugin script run by absolute path answers only for the read-only calls `retro-check check|now|trend|scrub` and
  `owner-rules check`, resolved to a file directly in this plugin's scripts folder, sandbox known on, and the other
  PreToolUse Bash hooks that judge it (retro_approve_guard, no_wait, shell_shape) stay silent or allow.
Then gate.py and approvals.py, run on the command that will run, must both stay silent (or allow). Everything else
prints nothing, so the owner's normal prompt opens. Any fault prints nothing. Kill switch: <state home>/cos-approve-off.

Every call is logged to <state home>/attention/prompts.jsonl: the shape (fixed words only), never the command.
"""

import fcntl
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from approval_ledger import MANAGED_DIRS, allow, bash_rule_matches, home_dir  # noqa: E402
from approvals import single_simple_command  # noqa: E402
from factory_scope import MARKER  # noqa: E402
import gate  # noqa: E402

HOOKS = Path(__file__).resolve().parent
HOOK_TIMEOUT = 5
GIT_TIMEOUT = 5
OFF_FILE = "cos-approve-off"
GIT_SUBS = {"add", "commit", "fetch", "pull", "switch", "checkout", "branch", "tag", "push", "merge", "rebase",
            "restore", "rm", "mv", "status", "log", "diff", "show", "rev-parse"}
GIT_SUB_SUBS = {"worktree": {"add", "remove", "prune", "list"}, "stash": {"push", "apply", "list", "show"}}
GH_SUBS = {"issue", "pr", "label", "project", "api", "search"}
GH_SUB_SUBS = {"release": {"create", "edit", "view", "list"}, "run": {"view", "list", "watch", "rerun"},
               "repo": {"view"}, "workflow": {"list", "view", "run"}, "variable": {"list", "get"}}
NPM_SUBS = {"ci", "install", "test", "run", "run-script"}
# npm options that move the config, the registry or the install location (npm accepts unambiguous prefixes)
NPM_REFUSED_LONG = ("--registry", "--userconfig", "--globalconfig", "--prefix", "--global", "--location",
                    "--install-strategy", "--workspace", "--workspaces", "--script-shell")
SCRIPTS = HOOKS.parent / "scripts"
# The only plugin scripts and first words answered: read-only checks. Every other script or verb (retro-schedule,
# retro-daily, retro-digest, scratch-clean, retro-check apply|publish|approve and kin) asks.
SCRIPT_VERBS = {"retro-check": {"check", "now", "trend", "scrub"}, "owner-rules": {"check"}}
# Other PreToolUse Bash hooks that judge a plugin script command; each must stay silent or allow
SCRIPT_HOOKS = ("retro_approve_guard.py", "no_wait.py", "shell_shape.py")
GH_REPO_FLAGS = ("-R", "--repo")
# gh commands that need `<number> -R <origin>` and an approvals.py allow (it reads the PR head or the run); the value is
# the bool flags they may carry
PINNED_GH = {("pr", "update-branch"): (), ("run", "rerun"): ("--failed",), ("workflow", "run"): ()}
GH_FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")
API_METHODS = {"GET", "POST", "PATCH", "PUT", "DELETE"}
SHAPE_WORDS = ({"git", "gh", "bash", "complex", "unknown", "other", "mkdir", "npm", "plugin-script"} | GIT_SUBS
               | set(GIT_SUB_SUBS) | GH_SUBS | NPM_SUBS | set(GH_SUB_SUBS) | API_METHODS
               | set().union(*GIT_SUB_SUBS.values(), *GH_SUB_SUBS.values()))

# git options that run another program or read a template. git accepts any unambiguous prefix of a long option, so a
# word that is a prefix of one of these counts as it.
GIT_REFUSED_LONG = ("--config-env", "--exec", "--exec-path", "--upload-pack", "--receive-pack", "--strategy",
                    "--gpg-sign", "--ext-diff", "--textconv", "--template")
# Short letters with that meaning only in these subcommands (`git status -s` and `git log -S` are harmless).
GIT_REFUSED_SHORT = {"rebase": {"x", "s", "S"}, "merge": {"s", "S"}, "pull": {"s", "S"}, "commit": {"S"}}
NETWORK_SUBS = {"fetch", "pull"}
FETCH_ALL = ("--all", "--multiple")  # fetch every remote, or several named ones
# Global and system config is the owner's and outside the sandbox. Command scope comes from the environment Claude
# Code gives the hook (the sandbox proxy sets safe.directory and a proxy credential there); a command cannot set it,
# because a NAME=value prefix is never one plain command.
JUDGED_SCOPES = {"local", "worktree"}
# The only local or worktree config keys a clean repo may hold (git prints keys in lower case).
SAFE_CONFIG = re.compile(
    r"core\.(repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks)"
    r"|extensions\.worktreeconfig|remote\.origin\.(url|fetch|pushurl|gh-resolved)|branch\..+\.(remote|merge|rebase"
    r"|vscode-merge-base|github-pr-owner-number|github-pr-base-branch)|user\.(name|email)|pull\.rebase|push\.(default|autosetupremote)|fetch\.prune"
    r"|init\.defaultbranch|gc\.auto|submodule\.active|lfs\.repositoryformatversion", re.S)
BRANCH_MOVE_LONG = ("--force", "--delete", "--move", "--copy")
BRANCH_MOVE_SHORT = set("fDdMmCc")
FORCE_CREATE = {"checkout": ("-B", None), "switch": ("-C", "--force-create")}
WORKTREE_BRANCH_FLAGS = ("-b", "-B", "--orphan")

GH_HOST_ENV = ("GH_HOST", "GH_ENTERPRISE_TOKEN")
GITHUB_HOST = "github.com"
URL_START = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:/|//")
HOST_REPO_GROUPS = {"issue", "pr", "repo"}  # their positionals may be HOST/OWNER/REPO
HOST_REPO = re.compile(r"[^/\s]+/[^/\s]+/[^/\s]+")
# A body or notes file is read here and passed inline; every other gh option that reads a local file gets no answer.
INLINE_FILES = {("issue", "create"): ("--body-file", "--body"), ("issue", "edit"): ("--body-file", "--body"),
                ("issue", "comment"): ("--body-file", "--body"), ("pr", "create"): ("--body-file", "--body"),
                ("pr", "edit"): ("--body-file", "--body"), ("pr", "comment"): ("--body-file", "--body"),
                ("release", "create"): ("--notes-file", "--notes"), ("release", "edit"): ("--notes-file", "--notes")}
GH_FILE_LONG = ("--body-file", "--notes-file", "--input", "--recover", "--template")
SHORT_FILE_GROUPS = {"issue", "pr", "release"}  # -F is --body-file or --notes-file, -T is --template
GH_SHORT_FILE = re.compile(r"-[A-Za-z]*[FT].*", re.S)
RELEASE_VALUE_FLAGS = {"-n", "--notes", "-t", "--title", "--target", "--discussion-category", "--notes-start-tag",
                       "-F", "--notes-file", "-R", "--repo"}
# gh options whose next word is a value (text, a path, a name), not a repo or URL target
GH_VALUE_FLAGS = {"-t", "--title", "-b", "--body", "-F", "--body-file", "-l", "--label", "-a", "--assignee",
                  "-m", "--milestone", "-p", "--project", "-B", "--base", "-H", "--head", "-r", "--reviewer",
                  "-c", "--comment", "--json", "-q", "--jq", "-T", "--template", "-S", "--search", "-s", "--state",
                  "-L", "--limit", "-A", "--author", "--add-label", "--remove-label", "--add-assignee",
                  "--remove-assignee", "--add-project", "--remove-project", "--add-reviewer", "--remove-reviewer",
                  "-n", "--notes", "--notes-file", "--target", "--reason", "--app", "--mention"}
MAX_INLINE_BYTES = 60 * 1024
ALLOWED_DOT_PARTS = {".software-factory-tmp"}


def state_home():
    """Always <account home>/.software-factory: a hook never honors SOFTWARE_FACTORY_HOME."""
    return home_dir() / ".software-factory"


def user_settings():
    return home_dir() / ".claude" / "settings.json"


def program_shape(words):
    """(in class, shape) for one plain command. The shape is program plus subcommand, never an argument. Only the bare
    names git and gh count: a path (./gh, bin/git, /usr/bin/git) may run a program the agent wrote."""
    program = words[0] if words[0] in ("git", "gh") else "other"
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
    return local_shape(words)


def local_shape(words):
    """(in class, shape) for the local classes: mkdir [-p], npm --prefix <dir> <sub>, and a plugin script run by its
    absolute path. Every other program is outside the class."""
    name = words[0]
    if name == "mkdir":
        paths = words[1:]
        return bool(paths) and all(w == "-p" or not w.startswith("-") for w in paths) \
            and any(w != "-p" for w in paths), "mkdir"
    if name == "npm":
        in_class = words[1:2] == ["--prefix"] and len(words) > 3 and words[3] in NPM_SUBS
        return in_class, f"npm {words[3]}" if in_class else "npm"
    if name.startswith("/") and is_read_only_script_call(words):
        return True, "plugin-script"
    return False, "other"


def is_read_only_script_call(words):
    """True when words[0] resolves, links followed, to a regular file directly inside this plugin's scripts folder and
    the script and its first word are on the read-only allowlist (SCRIPT_VERBS)."""
    real = Path(os.path.realpath(words[0]))
    allowed = SCRIPT_VERBS.get(real.name, ())
    return real.parent == SCRIPTS and real.is_file() and words[1:2] != [] and words[1] in allowed


def mkdir_inside(path, cwd, root):
    """True when mkdir -p of path stays inside root: no ".." part, no dangling link, and the nearest existing ancestor
    resolves (links followed) inside root."""
    if ".." in Path(path).parts:
        return False
    probe = os.path.join(cwd, path)
    while not os.path.lexists(probe):
        probe = os.path.dirname(probe)
    return os.path.exists(probe) and inside(Path(os.path.realpath(probe)), root)


def local_reason(words, payload, cwd, root, env):
    """Why a mkdir, npm or plugin-script command gets no answer, or None."""
    if words[0] == "mkdir":
        # Answered even with the sandbox off, on purpose: mkdir only creates folders inside the factory root.
        return None if all(mkdir_inside(w, cwd, root) for w in words[1:] if w != "-p") else "outside-root"
    sandbox_off = (payload.get("tool_input") or {}).get("dangerouslyDisableSandbox") is True
    if sandbox_off or not sandbox_known_on(words, cwd, env, root):
        return "unsandboxed"
    if words[0] == "npm":
        return npm_reason(words, cwd, root)
    if any(pre_hook_says_no(hook, payload, env) for hook in SCRIPT_HOOKS):
        return "script-hook-ask"
    return None


def trusted_settings():
    """The settings files an agent cannot write: the user's and the managed ones."""
    files = [user_settings()]
    for base in MANAGED_DIRS:
        files += [base / "managed-settings.json", *sorted((base / "managed-settings.d").glob("*.json"))]
    return files


def excluded_from_sandbox(patterns, command):
    """True when a sandbox.excludedCommands list is malformed or one of its patterns covers the command."""
    if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
        return True
    return any(bash_rule_matches(spec, [command])
               or bash_rule_matches(spec.removesuffix("*").removesuffix(":").rstrip() + ":*", [command])
               for spec in patterns)


def sandbox_known_on(words, cwd, env, root):
    """True when the user or a managed settings file sets sandbox.enabled to true, no settings file (project and local
    ones included, which an agent can write and which can only turn it off) sets anything else, and no
    excludedCommands entry covers the command. A missing key counts as unknown; an unreadable file raises, so the
    request falls to the owner."""
    trusted = trusted_settings()
    command, on = " ".join(words), False
    for path in [*trusted, *(p for p in ask_rule_files(cwd, env, root) if p not in trusted)]:
        try:
            data = json.loads(path.read_text())
        except FileNotFoundError:
            continue
        sandbox = data.get("sandbox") if isinstance(data, dict) else None
        if not isinstance(sandbox, dict):
            continue
        if "enabled" in sandbox:
            if sandbox["enabled"] is not True:
                return False
            on = on or path in trusted
        if "excludedCommands" in sandbox and excluded_from_sandbox(sandbox["excludedCommands"], command):
            return False
    return on


def has_npmrc(target, root):
    """True when target or a folder above it, up to root, holds a .npmrc (it can set a registry or a script shell)."""
    return any(os.path.lexists(folder / ".npmrc") for folder in (target, *target.parents) if inside(folder, root))


def npm_reason(words, cwd, root):
    """Why `npm --prefix <dir> <sub> ...` gets no answer, or None: dir inside root with no .npmrc up to the root, no
    option that moves the config, registry, workspace or install location, and --ignore-scripts on ci and install."""
    rest = words[1:]
    target = Path(os.path.realpath(os.path.join(cwd, rest[1])))
    if not (target.is_dir() and inside(target, root)):
        return "outside-root"
    if has_npmrc(target, root):
        return "npmrc"
    for word in rest[2:]:
        short_letters = word.startswith("-") and not word.startswith("--") and set(word[1:]) & {"g", "w"}
        if short_letters or long_prefix_of(word, NPM_REFUSED_LONG) or word.startswith(("--no-", "--ignore-scripts=")):
            return "npm-flag"
    if rest[2] in ("ci", "install") and "--ignore-scripts" not in rest[3:]:
        return "npm-scripts"
    return None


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


def inside(path, folder):
    return path == folder or folder in path.parents


def git_lines(repo, *args):
    """stdout lines of `git -C repo args`, or None when git fails or times out (callers fail closed)."""
    try:
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.splitlines() if done.returncode == 0 else None


def factory_root(cwd):
    """The nearest folder at or above cwd with the factory marker and a real .git folder (no link, no gitfile), else
    None. A worktree has a gitfile, so its root is the project that holds it."""
    here = Path(os.path.realpath(cwd))
    for folder in [here, *here.parents]:
        git_dir = folder / ".git"
        if (folder / MARKER).is_file() and git_dir.is_dir() and not git_dir.is_symlink():
            return folder
    return None


def own_repo(path, root):
    """True when git in path uses the factory root's own .git as its common dir: the root checkout, a folder in it, or
    one of its worktrees. A nested repo, a gitfile or a --separate-git-dir repo is never the root's. The git dir itself
    must also be <root>/.git or a direct child of <root>/.git/worktrees: a gitfile can point at a git dir elsewhere
    (with its own hooks and rebase state) whose commondir names the real .git."""
    common = git_lines(path, "rev-parse", "--git-common-dir")
    git_dir = git_lines(path, "rev-parse", "--absolute-git-dir")
    if not common or not git_dir:
        return False
    real_git_dir = Path(os.path.realpath(git_dir[0]))
    return (Path(os.path.realpath(os.path.join(path, common[0]))) == root / ".git"
            and (real_git_dir == root / ".git" or real_git_dir.parent == root / ".git" / "worktrees"))


def ask_rule_files(cwd, env, root):
    """The user's settings, then the shared and local settings of cwd, the factory root and Claude Code's project."""
    projects = {Path(os.path.realpath(cwd)), root}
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


def ask_match(words, globs):
    """The first glob that matches the parsed command (words joined by single spaces, quotes gone), else None. Odd
    spacing or quoting cannot dodge a rule."""
    command = " ".join(words)
    return next((glob for glob in globs if fnmatch.fnmatchcase(command, glob)), None)


def long_prefix_of(word, options):
    """True when word (before any "=") is one of options or a prefix git would expand to one of them."""
    name = word.partition("=")[0]
    return name.startswith("--") and len(name) > 2 and any(option.startswith(name) for option in options)


def git_flag_refused(sub, rest):
    """True for a git option that runs another program or a template."""
    letters = GIT_REFUSED_SHORT.get(sub, set())
    for word in rest:
        if long_prefix_of(word, GIT_REFUSED_LONG):
            return True
        if word.startswith("-") and not word.startswith("--") and set(word[1:]) & letters:
            return True
    return False


def protected(name):
    return bool(gate.PROTECTED_BRANCH.fullmatch(name.removeprefix("refs/heads/")))


def option_value_names(rest, short, long_name):
    """Values of `short v`, `shortv`, `long v` and `long=v` in rest."""
    found = []
    for i, word in enumerate(rest):
        following = rest[i + 1] if i + 1 < len(rest) else ""
        if word == short or (long_name and word == long_name):
            found.append(following)
        elif short and word.startswith(short) and len(word) > len(short) and not word.startswith("--"):
            found.append(word[len(short):])
        elif long_name and word.startswith(long_name + "="):
            found.append(word.partition("=")[2])
    return found


def moves_protected_branch(sub, rest):
    """True for a local move or delete of a protected branch: branch -f/-d/-D/-m/-M/-c/-C naming one (or a rename of
    the current branch), checkout -B, switch -C or worktree add -b/-B/--orphan to one, and a fetch or pull refspec
    that is forced or lands on one."""
    if sub == "branch":
        flags = [w for w in rest if w.startswith("-")]
        names = [w for w in rest if not w.startswith("-")]
        moving = any(long_prefix_of(w, BRANCH_MOVE_LONG) or (not w.startswith("--") and set(w[1:]) & BRANCH_MOVE_SHORT)
                     for w in flags)
        renames_current = any(long_prefix_of(w, ("--move",)) or (not w.startswith("--") and set(w[1:]) & set("mM"))
                              for w in flags) and len(names) < 2
        return bool(moving) and (renames_current or any(protected(n) for n in names))
    if sub in FORCE_CREATE:
        return any(protected(n) for n in option_value_names(rest, *FORCE_CREATE[sub]))
    if sub == "worktree":
        names = [n for flag in ("-b", "-B") for n in option_value_names(rest, flag, None)]
        names += option_value_names(rest, None, "--orphan")
        return any(protected(n) for n in names)
    if sub in ("fetch", "pull"):
        return any(w.startswith("+") or (":" in w and protected(w.rpartition(":")[2]))
                   for w in rest if not w.startswith("-"))
    return False


def fetches_origin_only(rest):
    """True when a fetch or pull names no remote or exactly origin first, and no option fetches every remote."""
    positional = [w for w in rest if not w.startswith("-")]
    if any(long_prefix_of(w, FETCH_ALL) for w in rest):
        return False
    return positional[:1] in ([], ["origin"])


def repo_clean(repo):
    """True when git in repo runs no hook and its local, worktree and command config holds only allowlisted keys. Any
    git failure counts as unclean."""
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
        key = rest.partition("\t")[2].partition("=")[0].lower()
        if scope in JUDGED_SCOPES and not SAFE_CONFIG.fullmatch(key):
            return False
    return True


def git_reason(words, payload, cwd, root):
    """Why a git command gets no answer, or None. Owner decision 2026-12-11: git that runs outside the sandbox is
    never answered here. That is any request with the sandbox off, and every `git push`, which the owner's settings
    exclude from the sandbox."""
    repo, rest = Path(os.path.realpath(cwd)), words[1:]
    if rest[:1] == ["-C"]:
        repo, rest = Path(os.path.realpath(os.path.join(cwd, rest[1]))), rest[2:]
    sub, rest = rest[0], rest[1:]
    if (payload.get("tool_input") or {}).get("dangerouslyDisableSandbox") is True or sub == "push":
        return "git-unsandboxed"
    if words[1:2] == ["-C"] and not own_repo(repo, root):
        return "outside-project"
    if git_flag_refused(sub, rest):
        return "exec-flag"
    if moves_protected_branch(sub, rest):
        return "protected-branch"
    if sub in NETWORK_SUBS and not repo_clean(repo):
        return "unclean-repo"
    if sub in NETWORK_SUBS and not fetches_origin_only(rest):
        return "fetch-target"
    return None


def foreign_host(value):
    """True when a URL or HOST/OWNER/REPO value names a host other than github.com (parsed, not a substring)."""
    if URL_START.match(value):
        try:
            parts = urlsplit(value)
            return parts.hostname != GITHUB_HOST or parts.port is not None or parts.username is not None
        except ValueError:
            return True
    pieces = value.split("/")
    return len(pieces) > 3 or (len(pieces) == 3 and pieces[0].lower() != GITHUB_HOST)


def gh_targets(args):
    """The words of args that are not options and not the value of a known value-taking option. An unknown option's
    value stays in, so it is still checked (fail closed)."""
    targets, skip = [], False
    for word in args:
        if skip:
            skip = False
        elif word.startswith("-"):
            skip = word in GH_VALUE_FLAGS
        else:
            targets.append(word)
    return targets


def gh_runs_git(rest):
    """True when gh would start git itself, outside the sandbox (owner, 2026-12-11: never answered here):
    `pr checkout`, `issue develop --checkout|-c` and `pr merge --delete-branch|-d`. A short-flag cluster holding the
    letter counts too, even when the letter sits in an attached value (silence is the safe side)."""
    rest = without_repo_option(rest)
    if rest[:1] in (["pr"], ["issue"]) and (len(rest) < 2 or rest[1].startswith("-")):
        return True  # an option before the subcommand hides which subcommand runs

    def flagged(long_name, letter):
        return any(w.startswith(long_name) or re.fullmatch(rf"-[A-Za-z]*{letter}.*", w, re.S) for w in rest[2:])
    return (rest[:2] in (["pr", "checkout"], ["pr", "co"])
            or (rest[:2] == ["issue", "develop"] and flagged("--checkout", "c"))
            or (rest[:2] in (["pr", "merge"], ["pr", "close"]) and flagged("--delete-branch", "d")))


def without_repo_option(args):
    """args with every -R/--repo option and its value removed (-R x, -Rx, --repo x, --repo=x), wherever it sits."""
    kept, skip = [], False
    for word in args:
        if skip:
            skip = False
        elif word in GH_REPO_FLAGS:
            skip = True
        elif not (word.startswith("--repo=") or (word.startswith("-R") and not word.startswith("--"))):
            kept.append(word)
    return kept


def gh_names_foreign_host(words):
    """True when any URL word, a -R/--repo value or an issue/pr/repo HOST/OWNER/REPO target names a host other than
    github.com. The URL check runs on every word (a short flag can be a boolean in one subcommand and take a value in
    another); only the HOST/OWNER/REPO check skips option values such as --title, --label or --body-file."""
    rest = gh_args(words)
    repos = gate.gh_repo_option(words[1:])
    positional = [w for w in gh_targets(rest[1:]) if HOST_REPO.fullmatch(w)] if rest[0] in HOST_REPO_GROUPS else []
    return (any(URL_START.match(w) and foreign_host(w) for w in words[1:])
            or any(foreign_host(r) for r in repos) or any(foreign_host(p) for p in positional))


def no_hidden_part(parts):
    """True when no path part starts with "." except .software-factory-tmp and .claude/worktrees (session worktrees
    inside the project)."""
    skip = False
    for i, part in enumerate(parts):
        if skip:
            skip = False
        elif part == ".claude" and parts[i + 1:i + 2] == ("worktrees",):
            skip = True
        elif part.startswith(".") and part not in ALLOWED_DOT_PARTS:
            return False
    return True


def fd_path(fd):
    """The real path of an open file (no race with the name it was opened by)."""
    if hasattr(fcntl, "F_GETPATH"):
        return os.fsdecode(fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024)).split(b"\0", 1)[0])
    return os.readlink(f"/proc/self/fd/{fd}")


def read_inline_file(path, cwd, root):
    """The UTF-8 text of a regular, single-link file of at most 60 KB inside the factory root with no hidden path
    part, else None. The file is opened once without following a final link, and judged by what was opened."""
    if path in ("", "-"):
        return None
    try:
        fd = os.open(os.path.join(cwd, path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_INLINE_BYTES:
            return None
        real = Path(os.path.realpath(fd_path(fd)))
        if not inside(real, root) or not no_hidden_part(real.relative_to(root).parts):
            return None
        with os.fdopen(os.dup(fd), "rb") as handle:
            data = handle.read(MAX_INLINE_BYTES + 1)
        text = data.decode("utf-8")
        return None if len(data) > MAX_INLINE_BYTES or "\0" in text else text
    except (OSError, ValueError):
        return None
    finally:
        os.close(fd)


def inline_gh_files(words, cwd, root):
    """The gh words with each body or notes file replaced by its text (--body-file F becomes --body TEXT), or None
    when the command reads any other local file or a file that cannot be inlined."""
    rest = gh_args(words)
    group, sub = rest[0], rest[1] if len(rest) > 1 else ""
    file_flag, text_flag = INLINE_FILES.get((group, sub), (None, None))
    out, i = [], 0
    while i < len(words):
        word = words[i]
        name, eq, value = word.partition("=")
        short = not word.startswith("--") and word.startswith("-") and group in SHORT_FILE_GROUPS \
            and GH_SHORT_FILE.fullmatch(word)
        if file_flag and (name == file_flag or (short and word.startswith("-F"))):
            attached = eq if name == file_flag else word[2:]
            path = (value if name == file_flag else word[2:]) if attached else (words[i + 1] if i + 1 < len(words)
                                                                                else "")
            text = read_inline_file(path, cwd, root)
            if text is None:
                return None
            out += [text_flag, text]
            i += 1 if attached else 2
            continue
        if name in GH_FILE_LONG or short:  # gh takes no abbreviated long options
            return None
        out.append(word)
        i += 1
    if group == "api" and api_reads_file(rest[1:]):
        return None
    if (group, sub) == ("release", "create") and release_assets(rest[2:]):
        return None
    return out


def api_reads_file(args):
    """True when a gh api field reads a file (-F k=@file, --field k=@file)."""
    for i, word in enumerate(args):
        following = args[i + 1] if i + 1 < len(args) else ""
        name, eq, value = word.partition("=")
        if word.startswith("--"):
            field = (value if eq else following) if name == "--field" else ""
        else:
            match = re.fullmatch(r"-[A-Za-z]*F(.*)", word, re.S)
            field = (match[1] or following) if match else ""
        if field.partition("=")[2].startswith("@"):
            return True
    return False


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


def pinned_flags(words):
    """The bool flags allowed on a pinned gh command (`pr update-branch`, `run rerun`), or None for any other."""
    return PINNED_GH.get(tuple(without_repo_option(words[1:])[:2]))


def pin_unproven(words, root):
    """True for a pinned gh command unless it is exactly `<digits>` (plus its allowed flag) and one -R/--repo naming
    the origin of root: without -R, gh may pick another owner's repo (a fork's upstream). Any other flag fails closed."""
    flags = pinned_flags(words)
    if flags is None:
        return False
    extras = [w for w in without_repo_option(words[1:])[2:] if w not in flags]
    repos = gate.gh_repo_option(words[1:])
    own_repo_pinned = len(repos) == 1 and not gate.other_repo(repos[0], str(root))
    if without_repo_option(words[1:])[:2] == ["workflow", "run"]:
        return not own_repo_pinned  # approvals.py parses the workflow, --ref and every refused input flag
    return not (len(extras) == 1 and re.fullmatch(r"[0-9]+", extras[0]) and own_repo_pinned)


def gh_reason(words, env, cwd, root):
    """(why a gh command gets no answer or None, the words to run)."""
    if any(env.get(name) for name in GH_HOST_ENV) or any(long_prefix_of(w, ("--hostname",)) for w in words):
        return "gh-host", words
    if gh_runs_git(words[1:]):
        return "git-unsandboxed", words
    if gh_names_foreign_host(words):
        return "foreign-host", words
    if gate.origin_slugs(str(Path(os.path.realpath(cwd)))) != gate.origin_slugs(str(root)):
        return "outside-project", words
    if pin_unproven(words, root):
        return "head-branch-unproven", words
    inlined = inline_gh_files(words, cwd, root)
    return ("file-arg", words) if inlined is None else (None, inlined)


def pre_hook_output(name, payload, env):
    """The permissionDecision a PreToolUse hook printed: "" for silence, "error" when it fails or times out."""
    pre = {**payload, "hook_event_name": "PreToolUse"}
    try:
        done = subprocess.run([sys.executable, str(HOOKS / name)], input=json.dumps(pre), capture_output=True,
                              text=True, env=env, timeout=HOOK_TIMEOUT)
        if done.returncode != 0:
            return "error"
        if not done.stdout.strip():
            return ""
        return str(json.loads(done.stdout)["hookSpecificOutput"]["permissionDecision"]) or "error"
    except Exception:
        return "error"


def pre_hook_says_no(name, payload, env):
    """True when a PreToolUse hook asks, denies, fails, times out or prints anything but allow."""
    return pre_hook_output(name, payload, env) not in ("", "allow")


def pre_hook_allows(name, payload, env):
    """True only when a PreToolUse hook printed allow: silence is not proof."""
    return pre_hook_output(name, payload, env) == "allow"


def with_command(payload, words):
    """payload with its command rebuilt from words, each shell-quoted."""
    tool_input = {**(payload.get("tool_input") or {}), "command": " ".join(shlex.quote(w) for w in words)}
    return {**payload, "tool_input": tool_input}


def judge_request(payload, env):
    """(decision, reason, shape, updated tool input or None) for one PermissionRequest."""
    tool = payload.get("tool_name")
    if tool != "Bash":
        return "owner", "non-bash", str(tool), None
    if (state_home() / OFF_FILE).exists():
        return "owner", "kill-switch", "bash", None
    words = single_simple_command(str((payload.get("tool_input") or {}).get("command") or ""))
    if not words:
        return "owner", "not-plain", "complex", None
    in_class, shape = program_shape(words)
    if not in_class:
        return "owner", "not-in-class", shape, None
    cwd = str(payload.get("cwd") or "")
    root = factory_root(cwd) if cwd else None
    if not root:
        return "owner", "not-factory", shape, None
    if not own_repo(cwd, root):
        return "owner", "outside-project", shape, None
    if ask_match(words, ask_globs(ask_rule_files(cwd, env, root))):
        return "owner", "user-ask-rule", shape, None
    final = words
    if words[0] == "git":
        reason = git_reason(words, payload, cwd, root)
    elif words[0] == "gh":
        reason, final = gh_reason(words, env, cwd, root)
    else:
        reason = local_reason(words, payload, cwd, root, env)
    if reason:
        return "owner", reason, shape, None
    run = payload if final == words else with_command(payload, final)
    if pre_hook_says_no("gate.py", run, env):
        return "owner", "gate-ask", shape, None
    # approvals.py can only allow or stay silent (it is silent on its own errors), so this rarely says no. It stays
    # because a pinned `gh pr merge` is cleared by its allow, and a crash there must still reach the owner.
    if pre_hook_says_no("approvals.py", run, env):
        return "owner", "approvals-ask", shape, None
    if pinned_flags(words) is not None and not pre_hook_allows("approvals.py", run, env):
        return "owner", "approvals-unproven", shape, None  # head branch or run kind not proven non-prod
    updated = None if run is payload else run["tool_input"]
    return "cos-allow", "rule-allows-inlined" if updated else "rule-allows", shape, updated


def judge(payload, env):
    """(decision, reason, shape) for one PermissionRequest."""
    return judge_request(payload, env)[:3]


def log_call(payload, decision, reason, shape):
    """One JSON line, mode 0600, only into the real state folder and a regular single-link file. A write failure
    changes nothing."""
    try:
        folder = state_home() / "attention"
        folder.mkdir(parents=True, exist_ok=True)
        expected = Path(os.path.realpath(state_home().parent)) / state_home().name / "attention"
        if Path(os.path.realpath(folder)) != expected:
            return  # a linked state or attention folder
        line = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "cwd": str(payload.get("cwd") or ""),
                "session_id": str(payload.get("session_id") or ""), "agent_type": payload.get("agent_type") or "main",
                "tool_name": str(payload.get("tool_name") or ""), "shape": safe_shape(shape),
                "sandbox_off": (payload.get("tool_input") or {}).get("dangerouslyDisableSandbox") is True,
                "decision": decision, "reason": reason}
        # O_NONBLOCK: a planted FIFO fails to open instead of hanging the dialog
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(expected / "prompts.jsonl", flags, 0o600)
        with os.fdopen(fd, "a") as handle:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                handle.write(json.dumps(line) + "\n")
    except Exception:
        pass


def decide(payload, env=None):
    """The PermissionRequest output for one request, or None for silence."""
    try:
        decision, reason, shape, updated = judge_request(payload, env or os.environ.copy())
    except Exception:
        decision, reason, shape, updated = "owner", "error", "unknown", None
    log_call(payload, decision, reason, shape)
    if decision != "cos-allow":
        return None
    out = allow()
    if updated:
        out["hookSpecificOutput"]["decision"]["updatedInput"] = updated
    return out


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
