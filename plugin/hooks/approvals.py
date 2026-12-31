"""PreToolUse hook (Bash) for Software Factory sessions: the only hook that may answer allow.

Under `Approvals: prod-only` in the project facts it lets one command through without a prompt when it can prove it
touches only a non-prod target: `gh pr merge` into a non-prod branch, and `terraform|tofu apply` in a folder listed as
a non-prod `dir:` entry. Everything else is silence, so `gate.py` and the user's own
permission rules decide. It never answers deny or ask. A missing fact, a parse error, an exception or a timeout all
mean prod, which means silence here and an ask from `gate.py`. `Approvals: no-wait` allows the same commands; what it
changes in the gate (a deny where prod-only asks) is in `owner_policy.py`.

`classify` and `single_simple_command` are shared with `gate.py`, so both hooks judge the same command the same way.
"""

from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time
from urllib.parse import quote

from factory_scope import factory_roots
import gh_rest

DEADLINE_SECONDS = 5  # one wall-clock budget for every git and gh call; the hook timeout is 10
TF_PROGRAMS = ("terraform", "tofu")
PROGRAMS = ("gh", *TF_PROGRAMS)
APPLY_FLAGS = {"-input=false", "-no-color", "-compact-warnings", "-auto-approve"}  # no flag changes the target
LINK_WALK_ENTRIES = 5000  # the symlink walk of the apply folder gives up (asks) past these bounds
LINK_WALK_SECONDS = 2
LOCAL_BACKEND_PATHS =("path", "workspace_dir")  # backend config keys that name a folder or file on disk
UNTRACKED_TF_FILES = ("*.auto.tfvars", "*.auto.tfvars.json", "*_override.tf", "*_override.tf.json", "override.tf",
                      "override.tf.json")
FACTS_PATH = "docs/architecture/project-facts.md"
KINDS = {"branch", "tag", "dir", "workspace", "cmd"}
NO_WAIT = "no-wait"
NO_WAIT_KINDS = KINDS | {"env", "host"}  # a GitHub environment and a web host; read only under `Approvals: no-wait`
FACT_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?(Approvals|Prod targets|Non-prod targets):[ \t]*(.*?)[ \t]*$", re.M)
APPROVALS_VALUE = re.compile(r"(?:prod-only|no-wait)(?:[ \t]+\(([^()]*)\))?")  # one parenthetical note is the owner's, not a setting
PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
MERGE_VALUE_FLAGS = {"-b", "--body", "-t", "--subject", "-F", "--body-file", "-A", "--author-email",
                     "--match-head-commit", "-R", "--repo"}
MERGE_BOOL_FLAGS = {"-m", "-s", "-r", "-d", "--merge", "--squash", "--rebase", "--delete-branch"}
CHECK_PAGES = 5  # of 100 check runs or statuses each; more than that cannot be checked in time
# What GitHub says about a PR that `gh pr merge` would merge. gh refuses a blocked, outdated or conflicting PR itself; the
# REST merge leaves that to GitHub, which lets an admin past branch protection, so the REST form is held for every other word.
MERGE_STATES = {"clean", "unstable", "has_hooks"}
# A workflow input goes only as a literal `-f key=value` with plain characters (no shell or ${{ }} syntax) and no word
# that can name a prod target. `-F` can read a file, so it stays refused.
WORKFLOW_INPUT = re.compile(r"[A-Za-z_][\w-]*=[\w.,:/@+-]*", re.A)
PROD_INPUT = re.compile(r"prod|prd|live|master|trunk|release|(?<![a-z])main(?![a-z])", re.I)
RERUN_EVENTS = {"pull_request", "merge_group"}  # CI runs; a push, release or dispatch run may deploy
GOOD_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
MAX_CHANGED_FILES = 100  # the gh listing limit: a longer list cannot be checked
GUARDED_PREFIXES = (".github/", ".claude/")  # CI config, issue and PR templates, CODEOWNERS and agent settings

Facts = namedtuple("Facts", "prod nonprod mode", defaults=("prod-only",))  # prod, nonprod: lists of (kind, value)
PROOFS = {}  # cwd -> no_wait_proof(): one hook run reads GitHub's facts at most once
OPTED_IN = {}  # cwd -> opted_in(cwd)
CMD_ENTRIES = {}  # cwd -> [(program path, remaining words)]; one hook run reads the facts at most once per cwd


class Prod(Exception):
    """A fact is missing, unreadable or says prod. Always means: do not allow."""


class Fixable(Prod):
    """Not proven because of the command's form or a state the agent can change (no pin, red CI, gh failed), so another
    form or a retry can be judged. Under prod-only it is an ask like any Prod; under no-wait the deny says what to fix."""


def gate_module():
    """gate.py as a module. When gate.py is the running script it is already loaded as __main__: reuse it, so the
    hook never parses the gate twice."""
    running = sys.modules.get("__main__")
    if getattr(running, "__file__", "").endswith("gate.py") and hasattr(running, "lex_marked"):
        return running
    import gate  # imported here because gate.py imports this module at its top

    return gate


def single_simple_command(text):
    """The words of text when it is exactly one simple command, else None.

    Simple means one pipeline segment with no operator or redirect, no command substitution, no heredoc, no
    NAME=value word and no wrapper (sudo, env, xargs, ...). Both hooks use this one predicate, so the command that
    is judged is the command that runs. A word with "$" or a backtick is unresolved at hook time, so it also counts
    as not simple.
    """
    gate = gate_module()
    try:
        tokens, bodies, subs, expanding, _ = gate.lex_marked(text.strip())  # "$" words are refused below
    except ValueError:
        return None
    words = [token for token, _ in tokens]
    # A word with an unquoted brace or glob is rewritten by the shell after this hook ran, so it is not judged.
    if not words or bodies or subs or expanding or any(is_op for _, is_op in tokens):
        return None
    if gate.ASSIGNMENT.match(words[0]) or os.path.basename(words[0]) in gate.WRAPPERS:
        return None
    if any(c in word for word in words for c in "$`"):
        return None
    return words


# ---- facts -----------------------------------------------------------------------------------------------------

def split_entries(text):
    """Comma-separated entries; a comma inside backticks stays part of its entry."""
    entries, current, inside = [], [], False
    for char in text:
        inside ^= char == "`"
        if char == "," and not inside:
            entries.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if inside:
        raise Prod("unclosed backtick in the facts")
    entries.append("".join(current).strip())
    return entries


def parse_entry(entry, allow_cmd, kinds=KINDS):
    kind, _, value = entry.partition(":")
    value = value.strip()
    if kind not in kinds or not value:
        raise Prod(f"facts entry `{entry}` is not in the grammar")
    if kind == "cmd":
        if not allow_cmd:
            return None  # dropping a non-prod entry can only make a target more prod
        backticked = value.startswith("`") and value.endswith("`")
        text = value.strip("`").strip() if backticked else value  # as before: inner backticks of a ticked entry stay
        if not text or (not backticked and "`" in text):
            raise Prod("a cmd: entry must be a command, in backticks or plain")
        return kind, text
    if re.search(r"\s|`", value):
        raise Prod(f"facts entry `{entry}` is not in the grammar")
    return kind, value


