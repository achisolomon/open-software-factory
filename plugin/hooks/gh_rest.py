"""The REST (`gh api`) forms of the gh commands the gate knows, for sessions where GitHub's GraphQL is refused.

In a Claude cloud session only REST works, so `gh pr`, `gh issue`, `gh label` and `gh repo view` fail there. This module
only reads words: read() names the gh command a `gh api` write stands for, and gate.py, owner_policy.py and approvals.py
then judge that command as they always did. It frees nothing itself, and whatever it cannot read exactly is held:

  * the path is `repos/<owner>/<repo>/...` in plain characters: no host, query, placeholder, dot segment or encoding
  * only known flags, one method, and each field once, by a name on the operation's list. A file or a template never
    fills a field that decides where something goes: only a title, a body or a commit text may come from a file
  * no --input: its text cannot be seen

quoted_run_time_words() is the other half: when a `gh api` call with words filled in at run time is a read whatever they hold.
"""

from collections import namedtuple
import os
import re

# name; method; the path after repos/<owner>/<repo>/; fields it needs; fields it may have; proof: approvals.py must prove it
# non-prod; family: any repo of the same owner, as for the gh command
Op = namedtuple("Op", "name method path needs may proof family", defaults=((), (), False, False))
# words: the gh words after `gh` that this call stands for (None for a call that has no gh command)
Form = namedtuple("Form", "op slug fields words")

PULL = r"pulls/([1-9][0-9]*)"
OPS = (
    Op("create", "POST", r"pulls", ("title", "head", "base"), ("body", "draft", "maintainer_can_modify")),
    Op("edit", "PATCH", PULL, (), ("title", "body", "state", "base", "maintainer_can_modify")),
    Op("merge", "PUT", PULL + r"/merge", ("sha",), ("merge_method", "commit_title", "commit_message"), proof=True),
    Op("auto-merge", "PUT", PULL + r"/ccr/auto_merge", (), ("merge_method", "commit_title", "commit_message", "sha")),
    Op("update-branch", "PUT", PULL + r"/update-branch", (), ("expected_head_sha",), proof=True),
    Op("ready", "POST", PULL + r"/ccr/ready_for_review", family=True),
    Op("draft", "POST", PULL + r"/ccr/convert_to_draft", family=True),
    Op("resolve", "POST", PULL + r"/ccr/comments/[\w-]+/(?:un)?resolve", family=True),
    Op("label-create", "POST", r"labels", ("name",), ("color", "description"), family=True),
    Op("label-edit", "PATCH", r"labels/(?!\.)(?:[\w.:-]|%20)+", (), ("new_name", "color", "description"), family=True),
    Op("rerun", "POST", r"actions/runs/([1-9][0-9]*)/rerun(?:-failed-jobs)?", proof=True),
    Op("dispatch", "POST", r"actions/workflows/([\w-][\w.-]*)/dispatches", ("ref",), proof=True),
)
PATHS = {op.name: re.compile(op.path, re.A) for op in OPS}
ENDPOINT = re.compile(r"/?repos/([\w-][\w.-]*/[\w-][\w.-]*)/([\w./:%-]+)", re.A)
LOOSE = re.compile(r"/?repos/[^/]+/[^/]+/(.+?)/?", re.S)
TEXT = {"title", "body", "description", "commit_title", "commit_message"}  # free text: may come from a file
VALUES = {name: re.compile(pattern, re.A) for name, pattern in {
    "draft": "true|false", "maintainer_can_modify": "true|false", "state": "open|closed", "merge_method": "merge|squash|rebase",
    "sha": "[0-9a-f]+", "expected_head_sha": "[0-9a-f]+", "color": "[0-9A-Fa-f]{6}"}.items()}
INPUT = re.compile(r"inputs\[([A-Za-z_][\w-]*)\]", re.A)
FLAGS = {"--method", "--raw-field", "--field", "--jq", "--template", "--silent", "--include", "--header"}
HEADER = re.compile(r"accept:\s*application/(?:vnd\.github[\w.+-]*|json)|x-github-api-version:\s*[\d-]+", re.I | re.A)


def cloud():
    """True in a Claude cloud session: Claude Code sets this variable there, for hooks too."""
    return os.environ.get("CLAUDE_CODE_REMOTE") == "true"


# ---- which gh command a call stands for ------------------------------------------------------------------------------

