"""PreToolUse hook (Bash) for Software Factory sessions: the only hook that may answer allow.

Under `Approvals: prod-only` in the project facts it lets two commands through without a prompt when it can prove
they touch only a non-prod target: `gh pr merge` and `terraform|tofu apply` of a saved plan. Everything else is
silence, so `gate.py` and the user's own permission rules decide. It never answers deny or ask. A missing fact, a
parse error, an exception or a timeout all mean prod, which means silence here and an ask from `gate.py`.

`classify` and `single_simple_command` are shared with `gate.py`, so both hooks judge the same command the same way.
"""

from collections import namedtuple
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
import zipfile
import zlib

from factory_scope import factory_roots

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
GUARDED_PREFIXES = (".github/", ".claude/")  # CI config, issue and PR templates, CODEOWNERS and agent settings
TF_FLAGS = {"-auto-approve", "-input=false", "-no-color", "-compact-warnings", "-json"}
TF_FLAG_PREFIXES = ("-lock=", "-lock-timeout=", "-parallelism=")

Facts = namedtuple("Facts", "prod nonprod")  # each a list of (kind, value)
CMD_ENTRIES = {}  # cwd -> [(program path, remaining words)]; one hook run reads the facts at most once per cwd


class Prod(Exception):
    """A fact is missing, unreadable or says prod. Always means: do not allow."""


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
    if common_dir(root, env, deadline) != common_dir(project, env, deadline):
        raise Prod("the factory root is not the project's repo")
    return root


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


def origin_slug(root, env, deadline):
    """owner/name of the factory root's origin, from the raw `remote.origin.url` (one value, no insteadOf rewrite).
    Never the cwd's origin: a nested repo or a rewrite there must not pick the repo whose facts are read."""
    gate = gate_module()
    lines = git(root, ["config", "--get-all", "remote.origin.url"], env, deadline).splitlines()
    match = gate.ORIGIN.search(lines[0]) if len(lines) == 1 else None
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


def merge_verdict(args, tool, cwd, env, working, root, deadline):
    selector, head, repo, delete = parse_merge(args)
    url = PR_URL.fullmatch(selector or "")
    if not (selector and (selector.isdigit() or url)):
        raise Prod("the selector is not a PR number or URL")
    if not head:
        raise Prod("no --match-head-commit")
    origin = origin_slug(root, env, deadline)
    gate = gate_module()
    named = [gate.repo_slug(value) for value in (repo, url and url.group(1)) if value]
    if any(slug != origin for slug in named):
        raise Prod("the PR is in another repo")
    check_gh_transport(tool, root, cwd, env, deadline)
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
    default, facts = all_facts(tool, view_url.group(1), working, cwd, env, deadline)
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


MAX_PLAN_FILE_BYTES = 64 << 20  # the whole saved plan file, and the lock file
MAX_MANIFEST_BYTES = 1 << 20
MANIFEST = "tfconfig/modules.json"
MODULE_PREFIX = "tfconfig/m-"  # tfconfig/m-<module key>/<file>; the root module's key is ""
CONFIG_SUFFIXES = (".tf", ".tf.json")
LOCK_FILE = ".terraform.lock.hcl"
OTHER_CONFIG = "the plan was made from other configuration than the folder holds now"
# Zip records (APPNOTE 4.3): end of central directory, central directory header, local file header.
ZIP_END = struct.Struct("<4s4H2LH")  # signature, disk, directory disk, entries here, entries, size, offset, comment
ZIP_DIRECTORY = struct.Struct("<4s6H3L5H2L")  # ... flags 3, method 4, crc 7, sizes 8 and 9, name/extra/comment
ZIP_LOCAL = struct.Struct("<4s5H3L2H")  # ... flags 2, method 3, name length 9, extra length 10
ZIP_LAYOUT = "the plan file is not a readable zip in the layout Terraform writes"


def read_once(path, limit, what):
    """The bytes of a regular file of at most limit bytes, opened once without following a symlink."""
    try:
        handle = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb")
    except OSError:
        raise Prod(f"the {what} cannot be opened as a regular file")
    with handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise Prod(f"the {what} is not a regular file of at most {limit} bytes")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise Prod(f"the {what} is above {limit} bytes")
    return data