def approvals_value_ok(value):
    """True for `prod-only` or `no-wait`, alone or with one parenthetical note of printable characters, spaces and tabs.
    retro-scan reuses this, so both read the line the same way."""
    match = APPROVALS_VALUE.fullmatch(value)
    return bool(match) and all(c.isprintable() or c == "\t" for c in match.group(1) or "")


def parse_facts(text):
    """Facts for `Approvals: prod-only` or `no-wait` (one parenthetical note allowed). Raises Prod for prose, an unknown
    kind, an empty value, a missing or repeated line, or `Approvals: all`. A Prod `cmd:` entry may be plain or
    backticked; a Non-prod `cmd:` entry is ignored, except under no-wait, which also knows `env:` and `host:`."""
    lines = {}
    for key, value in FACT_LINE.findall(text):
        if key in lines:
            raise Prod(f"`{key}` is written twice in the facts")
        lines[key] = value
    if set(lines) != {"Approvals", "Prod targets", "Non-prod targets"}:
        raise Prod("the facts lack an Approvals, Prod targets or Non-prod targets line")
    if not approvals_value_ok(lines["Approvals"]):
        raise Prod(f"Approvals is `{lines['Approvals']}`, not prod-only")
    no_wait = lines["Approvals"].startswith(NO_WAIT)
    kinds = NO_WAIT_KINDS if no_wait else KINDS
    prod = [parse_entry(e, True, kinds) for e in split_entries(lines["Prod targets"])]
    nonprod = [parse_entry(e, no_wait, kinds) for e in split_entries(lines["Non-prod targets"])]
    return Facts(prod, [entry for entry in nonprod if entry], NO_WAIT if no_wait else "prod-only")


def is_glob(value):
    return any(c in value for c in "*?[")


def entry_matches(kind, value, name):
    if kind == "dir":  # a dir: entry covers the folder and everything below it, compared by path component
        want, have = value.casefold().strip("/").split("/"), name.casefold().split("/") if name else []
        return len(want) <= len(have) and all(fnmatch.fnmatchcase(h, w) for w, h in zip(want, have))
    return fnmatch.fnmatchcase(name, value)


def is_non_prod(facts, kind, name, shared=False):
    """Non-prod needs a Non-prod match and no Prod match. A glob Non-prod branch entry never frees a shared branch
    (the repo default or a protected name); only a literal `branch:<name>` does."""
    if any(k == kind and entry_matches(k, v, name) for k, v in facts.prod):
        return False
    return any(k == kind and entry_matches(k, v, name) and not (shared and kind == "branch" and is_glob(v))
               for k, v in facts.nonprod)


# ---- calls with one shared deadline ----------------------------------------------------------------------------

class Deadline:
    def __init__(self, seconds):
        self.end = time.monotonic() + seconds

    def left(self):
        left = self.end - time.monotonic()
        if left <= 0:
            raise Fixable("the 5 second deadline passed")
        return left


def run(argv, cwd, env, deadline):
    """stdout of argv (never through a shell). Any failure, non-zero exit or timeout means prod."""
    try:
        done = subprocess.run(argv, cwd=cwd, env=dict(env), capture_output=True, text=True, timeout=deadline.left())
    except (OSError, subprocess.SubprocessError) as error:
        raise Fixable(f"`{os.path.basename(argv[0])}` failed ({type(error).__name__})")
    if done.returncode:
        raise Fixable(f"`{os.path.basename(argv[0])}` exited {done.returncode}")
    return done.stdout


def git(path, args, env, deadline):
    return run(["git", "-C", str(path), *args], str(path), env, deadline).strip()


def common_dir(path, env, deadline):
    return os.path.realpath(os.path.join(path, git(path, ["rev-parse", "--git-common-dir"], env, deadline)))


def temp_roots():
    return gate_module().tmp_roots()


def single_root(cwd, env, deadline):
    """The one factory root of cwd. It must sit at or under the project folder Claude Code started in and share
    that folder's git common dir, so a repo nested in the project (with its own facts and origin) is never a root.
    Linked worktrees share the common dir, so worktree sessions still qualify."""
    roots = factory_roots(cwd)
    if len(roots) != 1:
        raise Prod(f"{len(roots)} factory roots found, not exactly one")
    root = Path(os.path.realpath(roots[0]))
    project = env.get("CLAUDE_PROJECT_DIR")
    if not project:
        raise Prod("CLAUDE_PROJECT_DIR is not set")
    project = os.path.realpath(project)
    if root != Path(project) and Path(project) not in root.parents:
        raise Prod("the factory root is outside the project folder")
    try:
        project_common = common_dir(project, env, deadline)
    except Prod:
        if no_wait_workspace(project, root, env, deadline):
            return root
        raise Prod("the session's project folder is not a git repo; start Claude Code in the repo or one of its "
                   "worktrees")
    if common_dir(root, env, deadline) != project_common:
        raise Prod("the factory root is not the project's repo")
    return root


def no_wait_workspace(project, root, env, deadline):
    """True when the session started in a plain folder (no .git at or above it) that holds the factory project, the
    project is the top of its own repo and its facts say no-wait. Its targets are still proven against the copy of the
    facts on GitHub, and only for that repo."""
    if any(os.path.lexists(folder / ".git") for folder in (Path(project), *Path(project).parents)):
        return False
    try:
        top = git(root, ["rev-parse", "--show-toplevel"], env, deadline)
        return os.path.realpath(top) == str(root) and read_working_facts(root).mode == NO_WAIT
    except Prod:
        return False


def blocked_location(path, root, env, deadline):
    """True when path resolves inside the project, its main checkout or a temp folder (compared case-folded, as on
    a case-insensitive disk): places a session can write without a prompt."""
    real = os.path.realpath(path).casefold()
    main_checkout = Path(common_dir(root, env, deadline)).parent
    for blocked in [str(root), str(main_checkout), *temp_roots()]:
        blocked = os.path.realpath(blocked).casefold()
        if real == blocked or real.startswith(blocked + os.sep):
            return True
    return False


def resolve_program(name, env, root, deadline):
    """The real path of the bare program on the hook's PATH, which must not be a blocked_location."""
    found = shutil.which(name, path=env.get("PATH"))
    if not found:
        raise Prod(f"`{name}` is not on PATH")
    if blocked_location(found, root, env, deadline):
        raise Prod(f"`{name}` resolves inside the project or a temp folder")
    return os.path.realpath(found)