def find(call, path):
    """The operation this gh_api_call() result is, read loosely (its path may still be refused), or None."""
    flags = call[0]
    methods = [value for name, value in flags if name == "--method"]
    method = (methods[-1] if methods else "POST" if any(n in ("--raw-field", "--field", "--input") for n, _ in flags) else "GET").upper()
    match = LOOSE.fullmatch(path)
    return next((op for op in OPS if match and op.method == method and PATHS[op.name].fullmatch(match[1])), None)


def read(gate, rest):
    """None when the words after `gh api` are none of these operations, (Form, "") for one read exactly, else (op, why)."""
    parsed = gate.gh_api_parse(rest)
    if parsed is None:
        return None
    flags, found = parsed
    endpoint = (found or [""])[0]
    op = find(parsed, re.sub(r"^https?://api\.github\.com", "", re.split(r"[?#]", endpoint, maxsplit=1)[0], flags=re.I))
    if not op:
        return None
    path = ENDPOINT.fullmatch(endpoint)
    part = PATHS[op.name].fullmatch(path[2]) if path else None
    if len(found) != 1 or not part:
        return op, "write the path plainly, as `repos/<owner>/<repo>/...`, with literal values and nothing after it"
    for name, value in flags:
        if name not in FLAGS or (name == "--header" and not HEADER.fullmatch(value.strip())):
            return op, f"leave out `{name}`: the gate cannot see what it sends"
    if sum(name == "--method" for name, _ in flags) > 1:
        return op, "name the method once"
    fields, why = read_fields(gate, op, [f for f in flags if f[0] in ("--raw-field", "--field")])
    if why:
        return op, why
    number = part[1] if part.re.groups else ""
    return Form(op, path[1], fields, gh_words(op.name, path[1], number, fields)), ""


def read_fields(gate, op, given):
    """({name: value}, "") for fields that are each on the operation's list, given once and readable, else ({}, why)."""
    fields = {}
    for flag, text in given:
        name, equals, value = text.partition("=")
        if not equals or name in fields or not (name in op.needs or name in op.may or (op.name == "dispatch" and INPUT.fullmatch(name))):
            return {}, f"give each field once, as `key=value`, and only {', '.join((*op.needs, *op.may)) or 'the path'}"
        if name not in TEXT and flag == "--field" and re.search(r"^@|[{}]", value):
            return {}, f"write `{name}` out: it may not come from a file or a placeholder"
        if name in ("head", "base", "ref") and not gate.branch_name_ok(value):
            return {}, f"name `{name}` as a plain branch of this repository"
        if name in VALUES and not VALUES[name].fullmatch(value):
            return {}, f"`{name}` has a value the gate does not know"
        if INPUT.fullmatch(name) and flag != "--raw-field":
            return {}, "give each workflow input as `-f 'inputs[key]=value'`"
        fields[name] = value
    missing = [name for name in op.needs if not fields.get(name)]
    if missing or (op.name in ("edit", "label-edit") and not fields):
        return {}, f"it needs {' and '.join(f'`{m}`' for m in missing) or 'a field to change'}"
    return fields, ""


def gh_words(op, slug, number, fields):
    """The words after `gh` of the command this operation stands for."""
    repo = ["-R", slug]
    if op == "create":
        return ["pr", "create", "--head", fields["head"], "--base", fields["base"], *repo]
    if op == "edit":
        return ["pr", "edit", number, *(["--base", fields["base"]] if "base" in fields else []), *repo]
    if op == "merge":
        return ["pr", "merge", number, "--squash", "--match-head-commit", fields["sha"], *repo]
    if op in ("ready", "draft"):
        return ["pr", "ready", number, *(["--undo"] if op == "draft" else []), *repo]
    if op == "dispatch":
        inputs = [w for name, value in fields.items() if name != "ref" for w in ("-f", f"{INPUT.fullmatch(name)[1]}={value}")]
        return ["workflow", "run", number, "--ref", fields["ref"], *inputs, *repo]
    return {"update-branch": ["pr", "update-branch", number, *repo], "rerun": ["run", "rerun", number, "--failed", *repo],
            "label-create": ["label", "create", "x", *repo], "label-edit": ["label", "edit", "x", *repo]}.get(op)


# ---- the form that goes, for the hints ------------------------------------------------------------------------------