def check_zip_layout(data):
    """Prod unless data is a zip that CPython's zipfile and Go's archive/zip read the same way: no bytes before the
    first entry or after the end record, one end record with no comment and no zip64 record, a directory that ends
    at the end record, and stored or deflated entries packed back to back with their optional data descriptors."""
    end = len(data) - ZIP_END.size
    if end < 0 or not data.startswith(b"PK\x03\x04"):
        raise Prod(ZIP_LAYOUT)
    signature, disk, directory_disk, here, total, size, offset, comment = ZIP_END.unpack_from(data, end)
    if (signature != b"PK\x05\x06" or disk or directory_disk or here != total or comment or total == 0xFFFF
            or 0xFFFFFFFF in (size, offset) or data.count(b"PK\x05\x06") != 1 or b"PK\x06\x06" in data
            or b"PK\x06\x07" in data or offset + size != end):
        raise Prod(ZIP_LAYOUT)
    entries, at = [], offset
    for _ in range(total):
        if at + ZIP_DIRECTORY.size > end:
            raise Prod(ZIP_LAYOUT)
        field = ZIP_DIRECTORY.unpack_from(data, at)
        if (field[0] != b"PK\x01\x02" or field[4] not in (0, 8) or field[3] & 1 or field[13]
                or 0xFFFFFFFF in (field[8], field[9], field[16])):
            raise Prod(ZIP_LAYOUT)
        name = data[at + ZIP_DIRECTORY.size:at + ZIP_DIRECTORY.size + field[10]]
        entries.append((field[16], name, field[4], field[3], field[7:10]))
        at += ZIP_DIRECTORY.size + field[10] + field[11] + field[12]
    if at != end:
        raise Prod(ZIP_LAYOUT)
    position = 0
    for header, name, method, flags, (crc, compressed, plain) in sorted(entries):
        if header != position or header + ZIP_LOCAL.size > offset:
            raise Prod(ZIP_LAYOUT)  # a gap or an overlap
        local = ZIP_LOCAL.unpack_from(data, header)
        body = header + ZIP_LOCAL.size
        if local[0] != b"PK\x03\x04" or local[3] != method or data[body:body + local[9]] != name:
            raise Prod(ZIP_LAYOUT)
        position = body + local[9] + local[10] + compressed
        if flags & 8:  # a data descriptor follows the body
            if data[position:position + 16] != b"PK\x07\x08" + struct.pack("<3L", crc, compressed, plain):
                raise Prod(ZIP_LAYOUT)
            position += 16
    if position != offset:
        raise Prod(ZIP_LAYOUT)


