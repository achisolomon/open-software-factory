"""PreToolUse hook (Bash) for Software Factory sessions: the only hook that may answer allow.

Under `Approvals: prod-only` in the project facts it lets two commands through without a prompt when it can prove
they touch only a non-prod target: `gh pr merge` and `terraform|tofu apply` of a saved plan. Everything else is
silence, so `gate.py` and the user's own permission rules decide. It never answers deny or ask. A missing fact, a
parse error, an exception or a timeout all mean prod, which means silence here and an ask from `gate.py`.

`classify` and `single_simple_command` are shared with `gate.py`, so both hooks judge the same command the same way.
"""

from collections import namedtuple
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

DEADLINE_SECONDS = 5  # one wall-clock budget for every git, gh and terraform call; the hook timeout is 10
PROGRAMS = ("gh", "terraform", "tofu")
FACTS_PATH = "docs/architecture/project-facts.md"
KINDS = {"branch", "tag", "dir", "workspace", "cmd"}
FACT_LINE = re.compile(r"^[ \t]*(?:[-*][ \t]+)?(Approvals|Prod targets|Non-prod targets):[ \t]*(.*?)[ \t]*$", re.M)
PR_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/pull/(\d+)")
MERGE_VALUE_FLAGS = {"-b", "--body", "-t", "--subject", "-F", "--body-file", "-A", "--author-email",
                     "--match-head-commit", "-R", "--repo"}
MERGE_BOOL_FLAGS = {"-m", "-s", "-r", "-d", "--merge", "--squash", "--rebase", "--delete-branch"}
VIEW_FIELDS = "baseRefName,url,isDraft,statusCheckRollup,headRefName,headRefOid,isCrossRepository,files,changedFiles"
GOOD_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
MAX_CHANGED_FILES = 100  # the gh listing limit: a longer list cannot be checked
GUARDED_PREFIXES = (".github/workflows/", ".claude/")
TF_FLAGS = {"-auto-approve", "-input=false", "-no-color", "-compact-warnings", "-json"}
TF_FLAG_PREFIXES = ("-lock=", "-lock-timeout=", "-parallelism=")

Facts = namedtuple("Facts", "prod nonprod")  # each a list of (kind, value)
CMD_ENTRIES = {}  # cwd -> [(program path, remaining words)]; one hook run reads the facts at most once per cwd


class Prod(Exception):
    """A fact is missing, unreadable or says prod. Always means: do not allow."""


def gate_module():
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
        tokens, bodies, subs = gate.lex(text.strip())
    except ValueError:
        return None
    words = [token for token, _ in tokens]
    if not words or bodies or subs or any(is_op for _, is_op in tokens):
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


def parse_entry(entry, allow_cmd):
    kind, _, value = entry.partition(":")
    value = value.strip()
    if kind not in KINDS or not value or (kind == "cmd" and not allow_cmd):
        raise Prod(f"facts entry `{entry}` is not in the grammar")
    if kind == "cmd":
        if not (value.startswith("`") and value.endswith("`") and value.strip("`").strip()):
            raise Prod("a cmd: entry must be a backticked command")
        return kind, value.strip("`").strip()
    if re.search(r"\s|`", value):
        raise Prod(f"facts entry `{entry}` is not in the grammar")
    return kind, value


def parse_facts(text):
    """Facts for `Approvals: prod-only`. Raises Prod for prose, an unknown kind, an empty value, a missing or
    repeated line, or `Approvals: all`."""
    lines = {}
    for key, value in FACT_LINE.findall(text):
        if key in lines:
            raise Prod(f"`{key}` is written twice in the facts")
        lines[key] = value
    if set(lines) != {"Approvals", "Prod targets", "Non-prod targets"}:
        raise Prod("the facts lack an Approvals, Prod targets or Non-prod targets line")
    if lines["Approvals"] != "prod-only":
        raise Prod(f"Approvals is `{lines['Approvals']}`, not prod-only")
    prod = [parse_entry(e, True) for e in split_entries(lines["Prod targets"])]
    nonprod = [parse_entry(e, False) for e in split_entries(lines["Non-prod targets"])]
    return Facts(prod, nonprod)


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
            raise Prod("the 5 second deadline passed")
        return left