LAPTOP = {
    "create": "gh pr create --head <branch> --title ... --body-file ...",
    "edit": "gh pr edit <number> --title ... --body-file ...",
    "merge": "gh pr merge <number> --squash --match-head-commit <sha>",
    "ready": "gh pr ready <number>", "draft": "gh pr ready <number> --undo",
    "label-create": "gh label create <name> --color <rrggbb>", "label-edit": "gh label edit <name> --color <rrggbb>",
    "rerun": "gh run rerun <id> --failed -R {slug}", "update-branch": "gh pr update-branch <number> -R {slug}",
    "dispatch": "gh workflow run <file> --ref <branch> -R {slug} -f key=value",
    "close": "gh pr close <number> -d -R {slug}",
}
REST = {
    "create": "gh api -X POST {repo}/pulls -f title=<title> -f head=<branch> -f base=<branch> -F body=@<file>",
    "edit": "gh api -X PATCH {repo}/pulls/<number> -f title=<title> -F body=@<file>",
    "merge": "gh api -X PUT {repo}/pulls/<number>/merge -f sha=<head sha> -f merge_method=squash",
    "ready": "gh api -X POST {repo}/pulls/<number>/ccr/ready_for_review",
    "draft": "gh api -X POST {repo}/pulls/<number>/ccr/convert_to_draft",
    "resolve": "gh api -X POST {repo}/pulls/<number>/ccr/comments/<comment id>/resolve",
    "label-create": "gh api -X POST {repo}/labels -f name=<name> -f color=<rrggbb>",
    "label-edit": "gh api -X PATCH {repo}/labels/<name> -f color=<rrggbb>",
    "rerun": "gh api -X POST {repo}/actions/runs/<id>/rerun-failed-jobs",
    "update-branch": "gh api -X PUT {repo}/pulls/<number>/update-branch",
    "dispatch": "gh api -X POST {repo}/actions/workflows/<file>/dispatches -f ref=<branch> -f 'inputs[<key>]=<value>'",
    "close": "gh api -X PATCH {repo}/pulls/<number> -f state=closed`, then `gh api -X DELETE {repo}/git/refs/heads/<branch>",
}
SHA_READ = {True: "gh api {repo}/pulls/<number> --jq .head.sha", False: "gh pr view <number> -R {slug} --json headRefOid"}


def form(op, slug="", rest=None):
    """The command the gate can check for one operation, as this session can run it: REST in the cloud, or when the agent
    already uses REST (rest=True), else the gh command."""
    op = "merge" if op == "auto-merge" else op
    rest = cloud() if rest is None else rest
    text = LAPTOP.get(op) if not rest else None
    slug = slug or "<owner>/<repo>"
    text = f"`{text or REST[op]}`"
    if op == "merge":
        text += f" on a PR that is ready and green, with the sha from `{SHA_READ[rest]}`"
    return text.replace("{repo}", f"repos/{slug}").replace("{slug}", slug)


# ---- words the shell fills in ------------------------------------------------------------------------------------------

# "$NAME", "${NAME}", "$1", and "$(...)" with nothing in it that could hide its end. In double quotes each is exactly one word.
# Not here, because they can become several words: $@, ${A[@]}, and zsh's $A[@].
ONE_WORD = re.compile(r"\$(?:[A-Za-z_]\w*|[0-9])(?![\w\[])|\$\{[A-Za-z_]\w*\}(?!\[)|\$\([^()`'\"\\]*\)", re.A)
READ_PATH = re.compile(r"/?[a-z][a-z-]*/[^:]*", re.A)  # literal text, so the word is a path: no flag, host or graphql
# The only commands that may stand in a Bash call next to such a read. None of them can run text twice (watch, ssh, bash -c,
# a heredoc), change what "$NAME" or `gh` means (declare -n, source, alias, trap, a function) or add words (xargs).
BESIDE = set("""gh git date basename dirname ls mkdir seq echo printf read jq head tail tee grep sed awk sort uniq wc cut tr column diff
    base64 cat sleep cd for done fi true false break continue [ test :""".split())
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!"}  # the next word starts a command
NAME = r"(?!(?i:path|fpath|functions|aliases|commands|\w*_proxy|ssl_\w*|curl_\w*)\b|IFS\b|ENV\b|HOME\b|BASH|GH_|LD_|DYLD_|XDG_)[A-Za-z_]\w*"
VARIABLE = re.compile(NAME + "=.*", re.A | re.S)
# Text this strict rule does not read: control characters, comments, `$[`, and every ${...} but a plain ${NAME}
UNSURE = re.compile(r"[\r#`]|<<|\$\[|\$\{(?![A-Za-z_]\w*\})", re.A)
MAX_COMMAND = 4000