def check_gh_transport(gh, root, cwd, env, deadline):
    """gh must send its requests to GitHub itself: its config folder is not one the session can write, and no
    `http_unix_socket` is set, globally or for github.com. gh reads the config from GH_CONFIG_DIR or
    XDG_CONFIG_HOME, so the same calls cover those. Runs before any `gh pr view` or `gh api` call."""
    for name in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME"):
        if env.get(name) and blocked_location(os.path.join(cwd, env[name]), root, env, deadline):
            raise Prod(f"`{name}` points inside the project or a temp folder")
    for host in ([], ["-h", "github.com"]):
        try:
            socket = run([gh, "config", "get", *host, "http_unix_socket"], cwd, {**env, "GH_PROMPT_DISABLED": "1"},
                         deadline)
        except Prod:
            socket = "unreadable"
        if socket.strip():
            raise Prod("gh sends its requests through a local socket (or its config cannot be read)")


def read_working_facts(root):
    try:
        return parse_facts((root / FACTS_PATH).read_text())
    except OSError:
        raise Prod("the facts file cannot be read")


def github_api(tool, args, cwd, env, deadline):
    return run([tool, "api", *args], cwd, {**env, "GH_PROMPT_DISABLED": "1"}, deadline)


def all_facts(tool, slug, working, cwd, env, deadline):
    """(default branch, [working copy, GitHub copy]). The remote copy is read from GitHub on the default branch, never
    from a local ref, which an agent can rewrite without a prompt. Any failure means prod."""
    default = github_api(tool, [f"repos/{slug}", "--jq", ".default_branch"], cwd, env, deadline).strip()
    if not default:
        raise Prod("the default branch cannot be read from GitHub")
    path = f"repos/{slug}/contents/{FACTS_PATH}?ref={quote(default, safe='')}"
    raw = github_api(tool, ["-H", "Accept: application/vnd.github.raw+json", path], cwd, env, deadline)
    return default, [working, parse_facts(raw)]


def origin_url(root, env, deadline):
    """The factory root's raw `remote.origin.url` (exactly one value, no insteadOf rewrite)."""
    lines = git(root, ["config", "--get-all", "remote.origin.url"], env, deadline).splitlines()
    if len(lines) != 1:
        raise Prod("the origin repo cannot be read")
    return lines[0]


def origin_slug(root, env, deadline):
    """owner/name of the factory root's origin, from the raw `remote.origin.url` (one value, no insteadOf rewrite).
    Never the cwd's origin: a nested repo or a rewrite there must not pick the repo whose facts are read."""
    gate = gate_module()
    match = gate.ORIGIN.search(origin_url(root, env, deadline))
    slug = gate.repo_slug("/".join(match.groups())) if match else None
    if not slug:
        raise Prod("the origin repo cannot be read")
    return slug


# ---- gh pr merge -----------------------------------------------------------------------------------------------

def parse_merge(args):
    """(selector, --match-head-commit value, -R value, delete-branch) from the words after `gh pr merge`."""
    selector, values, delete, i = None, {}, False, 0
    while i < len(args):
        arg = args[i]
        name, equals, inline = arg.partition("=") if arg.startswith("--") else (arg, "", "")
        if arg in MERGE_BOOL_FLAGS:
            delete = delete or arg in ("-d", "--delete-branch")
        elif name in MERGE_VALUE_FLAGS:
            if not equals:
                i += 1
                inline = args[i] if i < len(args) else ""
            key = {"--match-head-commit": "head", "-R": "repo", "--repo": "repo"}.get(name)
            if key and (key in values or not inline):
                raise Fixable(f"{name} is repeated or empty")
            if key:
                values[key] = inline
        elif arg.startswith("-"):
            raise Fixable(f"the flag `{arg}` is not on the allowed list")  # includes --auto and --admin
        elif selector is not None:
            raise Fixable("more than one PR selector")
        else:
            selector = arg
        i += 1
    return selector, values.get("head"), values.get("repo"), delete


def check_passed(check):
    return (check.get("status") == "COMPLETED" and check.get("conclusion") in GOOD_CONCLUSIONS) or (
        "status" not in check and check.get("state") == "SUCCESS")


def check_rollup(rollup):
    if not isinstance(rollup, list) or not rollup:
        raise Fixable("the PR has no checks")
    for check in rollup:
        if not check_passed(check):
            raise Fixable("a check is failing or still pending")


def guarded_file(path, facts):
    """True when a change to path is a production change: the facts file, agent settings, CI config or a prod dir. Under
    no-wait (in every copy of the facts) a file below `.github/` passes when a Non-prod `dir:` entry covers it."""
    path = path.casefold()
    if any(entry_matches("dir", d, path) for f in facts for k, d in f.prod if k == "dir"):
        return True
    if path.startswith(".github/") and all(f.mode == NO_WAIT and is_non_prod(f, "dir", path) for f in facts):
        return False
    return path == FACTS_PATH.casefold() or path.startswith(GUARDED_PREFIXES)


def check_files(view, facts):
    files, changed = view.get("files"), view.get("changedFiles")
    if not isinstance(files, list) or not isinstance(changed, int) or changed > MAX_CHANGED_FILES \
            or changed != len(files):
        raise Prod("the PR file list is incomplete or above 100")
    for entry in files:
        if not entry.get("filename"):
            raise Prod("the PR file list cannot be read")
        for path in filter(None, (entry.get("filename"), entry.get("previous_filename"))):
            if guarded_file(str(path), facts):
                raise Prod(f"the PR changes a guarded file (`{path}`)")


def rest_json(path, tool, cwd, env, deadline):
    """One GitHub REST answer. REST only: a Claude cloud session refuses GraphQL, and with it `gh pr view`."""
    try:
        return json.loads(github_api(tool, [path], cwd, env, deadline))
    except ValueError:
        raise Fixable("GitHub's answer cannot be read")


def read_pull(slug, number, tool, cwd, env, deadline):
    """The facts of one PR, under the names `gh pr view` gives them."""
    pull = rest_json(f"repos/{slug}/pulls/{number}", tool, cwd, env, deadline)
    base, head = pull.get("base") or {}, pull.get("head") or {}
    head_repo = str((head.get("repo") or {}).get("full_name") or "").lower()  # a deleted fork has none
    own = str((base.get("repo") or {}).get("full_name") or "").lower()
    return {"url": pull.get("html_url"), "state": pull.get("state"), "isDraft": pull.get("draft"), "baseRefName": base.get("ref"),
            "headRefName": head.get("ref"), "headRefOid": head.get("sha"), "changedFiles": pull.get("changed_files"),
            "isCrossRepository": head_repo != own if head_repo and own else None, "mergeState": pull.get("mergeable_state")}