def open_plan(plan_bytes):
    """The saved plan as a zip with no duplicate entry names (stdlib zipfile would return the last duplicate)."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(plan_bytes))
    except zipfile.BadZipFile:
        raise Prod("the plan file is not a readable zip")
    names = archive.namelist()
    if len(names) != len(set(names)):
        archive.close()
        raise Prod("the plan holds two entries with the same name")
    return archive


def verify_plan(plan_bytes, directory, program):
    """{name: bytes} of the plan's root module snapshot, which must equal the configuration in DIR now, so DIR's
    checks also bind the plan.

    A saved plan holds a snapshot of its root module at `tfconfig/m-/<file>` plus the manifest `tfconfig/modules.json`
    (Terraform and OpenTofu internal/plans/planfile/config_snapshot.go). The snapshot files must equal, by name, then
    by declared size, then by bytes, the .tf and .tf.json files directly in DIR (for tofu also .tofu and .tofu.json).
    Sizes are compared before any entry is read, so a huge declared entry is never decompressed.
    """
    suffixes = CONFIG_SUFFIXES + ((".tofu", ".tofu.json") if program == "tofu" else ())
    local = {entry.name: entry.stat(follow_symlinks=False).st_size for entry in os.scandir(directory)
             if entry.is_file(follow_symlinks=False) and entry.name.endswith(suffixes)}
    with open_plan(plan_bytes) as archive:
        infos = {info.filename: info for info in archive.infolist()}
        if MANIFEST not in infos:
            raise Prod("the plan has no configuration manifest")
        root = {}
        for name, info in infos.items():
            if name.startswith(MODULE_PREFIX + "/") and not name.endswith("/"):
                base = name[len(MODULE_PREFIX) + 1:]
                if "/" in base:
                    raise Prod("the plan holds a nested file in its root module")
                root[base] = info
        if not root or set(root) != set(local) or any(root[name].file_size != local[name] for name in root):
            raise Prod(OTHER_CONFIG)
        snapshot = {name: archive.read(info.filename) for name, info in root.items()}
    if any(data != Path(directory, name).read_bytes() for name, data in snapshot.items()):
        raise Prod(OTHER_CONFIG)
    return snapshot


def plan_modules(archive):
    """[(key, Dir, {file name: ZipInfo})] for each module in the plan's manifest (Terraform
    internal/plans/planfile/config_snapshot.go readConfigSnapshot; `Dir` decides which files Terraform loads)."""
    if archive.getinfo(MANIFEST).file_size > MAX_MANIFEST_BYTES:
        raise Prod("the plan's module manifest is too big to read")
    try:
        records = json.loads(archive.read(MANIFEST))
    except ValueError:
        raise Prod("the plan's module manifest is not JSON")
    if not isinstance(records, list) or not all(
            isinstance(record, dict) and {"Key", "Dir"} <= set(record) <= {"Key", "Source", "Version", "Dir"}
            and all(isinstance(value, str) for value in record.values()) for record in records):
        raise Prod("the plan's module manifest is not a list of module records")
    keys = [record["Key"] for record in records]
    roots = [record for record in records if record["Key"] == ""]
    if len(set(keys)) != len(keys) or len(roots) != 1 or roots[0]["Dir"] != ".":
        raise Prod("the plan's module manifest needs unique keys and one root module in `.`")
    files = {key: {} for key in keys}
    for info in archive.infolist():
        if not info.filename.startswith(MODULE_PREFIX):
            continue
        key, slash, name = info.filename[len(MODULE_PREFIX):].partition("/")
        if not slash or key not in files or "/" in name or not name.endswith(CONFIG_SUFFIXES):
            raise Prod(f"the plan holds `{info.filename}`, which is no file of a recorded module")
        files[key][name] = info
    return [(record["Key"], record["Dir"], files[record["Key"]]) for record in records]


def blob_id(data):
    """The git blob id of data, as GitHub's contents listing reports it in `sha`."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def github_listing(tool, slug, path, default, cwd, env, deadline):
    """GitHub's listing of the folder path (repo-relative, "." for the top) on the default branch."""
    folder = "" if path == "." else "/" + quote(path, safe="/")
    try:
        listing = json.loads(github_api(tool, [f"repos/{slug}/contents{folder}?ref={quote(default, safe='')}"], cwd,
                                        env, deadline))
    except ValueError:
        listing = None
    if not isinstance(listing, list):
        raise Prod(f"the GitHub listing of `{path}` is not a folder listing")
    return listing


def reviewed_code(plan_bytes, relative, slug, default, tool, cwd, env, deadline):
    """GitHub's listing of the root module folder, after proving that every module in the plan (the root and each
    local child) is, file for file, the code on the default branch, which only a gated merge changes. A remote module
    (under .terraform), a folder outside the repo or two modules in one folder is prod."""
    not_reviewed = f"the plan's configuration is not the reviewed code on `{default}`"
    with open_plan(plan_bytes) as archive:
        modules, paths = plan_modules(archive), {}
        for key, folder, _ in modules:
            path = posixpath.normpath(posixpath.join(relative or ".", folder))
            parts = path.split("/")
            if path.startswith("/") or parts[0] == ".." or ".terraform" in parts or path in paths.values():
                raise Prod(f"the plan uses a module that is not a folder of its own in the repo (`{folder}`)")
            paths[key] = path
        listings = {}
        for key, _, entries in modules:
            listing = github_listing(tool, slug, paths[key], default, cwd, env, deadline)
            listed = {item.get("name"): item for item in listing if isinstance(item, dict)
                      and item.get("type") == "file" and str(item.get("name")).endswith(CONFIG_SUFFIXES)}
            if set(listed) != set(entries) or any(listed[name].get("size") != entries[name].file_size
                                                  for name in entries):
                raise Prod(not_reviewed)
            if any(listed[name].get("sha") != blob_id(archive.read(info.filename)) for name, info in entries.items()):
                raise Prod(not_reviewed)
            listings[key] = listing
    return listings[""]