def one_word(text):
    """True when a double-quoted word of this text is one word whatever its variables hold."""
    return not re.search(r"[$`]", ONE_WORD.sub("", text))


def plain_words(words, unsure):
    """True for one simple command of the BESIDE list in a form that sets no special variable and hides no second command."""
    if words[:2] == ["IFS=", "read"]:  # the usual line loop: IFS is only set for that read
        words = words[1:]
    name, args = words[0], words[1:]
    if name not in BESIDE or (name in unsure and name != "["):
        return False
    if name == "for":
        return len(args) > 1 and bool(re.fullmatch(NAME, args[0], re.A)) and args[1] == "in"
    if name in ("done", "fi"):
        return not args
    if name == "read":
        return all(a == "-r" or re.fullmatch(NAME, a, re.A) for a in args)
    if name == "printf" and args[:1] and args[0] in unsure:
        return False  # it could be -v, which sets a variable
    return not (name in ("printf", "test", "[") and any(a.startswith("-v") for a in args))


def plain_command(gate, text, depth=0):
    """True when every simple command of a Bash call, `$(...)` included, is a plain assignment or on the BESIDE list, read
    exactly once by the shell: no heredoc, backtick, parenthesis or function, only ASCII (zsh takes other letters in names)."""
    if depth > 3 or len(text) > MAX_COMMAND or not text.isascii() or UNSURE.search(text):
        return False
    try:
        tokens, _, subs, marks, dynamic = gate.lex_marked(text)
    except ValueError:
        return False
    unsure = {tokens[i][0] for i in marks | dynamic}
    if any(is_op and set(tok) & set("()") for tok, is_op in tokens):
        return False
    for pipeline in gate.pipelines(tokens):
        for segment in pipeline:
            words = gate.split_redirects(segment)[0]
            while words and words[0] in KEYWORDS:
                words = words[1:]
            if words and not all(VARIABLE.fullmatch(w) for w in words) and not plain_words(words, unsure):
                return False
    return all(plain_command(gate, inner, depth + 1) for inner in subs)


def quoted_run_time_words(gate, args, marked, dynamic, command):
    """The indexes in args (the words after `gh`) of the words filled in at run time, when the call is a read whatever they
    hold: a GET with no --input and no other host, where each such word is the path after literal text, or the value of --jq, --template or
    -f. Else an empty set, and the whole call stays held.

    Each must be quoted (an unquoted value can split into `-X DELETE`), and a value must follow its own literal flag word, so
    no value can shift what the next word means. command is the whole Bash command, which must be a plain_command()."""
    filled = {i for i, a in enumerate(args) if a in dynamic}
    if args[:1] != ["api"] or not filled or gate.hook_env().get("GH_HOST") or not plain_command(gate, command):
        return set()
    parsed = gate.gh_api_parse(args[1:])
    if parsed is None or len(parsed[1]) != 1 or any(args[i] in marked or not one_word(args[i]) for i in filled):
        return set()
    names = [name for name, _ in parsed[0]]
    methods = [value.upper() for name, value in parsed[0] if name == "--method"]
    if {"--input", "--hostname"} & set(names) or not (methods == ["GET"] or (not methods and not gate.GH_API_BODY & set(names))):
        return set()
    owners, i = {}, 1  # index of a value word -> the flag it belongs to
    while i < len(args):
        if gate.gh_api_parse(args[i:i + 1]) is None:  # a flag that takes the next word (gh_api_parse read the whole call)
            if i in filled:
                return set()
            owners[i + 1] = gate.gh_api_parse(args[i:i + 2])[0][-1][0]
            i += 1
        elif i in filled and args[i].startswith("-"):
            owners[i] = args[i].partition("=")[0]  # `--jq=$X`; a short cluster (-q$X) is not on the list
        i += 1
    safe = all(owners[k] in ("--jq", "--template", "--raw-field") if k in owners
               else READ_PATH.fullmatch(re.split(r"[$`]", args[k])[0]) for k in filled)
    return filled if safe else set()