def read_checks(slug, sha, tool, cwd, env, deadline):
    """Every check run and commit status of one commit, worded as in gh's statusCheckRollup. A partial list raises."""
    def every(path, key):
        found, last = [], None
        for page in range(1, CHECK_PAGES + 1):
            answer = rest_json(f"repos/{slug}/commits/{sha}/{path}?per_page=100&page={page}", tool, cwd, env, deadline)
            if answer[key] == last:
                break  # the same page again
            last = answer[key]
            found += last
            if len(found) >= answer["total_count"]:
                return found
            if len(last) < 100:
                break
        raise Fixable("the list of checks is incomplete")
    if not re.fullmatch(r"[0-9a-f]+", str(sha)):
        raise Prod("the PR head cannot be read")
    return [{"name": run.get("name"), "status": str(run.get("status")).upper(), "conclusion": str(run.get("conclusion")).upper()}
            for run in every("check-runs", "check_runs")] + [
        {"name": status.get("context"), "state": str(status.get("state")).upper()} for status in every("status", "statuses")]


def read_checks_and_files(view, slug, number, tool, cwd, env, deadline):
    """view with statusCheckRollup and files, read side by side to stay inside the deadline."""
    with ThreadPoolExecutor(2) as pool:
        checks = pool.submit(read_checks, slug, view["headRefOid"], tool, cwd, env, deadline)
        files = pool.submit(rest_json, f"repos/{slug}/pulls/{number}/files?per_page=100", tool, cwd, env, deadline)
        return {**view, "statusCheckRollup": checks.result(), "files": files.result()}


def view_own_pr(selector, repo, tool, cwd, env, root, deadline):
    """(PR facts, URL match) for a PR of the factory project's own repo that is not from a fork."""
    url = PR_URL.fullmatch(selector or "")
    if not (selector and (selector.isdigit() or url)):
        raise Fixable("the selector is not a PR number or URL")
    origin = origin_slug(root, env, deadline)
    gate = gate_module()
    named = [gate.repo_slug(value) for value in (repo, url and url.group(1)) if value]
    if any(slug != origin for slug in named):
        raise Prod("the PR is in another repo")
    check_gh_transport(tool, root, cwd, env, deadline)
    view = read_pull(origin, url.group(2) if url else selector, tool, cwd, env, deadline)
    view_url = PR_URL.fullmatch(str(view.get("url")))
    if not view_url or gate.repo_slug(view_url.group(1)) != origin or view.get("isCrossRepository") is not False:
        raise Prod("the PR is in another repo or comes from a fork")
    return view, view_url


def parse_close(args):
    """(selector, -R value) from the words after `gh pr close <PR> -d`. -d is required (that is the only close judged
    here); any other flag, such as `--delete-branch=true` or `-dc`, is unknown and fails closed."""
    selector, repo, delete, i = None, None, False, 0
    while i < len(args):
        arg = args[i]
        name, equals, inline = arg.partition("=") if arg.startswith("--") else (arg, "", "")
        if arg in ("-d", "--delete-branch"):
            delete = True
        elif name in ("-c", "--comment", "-R", "--repo"):
            if not equals:
                i += 1
                inline = args[i] if i < len(args) else ""
            if name in ("-R", "--repo") and (repo or not inline):
                raise Fixable(f"{name} is repeated or empty")
            repo = inline if name in ("-R", "--repo") else repo
        elif arg.startswith("-"):
            raise Fixable(f"the flag `{arg}` is not on the allowed list")
        elif selector is not None:
            raise Fixable("more than one PR selector")
        else:
            selector = arg
        i += 1
    if not delete:
        raise Fixable("only a close with -d is judged here")
    return selector, repo


def non_prod_head(view, view_url, what, tool, cwd, env, working, deadline):
    """The PR head branch of view, which must be a non-prod branch (never a shared or protected one)."""
    default, facts = all_facts(tool, view_url.group(1), working, cwd, env, deadline)
    head_name = str(view.get("headRefName") or "")
    if (not head_name or gate_module().PROTECTED_BRANCH.fullmatch(head_name)
            or not branch_non_prod(head_name, default, facts)):
        raise Prod(f"{what} a shared, prod or unlisted branch")
    return head_name


def close_verdict(args, tool, cwd, env, working, root, deadline):
    """Owner decision 2026-12-11: `gh pr close <PR> -d` may go when the PR head branch is non-prod."""
    selector, repo = parse_close(args)
    view, view_url = view_own_pr(selector, repo, tool, cwd, env, root, deadline)
    head_name = non_prod_head(view, view_url, "-d would delete", tool, cwd, env, working, deadline)
    return f"close, deleting the non-prod head `{head_name}`"


def parse_pinned(args, bool_flags=()):
    """(number, -R value) from the words after `gh pr update-branch` or `gh run rerun`: one number, exactly one -R
    (or --repo), and only the bool flags named. Anything else fails closed."""
    number, repo, i = None, None, 0
    while i < len(args):
        arg = args[i]
        name, equals, inline = arg.partition("=") if arg.startswith("--") else (arg, "", "")
        if name in ("-R", "--repo"):
            if not equals:
                i += 1
                inline = args[i] if i < len(args) else ""
            if repo or not inline:
                raise Fixable(f"{name} is repeated or empty")
            repo = inline
        elif arg in bool_flags:
            pass
        elif arg.startswith("-"):
            raise Fixable(f"the flag `{arg}` is not on the allowed list")
        elif number is not None:
            raise Fixable("more than one number")
        else:
            number = arg
        i += 1
    if not repo:
        raise Fixable("no -R <origin>")
    if not re.fullmatch(r"[0-9]+", number or ""):
        raise Fixable("the selector is not a number")
    return number, repo


def update_branch_verdict(args, tool, cwd, env, working, root, deadline):
    """`gh pr update-branch <number> -R <origin>` merges the base into the PR head: the head must be non-prod."""
    number, repo = parse_pinned(args)
    view, view_url = view_own_pr(number, repo, tool, cwd, env, root, deadline)
    head_name = non_prod_head(view, view_url, "update-branch would push to", tool, cwd, env, working, deadline)
    return f"update-branch of the non-prod head `{head_name}`"


def rerun_verdict(args, tool, cwd, env, working, root, deadline):
    """`gh run rerun <id> [--failed] -R <origin>` reruns the commit and inputs of the original run, so only a CI run
    goes: a pull_request or merge_group run of the own repo, on a non-prod branch, of a workflow no prod dir covers.
    For a merge-queue run the branch check proves nothing (its branch name is not the base it merges into): the event
    check and the prod `dir:` entries for deploying workflows are the controls."""
    run_id, repo = parse_pinned(args, ("--failed",))
    gate = gate_module()
    origin = origin_slug(root, env, deadline)
    if gate.repo_slug(repo) != origin:
        raise Prod("the run is in another repo")
    check_gh_transport(tool, root, cwd, env, deadline)
    run_info = json.loads(github_api(tool, [f"repos/{origin}/actions/runs/{run_id}"], cwd, env, deadline))
    if run_info.get("event") not in RERUN_EVENTS:
        raise Prod(f"the run event `{run_info.get('event')}` is not a pull_request or merge_group run")
    if gate.repo_slug(str((run_info.get("head_repository") or {}).get("full_name"))) != origin:
        raise Prod("the run comes from a fork")
    default, facts = all_facts(tool, origin, working, cwd, env, deadline)
    branch = str(run_info.get("head_branch") or "")
    if not branch or not branch_non_prod(branch, default, facts):
        raise Prod(f"the run branch `{branch}` is not listed as a non-prod branch (or is also prod)")
    path = str(run_info.get("path") or "").partition("@")[0]  # a PR run may carry an @ref suffix
    refuse_prod_workflow(path, facts)
    return f"rerun of a non-prod CI run on `{branch}`"