def reviewed_lock(directory, root_listing):
    """DIR's provider lock file, which must be a regular file equal to the root folder's copy on GitHub. Terraform
    checks every cached provider against it before it starts one (internal/command/meta_providers.go)."""
    reviewed = [item.get("sha") for item in root_listing
                if isinstance(item, dict) and item.get("type") == "file" and item.get("name") == LOCK_FILE]
    try:
        data = read_once(os.path.join(directory, LOCK_FILE), MAX_PLAN_FILE_BYTES, "provider lock file")
    except Prod:
        data = None
    if data is None or reviewed != [blob_id(data)]:
        raise Prod("the provider lock file is not the reviewed copy")
    return data


# The plan's own record of its backend and workspace, read with stdlib only (item 27). Terraform source paths:
# internal/plans/planfile/{tfplan.go,planproto/planfile.proto}, internal/plans/{plan.go,dynamic_value.go},
# internal/command/{meta_backend.go,workdir/backend_state.go}, go-cty cty/{msgpack,set_internals.go}.
MAX_PLAN_BYTES = 64 << 20
PLAN_FORMAT_VERSION = 3  # tfplanFormatVersion
MSGPACK_NUMBERS = {0xCC: ">B", 0xCD: ">H", 0xCE: ">I", 0xCF: ">Q", 0xD0: ">b", 0xD1: ">h", 0xD2: ">i", 0xD3: ">q",
                   0xCA: ">f", 0xCB: ">d"}
MSGPACK_WIDTHS = {0xD9: 1, 0xDA: 2, 0xDB: 4, 0xDC: 2, 0xDD: 4, 0xDE: 2, 0xDF: 4}  # str, array, map length bytes


def varint(data, i):
    number = 0
    for shift in range(0, 70, 7):
        if i >= len(data):
            raise Prod("the plan record is cut short")
        byte, i = data[i], i + 1
        number |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return number, i
    raise Prod("the plan record holds an overlong number")