def run(argv, cwd, env, deadline):
    """stdout of argv (never through a shell). Any failure, non-zero exit or timeout means prod."""
    try:
        done = subprocess.run(argv, cwd=cwd, env=dict(env), capture_output=True, text=True, timeout=deadline.left())
    except (OSError, subprocess.SubprocessError) as error:
        raise Prod(f"`{os.path.basename(argv[0])}` failed ({type(error).__name__})")
    if done.returncode:
        raise Prod(f"`{os.path.basename(argv[0])}` exited {done.returncode}")
    return done.stdout


def git(path, args, env, deadline):
    return run(["git", "-C", str(path), *args], str(path), env, deadline).strip()


def temp_roots():
    return gate_module().tmp_roots()


def single_root(cwd):
    roots = gate_module().factory_roots(cwd)
    if len(roots) != 1:
        raise Prod(f"{len(roots)} factory roots found, not exactly one")
    return Path(os.path.realpath(roots[0]))


def resolve_program(name, env, root):
    """The real path of the bare program on the hook's PATH, which must not sit in the project or a temp folder."""
    found = shutil.which(name, path=env.get("PATH"))
    if not found:
        raise Prod(f"`{name}` is not on PATH")
    real = os.path.realpath(found)
    for blocked in [str(root), *temp_roots()]:
        if real == blocked or real.startswith(blocked + os.sep):
            raise Prod(f"`{name}` resolves inside the project or a temp folder")
    return real


def default_branch(root, env, deadline):
    ref = git(root, ["symbolic-ref", "refs/remotes/origin/HEAD"], env, deadline)
    name = ref.removeprefix("refs/remotes/origin/")
    if not name or name == ref:
        raise Prod("the default branch cannot be read")
    return name


def read_facts(root, env, deadline):
    """Both copies of the facts, the working tree and origin's default branch. Both must parse as prod-only."""
    try:
        working = (root / FACTS_PATH).read_text()
    except OSError:
        raise Prod("the facts file cannot be read")
    remote = git(root, ["show", f"origin/HEAD:{FACTS_PATH}"], env, deadline)
    return [parse_facts(working), parse_facts(remote)]


def origin_slug(cwd, env, deadline):
    gate = gate_module()
    match = gate.ORIGIN.search(git(cwd, ["remote", "get-url", "origin"], env, deadline))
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
                raise Prod(f"{name} is repeated or empty")
            if key:
                values[key] = inline
        elif arg.startswith("-"):
            raise Prod(f"the flag `{arg}` is not on the allowed list")  # includes --auto and --admin
        elif selector is not None:
            raise Prod("more than one PR selector")
        else:
            selector = arg
        i += 1
    return selector, values.get("head"), values.get("repo"), delete


def check_rollup(rollup):
    if not isinstance(rollup, list) or not rollup:
        raise Prod("the PR has no checks")
    for check in rollup:
        done = (check.get("status") == "COMPLETED" and check.get("conclusion") in GOOD_CONCLUSIONS) or (
            "status" not in check and check.get("state") == "SUCCESS")
        if not done:
            raise Prod("a check is failing or still pending")


def check_files(view, facts):
    files, changed = view.get("files"), view.get("changedFiles")
    if not isinstance(files, list) or not isinstance(changed, int) or changed > MAX_CHANGED_FILES \
            or changed != len(files):
        raise Prod("the PR file list is incomplete or above 100")
    prod_dirs = [v for f in facts for k, v in f.prod if k == "dir"]
    for entry in files:
        path = str(entry.get("path", "")).casefold()
        if path == FACTS_PATH.casefold() or path.startswith(GUARDED_PREFIXES) \
                or any(entry_matches("dir", d, path) for d in prod_dirs):
            raise Prod(f"the PR changes a guarded file (`{entry.get('path')}`)")