def refuse_prod_workflow(path, facts):
    if not path or any(entry_matches("dir", d, path) for f in facts for k, d in f.prod if k == "dir"):
        raise Prod(f"the workflow `{path}` is unknown or covered by a prod dir")


def parse_workflow_run(args):
    """(workflow, --ref value, -R value) from the words after `gh workflow run`: one workflow, exactly one --ref and one
    -R (or --repo), and any number of plain `-f key=value` inputs that name no prod target. Any other flag fails closed."""
    workflow, found, i = None, {}, 0
    while i < len(args):
        arg = args[i]
        name, equals, inline = arg.partition("=") if arg.startswith("--") else (arg, "", "")
        if name in ("-R", "--repo", "--ref"):
            key = "ref" if name == "--ref" else "repo"
            if not equals:
                i += 1
                inline = args[i] if i < len(args) else ""
            if key in found or not inline:
                raise Fixable(f"{name} is repeated or empty")
            found[key] = inline
        elif arg == "-f":
            i += 1
            value = args[i] if i < len(args) else ""
            if not WORKFLOW_INPUT.fullmatch(value) or PROD_INPUT.search(value):
                raise Prod("a workflow input is not plain text or may name a prod target")
        elif arg.startswith("-"):
            raise Fixable(f"the flag `{arg}` is not on the allowed list")
        elif workflow is not None:
            raise Fixable("more than one workflow")
        else:
            workflow = arg
        i += 1
    if not (workflow and found.get("ref") and found.get("repo")):
        raise Fixable("`gh workflow run` needs a workflow, --ref and -R <origin>")
    return workflow, found["ref"], found["repo"]


def ref_is_tag(tool, origin, ref, cwd, env, deadline):
    """True when `ref` also exists as a tag. A 404 means no tag; any other failure counts as prod."""
    argv = [tool, "api", f"repos/{origin}/git/ref/tags/{quote(ref, safe='/')}"]
    try:
        done = subprocess.run(argv, cwd=cwd, env={**env, "GH_PROMPT_DISABLED": "1"}, capture_output=True, text=True,
                              timeout=deadline.left())
    except (OSError, subprocess.SubprocessError) as error:
        raise Prod(f"`gh` failed ({type(error).__name__})")
    if done.returncode == 0:
        return True
    if "(HTTP 404)" in done.stderr:
        return False
    raise Prod(f"`gh` exited {done.returncode} on the tag lookup")


def workflow_run_verdict(args, tool, cwd, env, working, root, deadline):
    """`gh workflow run <id or file> --ref <branch> -R <origin>`: a dev deploy. The ref must be a real branch listed
    non-prod; the workflow file (read from GitHub by id or file name) must sit outside every prod `dir:` entry and
    inside an explicit non-prod `dir:` entry (the owner lists the dev deploy workflow once); the file on the ref must be
    the same blob as on the default branch, so a branch cannot run a workflow it changed; and inputs follow parse_workflow_run."""
    workflow, ref, repo = parse_workflow_run(args)
    origin = origin_slug(root, env, deadline)
    if gate_module().repo_slug(repo) != origin:
        raise Prod("the workflow is in another repo")
    check_gh_transport(tool, root, cwd, env, deadline)
    info = json.loads(github_api(tool, [f"repos/{origin}/actions/workflows/{quote(workflow, safe='')}"], cwd, env,
                                 deadline))
    default, facts = all_facts(tool, origin, working, cwd, env, deadline)
    if not branch_non_prod(ref, default, facts):
        raise Prod(f"the ref `{ref}` is not listed as a non-prod branch (or is also prod)")
    path = str(info.get("path") or "")
    refuse_prod_workflow(path, facts)
    if not all(any(k == "dir" and not is_glob(v) and entry_matches(k, v, path) for k, v in f.nonprod) for f in facts):
        raise Prod(f"the workflow `{path}` is not listed as a non-prod dir")
    github_api(tool, [f"repos/{origin}/git/ref/heads/{quote(ref, safe='/')}"], cwd, env, deadline)  # a branch, no tag
    if ref_is_tag(tool, origin, ref, cwd, env, deadline):
        raise Prod(f"`{ref}` is also a tag, so gh may run the tag")
    file_url = f"repos/{origin}/contents/{quote(path, safe='/')}?ref="
    shas = [github_api(tool, [file_url + quote("refs/heads/" + name, safe=""), "--jq", ".sha"], cwd, env,
                       deadline).strip() for name in (ref, default)]
    if not shas[0] or shas[0] != shas[1]:
        raise Prod(f"the workflow file on `{ref}` differs from the default branch")
    return f"workflow run on the non-prod ref `{ref}`"


def rest_merge_verdict(args, tool, cwd, env, working, root, deadline):
    """The REST merge: the proof of `gh pr merge`, plus the checks gh makes itself before it merges."""
    return merge_verdict(args, tool, cwd, env, working, root, deadline, rest=True)


def check_mergeable(before, slug, number, tool, cwd, env, deadline):
    """Read the PR again, after everything else: GitHub works mergeable_state out on the first read and says "unknown" until
    then. Nothing the proof used may have moved in between."""
    view = read_pull(slug, number, tool, cwd, env, deadline)
    if view["state"] != "open" or any(value != before.get(key) for key, value in view.items() if key != "mergeState"):
        raise Fixable("the PR is not open, or it changed during the check")
    if view["mergeState"] not in MERGE_STATES:
        raise Fixable(f"GitHub says the PR is `{view['mergeState']}`: not ready to merge, or not worked out yet (then try again "
                      "in a moment)")


def merge_verdict(args, tool, cwd, env, working, root, deadline, rest=False):
    selector, head, repo, delete = parse_merge(args)
    if not (selector and (selector.isdigit() or PR_URL.fullmatch(selector))):
        raise Fixable("the selector is not a PR number or URL")
    if not head:  # owner decision 2026-12-11: keep the pin, so GitHub merges the head that was checked
        raise Fixable("no --match-head-commit")
    gate = gate_module()
    view, view_url = view_own_pr(selector, repo, tool, cwd, env, root, deadline)
    if view.get("headRefOid") != head:
        raise Fixable("--match-head-commit differs from the PR head")
    if view.get("isDraft") is not False:
        raise Fixable("the PR is a draft")
    view = read_checks_and_files(view, view_url.group(1), view_url.group(2), tool, cwd, env, deadline)
    check_rollup(view.get("statusCheckRollup"))
    default, facts = all_facts(tool, view_url.group(1), working, cwd, env, deadline)
    check_files(view, facts)
    base = str(view.get("baseRefName") or "")
    if not base or not branch_non_prod(base, default, facts):
        raise Prod(f"the PR base `{base}` is not listed as a non-prod branch (or is also prod)")
    head_name = str(view.get("headRefName") or "")
    if delete and (not head_name or gate.PROTECTED_BRANCH.fullmatch(head_name)
                   or not branch_non_prod(head_name, default, facts)):
        raise Prod("-d would delete a shared, prod or unlisted branch")
    if rest:
        check_mergeable(view, view_url.group(1), view_url.group(2), tool, cwd, env, deadline)
    return f"merge into `{base}`, a non-prod branch, with the head pinned"