def proto_fields(data):
    """(field number, wire type, value) of each field of one protobuf message; a shape it cannot read is prod."""
    found, i = [], 0
    while i < len(data):
        key, i = varint(data, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, i = varint(data, i)
        elif wire == 2:
            size, i = varint(data, i)
            value, i = data[i:i + size], i + size
        elif wire in (1, 5):
            value, i = None, i + (8 if wire == 1 else 4)
        else:
            raise Prod(f"the plan record uses wire type {wire}")
        if i > len(data):
            raise Prod("the plan record is cut short")
        found.append((number, wire, value))
    return found


def proto_message(data, wanted, strict=False):
    """{field number: value} of the wanted {number: wire type} fields, each at most once; strict forbids any other."""
    out = {}
    for number, wire, value in proto_fields(data):
        if number not in wanted:
            if strict:
                raise Prod(f"the plan record holds the unexpected field {number}")
            continue
        if number in out or wire != wanted[number]:
            raise Prod(f"the plan record holds field {number} twice or in the wrong form")
        out[number] = value
    return out


def msgpack_value(data, i=0, depth=0):
    """(value, next index): nil, bool, numbers, str, array, map with unique str keys. Ext, bin or any other tag is prod."""
    def take(start, size):
        if depth > 32 or start + size > len(data):
            raise Prod("the plan's backend settings are unreadable")
        return data[start:start + size]

    tag, i = take(i, 1)[0], i + 1
    if tag <= 0x7F or tag >= 0xE0:
        return (tag if tag <= 0x7F else tag - 0x100), i
    if tag in (0xC0, 0xC2, 0xC3):
        return {0xC0: None, 0xC2: False, 0xC3: True}[tag], i
    if tag in MSGPACK_NUMBERS:
        size = struct.calcsize(MSGPACK_NUMBERS[tag])
        return struct.unpack(MSGPACK_NUMBERS[tag], take(i, size))[0], i + size
    if not (0x80 <= tag <= 0xBF or tag in MSGPACK_WIDTHS):
        raise Prod(f"the plan's backend settings use the msgpack tag {tag:#04x}")
    is_text = 0xA0 <= tag <= 0xBF or tag in (0xD9, 0xDA, 0xDB)
    is_map = 0x80 <= tag <= 0x8F or tag in (0xDE, 0xDF)
    count = tag & 0x1F if is_text else tag & 0x0F  # a fix tag holds its own length
    if tag in MSGPACK_WIDTHS:
        count, i = int.from_bytes(take(i, MSGPACK_WIDTHS[tag]), "big"), i + MSGPACK_WIDTHS[tag]
    if is_text:
        try:
            return take(i, count).decode("utf-8"), i + count
        except UnicodeDecodeError:
            raise Prod("the plan's backend settings hold invalid text")
    items = []
    for _ in range(count * (2 if is_map else 1)):  # a map is a flat run of key, value, key, value
        item, i = msgpack_value(data, i, depth + 1)
        items.append(item)
    if not is_map:
        return items, i
    keys = items[::2]
    if not all(isinstance(key, str) for key in keys) or len(set(keys)) != len(keys):
        raise Prod("the plan's backend settings hold a bad map key")
    return dict(zip(keys, items[1::2])), i


def read_backend(plan_bytes):
    """(type, config, workspace) the plan recorded for its backend. Plans from Terraform and OpenTofu share the
    `Backend backend = 13` message; a plan of any other shape (state store, other version, extra fields) is prod."""
    with open_plan(plan_bytes) as archive:
        if archive.namelist().count("tfplan") != 1:
            raise Prod("the plan has no single `tfplan` entry")
        if archive.getinfo("tfplan").file_size > MAX_PLAN_BYTES:
            raise Prod("the plan record is too big to read")
        raw = archive.read("tfplan")
    top = proto_message(raw, {1: 0, 13: 2, 29: 2})
    if top.get(1) != PLAN_FORMAT_VERSION or 29 in top or 13 not in top:
        raise Prod("the plan is not format 3 with exactly one backend and no state store")
    backend = proto_message(top[13], {1: 2, 2: 2, 3: 2}, strict=True)
    msgpack = proto_message(backend.get(2, b""), {1: 2}).get(1, b"")
    config, end = msgpack_value(msgpack)
    if end != len(msgpack):
        raise Prod("the plan's backend settings have trailing bytes")
    return backend.get(1, b"").decode(), config, backend.get(3, b"").decode()


def hash_part(value):
    """One value as go-cty writes it into a set hash (cty/set_internals.go appendSetHashBytes); a form the hook does
    not reproduce exactly (floats, big numbers, non-ASCII text, objects) is prod, so a wrong guess only adds asks."""
    if value is None:
        return "~"
    if isinstance(value, bool):
        return "T" if value else "F"
    if isinstance(value, int) and abs(value) < 10 ** 10:
        return str(value)
    if isinstance(value, str) and all(0x20 <= ord(char) <= 0x7E for char in value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, list):
        return "[" + "".join(hash_part(item) + ";" for item in value) + "]"
    raise Prod("a backend setting has a form the hook cannot hash")


def hash_input(backend_type, config):
    """The bytes Terraform hashes for DIR's `backend.hash`: the tuple [type, config object], attributes sorted."""
    attributes = "".join(hash_part(config[name]) + ";" for name in sorted(config))
    return f"<{hash_part(backend_type)};<{attributes}>;>".encode()


def same_value(left, right):
    """Equality that keeps types apart: True is not 1, and 1 is not 1.0."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_value(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(map(same_value, left, right))
    return left == right


def init_record(directory):
    """(type, config, hash) from DIR's `.terraform/terraform.tfstate`, or None when DIR has no backend record."""
    try:
        record = json.loads((Path(directory) / ".terraform" / "terraform.tfstate").read_text())
    except FileNotFoundError:
        return None
    except ValueError:
        raise Prod("the folder's init record is not valid JSON")
    if not isinstance(record, dict) or "state_store" in record:
        raise Prod("the folder's init record is not a plain backend record")
    backend = record.get("backend")
    if backend is None:
        return None
    if not isinstance(backend, dict) or not isinstance(backend.get("type", ""), str):
        raise Prod("the folder's init record has an unreadable backend")
    if not backend.get("type"):
        return None
    return backend["type"], backend.get("config"), backend.get("hash")


def verify_backend(plan, directory, workspace):
    """The plan's backend and workspace must be the ones DIR is initialised with, so DIR's own facts checks cover
    the state the apply writes. `plan` is read_backend's answer, `workspace` the folder's current workspace."""
    plan_type, plan_config, plan_workspace = plan
    if not isinstance(plan_config, dict):
        raise Prod("the plan's backend settings are not an object")
    record = init_record(directory)
    if record is None:  # Terraform uses the local backend without writing a record for it
        if plan_type != "local" or any(value is not None for value in plan_config.values()):
            raise Prod("the folder has no init record and the plan does not use the implicit local backend")
    else:
        record_type, record_config, record_hash = record
        if plan_type != record_type or not same_value(plan_config, record_config):
            raise Prod("the plan's backend differs from the folder's init record")
        if type(record_hash) is not int or zlib.crc32(hash_input(record_type, record_config)) != record_hash:
            raise Prod("the folder's backend settings do not match its code hash: "
                       "partial backend settings given at init")
    if not plan_workspace or plan_workspace != workspace:
        raise Prod(f"the plan's workspace `{plan_workspace}` is not the folder's workspace `{workspace}`")


# The one backend block of the reviewed root module, read strictly (item 38): any form this reader does not know
# is prod, so a wrong guess only adds asks. HCL native syntax per line; JSON per Terraform's .tf.json mapping.
OVERRIDE_FILE = re.compile(r"(?:.*_)?override\.tf(?:\.json)?")
BACKEND_WORD = re.compile(r'backend\s*"')
BACKEND_START = re.compile(r'^\s*backend\s+"([A-Za-z0-9_-]+)"\s*\{\s*$')
BACKEND_EMPTY = re.compile(r'^\s*backend\s+"([A-Za-z0-9_-]+)"\s*\{\s*\}\s*$')
BLOCK_END = re.compile(r"^\s*\}\s*$")
CLOUD_BLOCK = re.compile(r"^\s*cloud\s*\{")
HCL_ATTRIBUTE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*(.*?)\s*$")
HCL_STRING = re.compile(r'"[^"\\]*"')
HCL_LITERALS = {"true": True, "false": False, "null": None}
NOT_CODE = "the folder's init record is not the backend in the reviewed code"


def unreadable_backend(detail):
    return Prod(f"the backend block in the reviewed code is not one the hook reads ({detail})")


def plain_string(value):
    return isinstance(value, str) and "${" not in value and "%{" not in value  # no template the hook would evaluate


def hcl_value(text):
    """A backend attribute value: a plain quoted string, a decimal integer, true, false, null or a one-line list
    of plain strings."""
    if HCL_STRING.fullmatch(text) and plain_string(text):
        return text[1:-1]
    if re.fullmatch(r"-?[0-9]+", text):
        return int(text)
    if text in HCL_LITERALS:
        return HCL_LITERALS[text]
    if text.startswith("[") and text.endswith("]"):
        items = [item.strip() for item in text[1:-1].split(",")]
        items = items[:-1] if items[-1] == "" else items  # "[]" and a trailing comma
        values = [hcl_value(item) for item in items]
        if all(isinstance(value, str) for value in values):
            return values
    raise unreadable_backend(f"the value `{text}`")


def tf_backends(text):
    """[(type, attributes)] of the backend blocks in one .tf file."""
    blocks, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        line, i = lines[i], i + 1
        if CLOUD_BLOCK.match(line):
            raise unreadable_backend("a cloud block")
        if not BACKEND_WORD.search(line):
            continue
        empty, start = BACKEND_EMPTY.match(line), BACKEND_START.match(line)
        if not (empty or start):
            raise unreadable_backend(f"the line `{line.strip()}`")
        attributes = {}
        while start:
            if i >= len(lines):
                raise unreadable_backend("an unclosed block")
            body, i = lines[i], i + 1
            if BLOCK_END.match(body):
                break
            if not body.strip() or body.strip().startswith(("#", "//")):
                continue
            attribute = HCL_ATTRIBUTE.match(body)
            if not attribute or attribute.group(1) in attributes:
                raise unreadable_backend(f"the line `{body.strip()}`")
            attributes[attribute.group(1)] = hcl_value(attribute.group(2))
        blocks.append(((empty or start).group(1), attributes))
    return blocks


def json_value(value):
    return (plain_string(value) or value is None or type(value) in (bool, int)
            or (isinstance(value, list) and all(plain_string(item) for item in value)))


def json_backends(text):
    """[(type, attributes)] of the backend blocks in one .tf.json file."""
    try:
        document = json.loads(text)
    except ValueError:
        raise unreadable_backend("a .tf.json file that is not JSON")
    terraform = document.get("terraform") if isinstance(document, dict) else None
    if not isinstance(document, dict):
        raise unreadable_backend("a .tf.json file that is not an object")
    blocks = []
    for item in terraform if isinstance(terraform, list) else ([] if terraform is None else [terraform]):
        if not isinstance(item, dict) or "cloud" in item:
            raise unreadable_backend("a terraform block that is not an object, or a cloud block")
        if "backend" not in item:
            continue
        backend = item["backend"]
        if not (isinstance(backend, dict) and len(backend) == 1):
            raise unreadable_backend("a backend that is not one {type: settings} object")
        (kind, attributes), = backend.items()
        if not isinstance(attributes, dict) or not all(json_value(value) for value in attributes.values()):
            raise unreadable_backend("a backend setting of a form the hook does not read")
        blocks.append((kind, attributes))
    return blocks


def code_backend(root_files):
    """(type, attributes) of the one backend block in the root module files {name: bytes}, or None for none."""
    blocks = []
    for name, data in root_files.items():
        if OVERRIDE_FILE.fullmatch(name):
            raise unreadable_backend(f"the override file `{name}`")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise unreadable_backend(f"`{name}` is not UTF-8")
        blocks += json_backends(text) if name.endswith(".tf.json") else tf_backends(text)
    if len(blocks) > 1:
        raise unreadable_backend("more than one backend block")
    return blocks[0] if blocks else None


def verify_record_is_code(root_files, directory):
    """DIR's init record must be the backend block of the reviewed code, so a record rewritten by hand (even with a
    matching hash) cannot pick the state an apply writes. No block means no record (the implicit local backend)."""
    code, record = code_backend(root_files), init_record(directory)
    if code is None:
        if record is not None:
            raise Prod(NOT_CODE)
        return
    kind, attributes = code
    config = record[1] if record else None
    if (record is None or record[0] != kind or not isinstance(config, dict) or not set(attributes) <= set(config)
            or not all(same_value(config[key], attributes.get(key)) for key in config)):
        raise Prod(NOT_CODE)


def show_private_copy(tool, directory, plan_bytes, cwd, env, deadline):
    """`terraform show -json` of the checked plan bytes, from a private copy in a fresh 0700 temp folder, so a
    swap of the folder's plan file during the check changes nothing that show reads. The copy is always removed."""
    folder = tempfile.mkdtemp(prefix="sf-plan-")
    try:
        copy = os.path.join(folder, "tfplan")
        with open(copy, "xb") as handle:
            handle.write(plan_bytes)
        return json.loads(run([tool, f"-chdir={directory}", "show", "-json", copy], cwd, env, deadline))
    finally:
        shutil.rmtree(folder)


def unchanged(path, checked, what):
    """True when the file at path still holds the checked bytes (compared by sha256)."""
    try:
        now = read_once(path, MAX_PLAN_FILE_BYTES, what)
    except Prod:
        return False
    return hashlib.sha256(now).digest() == hashlib.sha256(checked).digest()


def apply_verdict(program, args, tool, cwd, env, working, root, deadline):
    chdir, plan = parse_apply(args)
    directory = os.path.realpath(os.path.join(cwd, chdir))
    if not os.path.isdir(directory):
        raise Prod("the Terraform folder does not exist")
    top = repo_top(directory)
    if common_dir(top, env, deadline) != common_dir(root, env, deadline):
        raise Prod("the Terraform folder is in another repo")
    gh = resolve_program("gh", env, root, deadline)
    check_gh_transport(gh, root, cwd, env, deadline)
    slug = origin_slug(root, env, deadline)
    default, facts = all_facts(gh, slug, working, cwd, env, deadline)
    relative = "" if directory == str(top) else os.path.relpath(directory, top).replace(os.sep, "/")
    for copy in facts:
        for kind, value in copy.prod:
            if kind == "dir" and entry_matches("dir", value, relative):
                raise Prod(f"the folder `{relative}` matches the Prod dir `{value}`")
    if not all(is_non_prod(f, "dir", relative) for f in facts):
        raise Prod(f"the folder `{relative or '.'}` is not listed as a non-prod dir")
    plan_path = os.path.realpath(os.path.join(directory, plan))
    if not os.path.isfile(plan_path) or os.path.commonpath([directory, plan_path]) != directory:
        raise Prod("the plan is not a file inside the Terraform folder")
    plan_bytes = read_once(plan_path, MAX_PLAN_FILE_BYTES, "plan file")  # the only read of the plan path until the end
    check_zip_layout(plan_bytes)
    root_files = verify_plan(plan_bytes, directory, program)
    workspace = workspace_of(directory, env)
    verify_backend(read_backend(plan_bytes), directory, workspace)
    if workspace != "default" and not all(is_non_prod(f, "workspace", workspace) for f in facts):
        raise Prod(f"the workspace `{workspace}` is not listed as non-prod (or is also prod)")
    # shortcut: OpenTofu backend blocks may use variables and its plans may be encrypted, so a tofu apply is never
    # allowed; upgrade when an owner needs non-prod tofu applies.
    if program == "tofu":
        raise Prod("an OpenTofu apply of a saved plan is always prod: its backend can come from -var, its plan encrypted")
    root_listing = reviewed_code(plan_bytes, relative, slug, default, gh, cwd, env, deadline)
    lock_bytes = reviewed_lock(directory, root_listing)
    verify_record_is_code(root_files, directory)
    shown = show_private_copy(tool, directory, plan_bytes, cwd, env, deadline)
    for change in shown.get("resource_changes") or []:
        if "delete" in change["change"]["actions"]:
            raise Prod("the plan deletes or replaces a resource")
    # shortcut: the gap between this last hash and Terraform's own read of the plan and lock file stays open (note
    # §3.6 R8, accepted by the owner). Closing it needs Terraform to read the checked bytes, which only an
    # `updatedInput` rewrite could do, and Claude Code does not merge `updatedInput` reliably across sibling hooks.
    if not (unchanged(plan_path, plan_bytes, "plan file")
            and unchanged(os.path.join(directory, LOCK_FILE), lock_bytes, "provider lock file")):
        raise Prod("the plan or lock file changed while the hook checked it")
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
    root = single_root(cwd, env, deadline)
    tool = resolve_program(program, env, root, deadline)
    working = read_working_facts(root)
    if program == "gh":
        if words[1:3] != ["pr", "merge"]:
            raise Prod("only `gh pr merge` is classified")
        return merge_verdict(words[3:], tool, cwd, env, working, root, deadline)
    return apply_verdict(program, words[1:], tool, cwd, env, working, root, deadline)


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