def merge_verdict(args, tool, cwd, env, facts, default, deadline):
    selector, head, repo, delete = parse_merge(args)
    url = PR_URL.fullmatch(selector or "")
    if not (selector and (selector.isdigit() or url)):
        raise Prod("the selector is not a PR number or URL")
    if not head:
        raise Prod("no --match-head-commit")
    origin = origin_slug(cwd, env, deadline)
    gate = gate_module()
    named = [gate.repo_slug(value) for value in (repo, url and url.group(1)) if value]
    if any(slug != origin for slug in named):
        raise Prod("the PR is in another repo")
    view_cmd = [tool, "pr", "view", selector, *(["-R", repo] if repo else []), "--json", VIEW_FIELDS]
    view = json.loads(run(view_cmd, cwd, {**env, "GH_PROMPT_DISABLED": "1"}, deadline))
    view_url = PR_URL.fullmatch(str(view.get("url")))
    if not view_url or gate.repo_slug(view_url.group(1)) != origin or view.get("isCrossRepository") is not False:
        raise Prod("the PR is in another repo or comes from a fork")
    if view.get("headRefOid") != head:
        raise Prod("--match-head-commit differs from the PR head")
    if view.get("isDraft") is not False:
        raise Prod("the PR is a draft")
    check_rollup(view.get("statusCheckRollup"))
    check_files(view, facts)
    base = str(view.get("baseRefName") or "")
    shared = base == default or bool(gate.PROTECTED_BRANCH.fullmatch(base))
    if not base or not all(is_non_prod(f, "branch", base, shared) for f in facts):
        raise Prod(f"the PR base `{base}` is not listed as a non-prod branch (or is also prod)")
    if delete and gate.PROTECTED_BRANCH.fullmatch(str(view.get("headRefName"))):
        raise Prod("-d would delete a shared branch")
    return f"merge into `{base}`, a non-prod branch, with the head pinned"


# ---- terraform | tofu apply ------------------------------------------------------------------------------------

def parse_apply(args):
    """(-chdir value or ".", plan file) from the words after the program."""
    chdir = "."
    if args[:1] and args[0].startswith("-chdir="):
        chdir, args = args[0][len("-chdir="):], args[1:]
    if not chdir or args[:1] != ["apply"]:
        raise Prod("not `[-chdir=DIR] apply`")
    plans = []
    for arg in args[1:]:
        if not arg.startswith("-"):
            plans.append(arg)
        elif arg not in TF_FLAGS and not arg.startswith(TF_FLAG_PREFIXES):
            raise Prod(f"the flag `{arg}` is not on the allowed list")
    if len(plans) != 1:
        raise Prod("apply needs exactly one saved plan file")
    return chdir, plans[0]


def repo_top(directory):
    for folder in [Path(directory), *Path(directory).parents]:
        if (folder / ".git").exists():
            return folder
    raise Prod("the Terraform folder is not in a git repo")


def common_dir(path, env, deadline):
    return os.path.realpath(os.path.join(path, git(path, ["rev-parse", "--git-common-dir"], env, deadline)))


def workspace_of(directory, env):
    if env.get("TF_WORKSPACE"):
        return env["TF_WORKSPACE"]
    try:
        return (Path(directory) / ".terraform" / "environment").read_text().strip() or "default"
    except OSError:
        return "default"


def apply_verdict(args, tool, cwd, env, facts, root, deadline):
    chdir, plan = parse_apply(args)
    directory = os.path.realpath(os.path.join(cwd, chdir))
    if not os.path.isdir(directory):
        raise Prod("the Terraform folder does not exist")
    top = repo_top(directory)
    if common_dir(top, env, deadline) != common_dir(root, env, deadline):
        raise Prod("the Terraform folder is in another repo")
    relative = "" if directory == str(top) else os.path.relpath(directory, top).replace(os.sep, "/")
    if not all(is_non_prod(f, "dir", relative) for f in facts):
        raise Prod(f"the folder `{relative or '.'}` is not listed as a non-prod dir (or is also prod)")
    plan_path = os.path.realpath(os.path.join(directory, plan))
    if not os.path.isfile(plan_path) or os.path.commonpath([directory, plan_path]) != directory:
        raise Prod("the plan is not a file inside the Terraform folder")
    workspace = workspace_of(directory, env)
    if workspace != "default" and not all(is_non_prod(f, "workspace", workspace) for f in facts):
        raise Prod(f"the workspace `{workspace}` is not listed as non-prod (or is also prod)")
    shown = json.loads(run([tool, f"-chdir={directory}", "show", "-json", plan_path], cwd, env, deadline))
    for change in shown.get("resource_changes") or []:
        if "delete" in change["change"]["actions"]:
            raise Prod("the plan deletes or replaces a resource")
    return f"apply of a saved plan in `{relative or '.'}` that deletes nothing"