def branch_non_prod(name, default, facts):
    """True when name is a non-prod branch in every copy of the facts. The repo default and the protected names are
    shared: only a literal `branch:<name>` frees them."""
    shared = name == default or bool(gate_module().PROTECTED_BRANCH.fullmatch(name))
    return all(is_non_prod(f, "branch", name, shared) for f in facts)


# ---- the shared entry point ------------------------------------------------------------------------------------

def judge(prove, *args):
    """("non-prod", reason), ("fix", reason) or ("prod", reason) for one proof. Anything unproven is fix or prod."""
    try:
        return "non-prod", prove(*args)
    except Fixable as why:
        return "fix", str(why)
    except Prod as why:
        return "prod", str(why)
    except Exception as error:  # no code path turns an exception into allow
        return "prod", f"internal error ({type(error).__name__})"


def classify(words, cwd, env, payload):
    """("non-prod", reason) or ("prod", reason) for one simple command. Anything unproven is prod."""
    try:
        return "non-prod", prove_non_prod(words, cwd, env, payload)
    except Prod as why:
        return "prod", str(why)
    except Exception as error:  # no code path turns an exception into allow
        return "prod", f"internal error ({type(error).__name__})"


def prove_branches_non_prod(names, cwd, env, payload, repo=None, push=False):
    """Every branch in names is a non-prod branch in the working copy of the facts and in the copy on GitHub's default
    branch. Same trust rules as a merge: the main session only, gh not redirected, exactly one factory root.
    repo: the owner/name the removal targets, which must be the factory root's origin. push: a `git push` from cwd,
    whose origin push URL (after pushurl and insteadOf) must be the factory root's configured origin URL."""
    if payload.get("agent_id"):
        raise Fixable("only the main session gets an allow")
    if env.get("GH_REPO") or env.get("GH_HOST"):
        raise Fixable("the environment redirects gh")
    deadline = Deadline(DEADLINE_SECONDS)
    root = single_root(cwd, env, deadline)
    slug = origin_slug(root, env, deadline)
    if repo is not None and gate_module().repo_slug(repo) != slug:
        raise Prod("the branch is in another repo than the factory project")
    if push and git(cwd, ["remote", "get-url", "--push", "origin"], env, deadline) != origin_url(root, env, deadline):
        raise Prod("origin pushes to another URL than the factory project's origin")
    working = read_working_facts(root)
    tool = resolve_program("gh", env, root, deadline)
    check_gh_transport(tool, root, cwd, env, deadline)
    default, facts = all_facts(tool, slug, working, cwd, env, deadline)
    for name in names:
        if not gate_module().branch_name_ok(name):  # refs/heads/production would match a `branch:*` entry
            raise Prod(f"`{name}` is not a plain branch name")
        if not branch_non_prod(name, default, facts):
            raise Prod(f"the branch `{name}` is not listed as a non-prod branch (or is also prod)")
    return "removal of non-prod branch " + ", ".join(f"`{n}`" for n in names)


def classify_branches(names, cwd, env, payload, repo=None, push=False):
    """("non-prod", reason) or ("prod", reason) for removing the branches in names. Anything unproven is prod."""
    try:
        return "non-prod", prove_branches_non_prod(names, cwd, env, payload, repo, push)
    except Prod as why:
        return "prod", str(why)
    except Exception as error:  # no code path turns an exception into allow
        return "prod", f"internal error ({type(error).__name__})"


def apply_args(words):
    """The words after `apply` for `terraform|tofu [-chdir=DIR] apply ...`, else None."""
    if words[:1] and words[0] in TF_PROGRAMS:
        index = 2 if words[1:2] and words[1].startswith("-chdir=") else 1
        if words[index:index + 1] == ["apply"]:
            return words[index + 1:]
    return None


def inside(path, folder):
    return path == folder or path.startswith(folder + os.sep)


def refuse_walk_error(error):
    raise Prod("a folder under the apply folder cannot be listed")


def check_no_links(real):
    """No symlink of any name anywhere under the apply folder, `.terraform` included (RT-014 #453). The session writes
    state, lock and marker files without a prompt, so any link could move the target. A walk over LINK_WALK_ENTRIES
    entries or LINK_WALK_SECONDS asks."""
    end, seen = time.monotonic() + LINK_WALK_SECONDS, 0
    for folder, names, files in os.walk(real, onerror=refuse_walk_error):  # links are listed, never followed
        for name in (*names, *files):
            seen += 1
            if seen > LINK_WALK_ENTRIES or time.monotonic() > end:
                raise Prod("the apply folder is too big to check for symlinks")
            if os.path.islink(os.path.join(folder, name)):
                raise Prod(f"the apply folder holds a symlink (`{name}`)")


def check_terraform_dir(real):
    """The folder holds no symlink, and the backend state in `.terraform` must not point outside it."""
    check_no_links(real)
    state_dir = Path(real, ".terraform")
    try:
        state = json.loads((state_dir / "terraform.tfstate").read_text())
    except FileNotFoundError:
        return
    except (OSError, ValueError):
        raise Prod("`.terraform/terraform.tfstate` cannot be read")
    config = (state.get("backend") or {}).get("config") or {} if isinstance(state, dict) else None
    if not isinstance(config, dict):
        raise Prod("`.terraform/terraform.tfstate` has no readable backend block")
    for key in LOCAL_BACKEND_PATHS:
        value = config.get(key)
        if value is not None and not (isinstance(value, str) and inside(os.path.realpath(os.path.join(real, value)), real)):
            raise Prod(f"the backend `{key}` points outside the apply folder")


def check_folder_files(real, env, deadline):
    """No untracked, ignored or staged tfvars or override file at the top of the folder: terraform loads them silently.
    -z keeps non-ASCII names raw, so the patterns match them."""
    unreviewed = git(real, ["ls-files", "-z", "--others", "--", "."], env, deadline) + "\0" + git(
        real, ["diff", "--cached", "-z", "--name-only", "--relative", "--", "."], env, deadline)
    for name in filter(None, unreviewed.split("\0")):
        if "/" not in name and any(fnmatch.fnmatchcase(name, pattern) for pattern in UNTRACKED_TF_FILES):
            raise Prod(f"the untracked or staged file `{name}` changes what terraform applies")