# ---- the shared entry point ------------------------------------------------------------------------------------

def classify(words, cwd, env, payload):
    """("non-prod", reason) or ("prod", reason) for one simple command. Anything unproven is prod."""
    try:
        return "non-prod", prove_non_prod(words, cwd, env, payload)
    except Prod as why:
        return "prod", str(why)
    except Exception as error:  # no code path turns an exception into allow
        return "prod", f"internal error ({type(error).__name__})"


def prove_non_prod(words, cwd, env, payload):
    if payload.get("agent_id"):
        raise Prod("only the main session gets an allow")
    program = words[0] if words else ""
    if program not in PROGRAMS:
        raise Prod("the command is not a bare gh, terraform or tofu")
    if any(env.get(key) for key in list(env) if key in ("GH_REPO", "GH_HOST", "TF_DATA_DIR")
           or key.startswith("TF_CLI_ARGS")):
        raise Prod("the environment redirects gh or terraform")
    deadline = Deadline(DEADLINE_SECONDS)
    root = single_root(cwd)
    tool = resolve_program(program, env, root)
    facts = read_facts(root, env, deadline)
    if program == "gh":
        if words[1:3] != ["pr", "merge"]:
            raise Prod("only `gh pr merge` is classified")
        return merge_verdict(words[3:], tool, cwd, env, facts, default_branch(root, env, deadline), deadline)
    return apply_verdict(words[1:], tool, cwd, env, facts, root, deadline)


# ---- cmd: prod commands, for gate.py -----------------------------------------------------------------------------

def prod_cmd_entries(cwd):
    """The `cmd:` Prod entries of the project facts as (program path, remaining words), from both copies."""
    if cwd not in CMD_ENTRIES:
        entries = []
        try:
            root, deadline = single_root(cwd), Deadline(2)
            texts = [(root / FACTS_PATH).read_text(), git(root, ["show", f"origin/HEAD:{FACTS_PATH}"], os.environ,
                                                            deadline)]
        except (Prod, OSError):
            texts = []
        for text in texts:
            try:
                for kind, value in parse_facts(text).prod:
                    words = shlex.split(value) if kind == "cmd" else []
                    if words:
                        entries.append((os.path.realpath(os.path.join(root, words[0])), words[1:]))
            except (Prod, ValueError):
                continue
        CMD_ENTRIES[cwd] = entries
    return CMD_ENTRIES[cwd]


def prod_command(words, cwd):
    """True when words run a `cmd:` Prod entry, also as `bash|sh|zsh <script>`. gate.py asks for these."""
    try:
        shells = gate_module().SHELLS
        if words and os.path.basename(words[0]) in shells and len(words) > 1 and not words[1].startswith("-"):
            words = words[1:]
        if not words:
            return False
        program = os.path.realpath(os.path.join(cwd, words[0]))
        return any(program == path and words[1:1 + len(rest)] == rest for path, rest in prod_cmd_entries(cwd))
    except Exception:
        return False


def allow(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                   "permissionDecisionReason": f"Software Factory approvals: {reason} "
                                                               "(Approvals: prod-only)"}}


def main():
    try:
        payload = json.load(sys.stdin)
        command = payload["tool_input"]["command"]
        words = single_simple_command(command)
        if not words or words[0] not in PROGRAMS:
            return 0
        verdict, reason = classify(words, str(payload.get("cwd") or os.getcwd()), os.environ, payload)
        if verdict == "non-prod":
            print(json.dumps(allow(reason)))
    except Exception:  # silence: gate.py and the user's rules still decide
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