def apply_target(words, args, cwd, root, env, deadline):
    """(folder relative to the project root, selected workspace) for an apply the hook can read from the command.
    The folder is the -chdir value or cwd, resolved as the kernel resolves it (symlink first, then `..`); it must be a
    real directory under the root, with no symlink anywhere on its path. The flags are an allow list and no saved
    plan file is accepted: a plan carries its own backend and workspace, so the folder does not decide its target.

    shortcut: the workspace is read from `.terraform/environment` (what `terraform workspace select` writes), so a
    backend that holds the workspace elsewhere is not seen. Upgrade by asking the backend, which needs a network call."""
    chdir = words[1][len("-chdir="):] if words[1].startswith("-chdir=") else "."
    if not chdir:
        raise Prod("-chdir is empty")
    joined = os.path.join(os.path.realpath(cwd), chdir)
    real, top = os.path.realpath(joined), str(root)
    if real != os.path.normpath(joined):
        raise Prod("the apply folder is, or sits under, a symlink")
    if not real.startswith(top + os.sep) or not os.path.isdir(real):
        raise Prod("the apply folder is not a directory inside the project")
    for arg in args:  # -auto-approve only skips terraform's own prompt, so it stays; a positional arg is a plan file
        if arg not in APPLY_FLAGS:
            raise Fixable(f"`{arg}` is not on the allowed list for an apply (a saved plan file always asks)")
    check_terraform_dir(real)
    check_folder_files(real, env, deadline)
    try:
        workspace = Path(real, ".terraform", "environment").read_text().strip() or "default"
    except FileNotFoundError:
        workspace = "default"
    except OSError:
        raise Prod("the selected workspace cannot be read")
    return os.path.relpath(real, top), workspace


def apply_check(words, args, tool, cwd, env, working, root, deadline):
    folder, workspace = apply_target(words, args, cwd, root, env, deadline)
    resolve_program(words[0], env, root, deadline)
    check_gh_transport(tool, root, cwd, env, deadline)
    _, facts = all_facts(tool, origin_slug(root, env, deadline), working, cwd, env, deadline)
    if not all(is_non_prod(f, "dir", folder) for f in facts):
        raise Prod(f"the apply folder `{folder}` is not listed as a non-prod dir (or is also prod)")
    if any(k == "workspace" and entry_matches(k, v, workspace) for f in facts for k, v in f.prod):
        raise Prod(f"the selected workspace `{workspace}` is listed as prod")
    return f"apply in `{folder}`, a non-prod folder"


GH_VERDICTS = {("gh", "pr", "close"): close_verdict, ("gh", "pr", "update-branch"): update_branch_verdict,
               ("gh", "run", "rerun"): rerun_verdict,
               ("gh", "workflow", "run"): workflow_run_verdict}  # `gh pr merge` is the default verdict


def rest_words(words):
    """The gh command a REST call stands for, when that needs a proof (merge, rerun, dispatch, update-branch), else words."""
    found = gh_rest.read(gate_module(), words[2:]) if words[:2] == ["gh", "api"] else None
    if not found:
        return words
    form, why = found
    if why:
        raise Fixable(why)
    return ["gh", *form.words] if form.op.proof else words


def prove_non_prod(words, cwd, env, payload):
    if payload.get("agent_id"):
        raise Fixable("only the main session gets an allow")
    rest = words[:2] == ["gh", "api"]
    words = rest_words(words)
    args = apply_args(words)
    shape = tuple(words[:3])
    if args is None and shape not in GH_VERDICTS and shape != ("gh", "pr", "merge"):
        raise Prod("only `gh pr merge`, `gh pr close -d`, a pinned `gh pr update-branch` or `gh run rerun`, a pinned "
                   "dev `gh workflow run` and a non-prod `terraform apply` get an allow in this version")
    if env.get("GH_REPO") or env.get("GH_HOST"):
        raise Fixable("the environment redirects gh")
    if args is not None and any(k.startswith("TF_") and v for k, v in env.items()):
        raise Fixable("a TF_* variable (workspace, data folder, arguments or a variable value) is set")
    deadline = Deadline(DEADLINE_SECONDS)
    root = single_root(cwd, env, deadline)
    tool = resolve_program("gh", env, root, deadline)
    working = read_working_facts(root)
    if args is not None:
        return apply_check(words, args, tool, cwd, env, working, root, deadline)
    verdict = GH_VERDICTS.get(shape, rest_merge_verdict if rest else merge_verdict)
    return verdict(words[3:], tool, cwd, env, working, root, deadline)


# ---- Approvals: no-wait, for owner_policy.py ---------------------------------------------------------------------

def no_wait_facts(cwd):
    """The working-copy facts of the factory project(s) of cwd when every one of them opts in with a readable
    `Approvals: no-wait`, else []. A missing, unreadable or unparseable facts file never counts as opted in. The
    working copy only turns asks into denies: whatever it lets go is proven against GitHub's copy too."""
    found = []
    for root in factory_roots(cwd):
        try:
            facts = read_working_facts(root)
        except (Prod, ValueError):
            return []
        if facts.mode != NO_WAIT:
            return []
        found.append(facts)
    return found


def opted_in(cwd):
    """True when every factory project of cwd has readable facts with `Approvals: prod-only` or `no-wait`. With `all`, a
    missing line or unreadable facts the gate treats REST calls as it did before gh_rest.py."""
    if cwd not in OPTED_IN:
        roots = factory_roots(cwd)
        try:
            OPTED_IN[cwd] = bool(roots) and all(read_working_facts(root) for root in roots)
        except (Prod, ValueError):
            OPTED_IN[cwd] = False
    return OPTED_IN[cwd]


def no_wait_proof(cwd, env, deadline):
    """(root, origin slug, gh path, default branch, [working facts, GitHub facts]), every copy opted in to no-wait."""
    if cwd in PROOFS:
        return PROOFS[cwd]
    if env.get("GH_REPO") or env.get("GH_HOST"):
        raise Fixable("the environment redirects gh")
    root = single_root(cwd, env, deadline)
    slug = origin_slug(root, env, deadline)
    tool = resolve_program("gh", env, root, deadline)
    check_gh_transport(tool, root, cwd, env, deadline)
    default, facts = all_facts(tool, slug, read_working_facts(root), cwd, env, deadline)
    if any(f.mode != NO_WAIT for f in facts):
        raise Prod("the facts on GitHub's default branch do not say `Approvals: no-wait`")
    PROOFS[cwd] = root, slug, tool, default, facts
    return PROOFS[cwd]


def prove_target(kind, name, cwd, env):
    """The target (an env: or host:) is non-prod in both copies of the facts."""
    facts = no_wait_proof(cwd, env, Deadline(DEADLINE_SECONDS))[-1]
    if not all(is_non_prod(f, kind, name) for f in facts):
        raise Prod(f"`{kind}:{name}` is not listed under Non-prod targets (or is also prod)")
    return f"{kind} `{name}`"


def prove_command(words, cwd, env):
    """The whole command equals a Non-prod `cmd:` entry in both copies of the facts, word for word (an added flag could
    move the target), and its bare program is not one the session can write."""
    deadline = Deadline(DEADLINE_SECONDS)
    root, _, _, _, facts = no_wait_proof(cwd, env, deadline)
    if not all(any(k == "cmd" and shlex.split(v) == words for k, v in f.nonprod) for f in facts):
        raise Prod("the exact command is not a Non-prod `cmd:` entry of the facts")
    if "/" not in words[0]:
        resolve_program(words[0], env, root, deadline)
    return "listed non-prod command"


def prove_shared_push(pairs, cwd, env):
    """A plain push of [(source, branch)] to shared branches of origin: every branch is non-prod, and what it adds to the
    branch on GitHub changes no guarded file (the facts and agent settings would otherwise change with no PR)."""
    deadline = Deadline(DEADLINE_SECONDS)
    root, slug, tool, default, facts = no_wait_proof(cwd, env, deadline)
    if git(cwd, ["remote", "get-url", "--push", "--all", "origin"], env, deadline) != origin_url(root, env, deadline):
        raise Prod("origin pushes to another URL than the factory project's origin")
    for source, name in pairs:
        if not branch_non_prod(name, default, facts):
            raise Prod(f"the branch `{name}` is not listed as a non-prod branch (or is also prod)")
        old = github_api(tool, [f"repos/{slug}/git/ref/heads/{quote(name, safe='/')}", "--jq", ".object.sha"], cwd, env,
                         deadline).strip()
        if not re.fullmatch(r"[0-9a-f]{40,64}", old):
            raise Prod(f"the head of `{name}` cannot be read from GitHub")
        try:
            git(cwd, ["merge-base", "--is-ancestor", old, source], env, deadline)
        except Fixable:
            raise Fixable(f"`{source}` does not contain the current head of `{name}`: fetch and merge it first")
        changed = git(cwd, ["diff", "--name-only", "--no-renames", "--no-ext-diff", "-z", old, source, "--"], env, deadline)
        for path in filter(None, changed.split("\0")):
            if guarded_file(path, facts):
                raise Prod(f"the push changes a guarded file (`{path}`)")
    return "push to non-prod " + ", ".join(name for _, name in pairs)


# ---- cmd: prod commands, for gate.py -----------------------------------------------------------------------------

def cmd_entries_of(text, root):
    """(program, remaining words) of each cmd: Prod entry in one copy of the facts. A program word with a "/" is a
    path under the repo top (stored resolved); a bare word is a PATH lookup, matched by name."""
    entries = []
    for kind, value in parse_facts(text).prod:
        words = shlex.split(value) if kind == "cmd" else []
        if words:
            program = os.path.realpath(os.path.join(root, words[0])) if "/" in words[0] else words[0]
            entries.append((program, words[1:]))
    return entries


def local_prod_entries(cwd):
    """(kind, value) of every Prod entry in the working tree's facts and in the local origin/HEAD copy. Local state only:
    these entries can only turn a command down."""
    entries, deadline = [], Deadline(2)
    for root in factory_roots(cwd):
        for read in (lambda: (root / FACTS_PATH).read_text(),
                     lambda: git(root, ["show", f"origin/HEAD:{FACTS_PATH}"], os.environ, deadline)):
            try:
                entries.extend(parse_facts(read()).prod)
            except (Prod, OSError, ValueError):
                continue
    return entries


def prod_cmd_entries(cwd):
    """The `cmd:` Prod entries from the working tree and from `git show origin/HEAD:<facts>`, each read on its own,
    so losing one copy keeps the other's entries. Local state only (risk R7): this check can only tighten."""
    if cwd not in CMD_ENTRIES:
        entries, deadline = [], Deadline(2)
        for root in factory_roots(cwd):
            readers = (lambda: (root / FACTS_PATH).read_text(),
                       lambda: git(root, ["show", f"origin/HEAD:{FACTS_PATH}"], os.environ, deadline))
            for read in readers:
                try:
                    entries.extend(cmd_entries_of(read(), root))
                except (Prod, OSError, ValueError):
                    continue
        CMD_ENTRIES[cwd] = entries
    return CMD_ENTRIES[cwd]


SHELL_VALUE_CLUSTER = re.compile(r"[-+][A-Za-z]*[oO]")  # -o, +o, -O, +O, -eo: the next word is the option's value
SHELL_VALUE_OPTIONS = {"--rcfile", "--init-file", "--emulate"}


def script_words(words):
    """words without a leading `bash|sh|zsh [options]`, or None when the shell runs a -c string (gate.py scans
    that as shell text)."""
    if not (words and os.path.basename(words[0]) in gate_module().SHELLS):
        return words
    rest = words[1:]
    while rest and rest[0][:1] in ("-", "+"):
        option, rest = rest[0], rest[1:]
        if option == "--":
            break
        if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", option):
            return None
        if SHELL_VALUE_CLUSTER.fullmatch(option) or option in SHELL_VALUE_OPTIONS:
            rest = rest[1:]
    return rest


def runs_program(word, program, cwd):
    """True when the command word runs the entry's program: a path entry by realpath; a bare entry by name, or by a
    path whose basename is the entry and whose realpath is the one PATH resolves it to."""
    if "/" in program:
        return os.path.realpath(os.path.join(cwd, word)) == program
    if word == program:
        return True
    found = shutil.which(program) if "/" in word and os.path.basename(word) == program else None
    return bool(found) and os.path.realpath(os.path.join(cwd, word)) == os.path.realpath(found)


def prod_command(words, cwd):
    """True when words run a `cmd:` Prod entry, also as `bash|sh|zsh [options] <script>`. gate.py asks for these.

    shortcut: the command word is resolved against the session cwd, so in `cd sub && ./script` the script is judged
    as if it ran from cwd. Upgrade by tracking `cd` in gate.py's scan.
    """
    try:
        words = script_words(words)
        if not words:
            return False
        return any(runs_program(words[0], program, cwd) and words[1:1 + len(rest)] == rest
                   for program, rest in prod_cmd_entries(cwd))
    except Exception:
        return False


def allow(reason, mode="prod-only"):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "permissionDecisionReason": f"Software Factory approvals: {reason} "
                                                               f"(Approvals: {mode})"}}


def main():
    try:
        payload = json.load(sys.stdin)
        command = payload["tool_input"]["command"]
        words = single_simple_command(command)
        if not words or words[0] not in PROGRAMS:
            return 0
        cwd = str(payload.get("cwd") or os.getcwd())
        verdict, reason = classify(words, cwd, os.environ, payload)
        if verdict == "non-prod":
            print(json.dumps(allow(reason, NO_WAIT if no_wait_facts(cwd) else "prod-only")))
    except Exception:  # silence: gate.py and the user's rules still decide
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
