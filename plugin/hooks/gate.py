"""PreToolUse hook (Bash) for Software Factory sessions.

Asks before irreversible, external or locally destructive commands (contract
rules 9.7 and 9.12) and denies shell file writes by factory subagents (rule
9.12). The Product Manager and Project Manager may run only `gh` from the
shell. It never answers allow (only approvals.py and approval_ledger.py may), so the user's own
permission rules still decide everything it does not flag. When unsure, it asks.

In a project whose facts say `Approvals: no-wait` it never asks: owner_policy.py
turns every ask into go or a deny that says what to do instead.
"""

import codecs
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from urllib.parse import parse_qs, urlsplit

from factory_scope import factory_roots
try:
    import gh_rest
except BaseException:  # without it no REST form is read: every `gh api` write asks as it did before
    gh_rest = None
try:
    from host_mode import in_container
except BaseException:  # a missing or broken host_mode.py means laptop mode: every ask stays
    def in_container():
        return False

try:
    from approvals import classify, classify_branches, opted_in, prod_command, single_simple_command
except BaseException:  # a broken approvals.py must change nothing in the gate: every merge and apply still asks
    def single_simple_command(text):
        return None

    def classify_branches(names, cwd, env, payload, repo=None, push=False):
        return "prod", "approvals.py is unavailable"

    def classify(words, cwd, env, payload):
        return "prod", "approvals.py is unavailable"

    def opted_in(cwd):
        return False

    def prod_command(words, cwd):
        return False

try:
    import owner_policy
    from approvals import no_wait_facts
except BaseException:  # without the policy module nothing is opted in: every ask stays an ask
    owner_policy = None

    def no_wait_facts(cwd):
        return []

FACTORY_AGENTS = {path.stem for path in (Path(__file__).resolve().parents[1] / "agents").glob("*.md")}
GH_ONLY = {"product-manager", "project-manager"}  # their Bash exists for GitHub issues and the board, nothing else
GH_ONLY_WHY = ("Software Factory gate: this agent may run only `gh` from the shell "
               "(GitHub issues and the Project board). Use Read, Grep, Glob, Edit or Write for everything else.")
MAX_DEPTH = 6
EXTERNAL = "irreversible or external (contract rule 9.7)"
LOCAL = "a local destructive action (contract rule 9.12)"
UNPARSED = "a command the gate could not fully parse, so it asks (contract rule 9.7)"
PROD_COMMAND = "a command the project facts list under Prod targets (contract rule 9.7)"
PIPED_SHELL = "a shell running commands from a pipe the gate cannot read (contract rule 9.7)"
REMOTE_CONFIG = "a change to where git or gh sends requests, which the approvals check relies on (contract rule 9.7)"
UNQUOTED = ("a gh api call whose path is filled in at run time, which could add flags to it. For a read, put the whole path in double "
            "quotes and start it with literal text: `gh api \"repos/<owner>/<repo>/...$VAR...\"` (contract rule 9.7)")
CONTAINER_QUIET = {UNPARSED, UNQUOTED}  # the asks that container host mode drops

OP_CHARS = set(";&|()<>")
OP_RE = re.compile(r";;|&&|\|\||\|&|<<<|<<-|<<|>>|&>>|&>|>&|<&|>\||<>|[;&|()<>]")
WRITE_OPS = {">", ">>", ">|", "&>", "&>>", "<>"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "fish"}
PYTHON = re.compile(r"python(\d+(\.\d+)*)?")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
PY_MODE = r"(?:mode\s*=\s*)?['\"](?:[wax][bt+]{0,2}|r\+b?|rb\+)['\"]"
PY_WRITE = re.compile(  # open(path, "w"), Path.open("w"), write_text(, write_bytes(
    r"write_text\(|write_bytes\(|\bopen\((?:[^()]|\([^()]*\))*?,\s*" + PY_MODE + r"|\.open\(\s*" + PY_MODE, re.S
)
GRAPHQL_MUTATION = re.compile(r"\bmutation\b", re.I)  # a mutation asks unless every root field is in GRAPHQL_ALLOWED
GRAPHQL_UNREADABLE = re.compile(r"query=@|^--input")  # the query text comes from a file or stdin: unreadable here
GRAPHQL_TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[_A-Za-z]\w*|[{}()\[\]:@]')
# Constructs the root-field reader does not parse: a mutation document holding any of them asks (fail closed).
GRAPHQL_UNPARSED = ("...", "fragment", '"""', "#", "\r")
GRAPHQL_KEYWORDS = ("mutation", "query", "subscription", "fragment")
# Mutations that pass. A mutation names its target by node ID, so the same-owner check cannot see the repo: only
# sub-issue and board moves are here. Comments, closes and labels have gh CLI forms that do get the owner check.
GRAPHQL_ALLOWED = frozenset({
    "addSubIssue", "removeSubIssue", "reprioritizeSubIssue", "addProjectV2ItemById", "updateProjectV2ItemFieldValue",
})
# Text flags of the issue-family gh commands: a run-time word that is only their value cannot pick the rule.
ISSUE_TEXT_FLAGS = {"--body", "-b", "--title", "-t", "--comment", "-c", "--body-file", "-F"}
ISSUE_TEXT_ASSIGN = tuple(f + "=" for f in ISSUE_TEXT_FLAGS if f.startswith("--"))
ISSUE_GROUPS = {"issue", "label", "project"}
PR_FAMILY = {"comment", "create", "ready", "close", "reopen"}  # a merge into production is the prod change, not these
API_BRANCH_REF = re.compile(r"repos/([^/]+/[^/]+)/git/refs/heads/(.+)")
# gh pr create flags that take no value: a --head right after one of them is a flag, not that flag's value
PR_CREATE_BOOL = {"--draft", "-d", "--fill", "-f", "--fill-first", "--fill-verbose", "--web", "-w", "--editor", "-e",
                  "--no-maintainer-edit", "--dry-run"}
ISSUE_NOT_FAMILY = {"develop"}  # `gh issue develop` creates a branch, so it keeps the exact-repo rule
OWNER_FLAGS = ("--owner", "--target-owner")  # gh project: the account the command works on
FALLBACK = re.compile(
    r"\bgit\b[^\n;&|]*\b(push|reset|clean|branch|checkout|restore|stash)\b"
    r"|\bgh\s+(pr|release|repo|secret|variable|workflow|issue|api)\b"
    r"|\brm\s+-"
    r"|\b(terraform|tofu|pulumi|kubectl|helm|vercel|netlify|flyctl|fly|wrangler|firebase|gcloud|aws|supabase|twine)\s"
    r"|\bcf\s+deploy\b"
    r"|\b(npm|pnpm|yarn|cargo)\b[^\n;&|]*\bpublish\b"
    r"|\bdocker\b[^\n;&|]*\b(push|volume|prune|down)\b"
    r"|\b(psql|mysql|mariadb|mongosh|mongo|redis-cli|dropdb|mysqladmin|pg_restore|mongorestore)(?![\w.-])"
    r"|\b(sed|perl)\s[^\n;&|]*\s-\w*i"
    r"|\b(bash|sh|zsh|eval)\s"
    r"|\bpython[\d.]*\s[\s\S]*(write_text|write_bytes|open\()"
)

RISKY = re.compile(r"\b(push|reset|clean|delete|deploy|apply|destroy|publish|merge|rm)\b")
# container mode keeps asking when the raw text holds RISKY or any of these words
CONTAINER_RISKY = re.compile(
    RISKY.pattern + r"|\b(git\s+push|terraform|gcloud|kubectl|firebase|aws|az|curl|wget|ssh|scp|eval)\b")
# gh in a container runs on the owner's token scoped to the factory repos (contents, PRs, issues), so a compound
# command with gh in it no longer asks. These gh forms still ask: a write method on gh api, a method, subcommand or
# alias built at run time, and the subcommands that reach past PR and issue work.
CONTAINER_GH_RISKY = re.compile(
    r"\b(post|put|patch|delete)\b|(-X|--method)[\s=]*[$`\"']|\bgh\s+[$`\"'{]"
    r"|\bgh\s+(secret|auth|repo|release|ruleset|ssh-key|gpg-key|extension|alias|config|codespace|attestation"
    r"|cache\s+delete|variable\s+(set|delete)|workflow\s+(enable|disable))\b", re.I)

# Wrappers that run the rest of the line as a command, with the options that take a separate value.
WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-t", "-D", "-T", "--user", "--group", "--host",
             "--prompt", "--chdir", "--role", "--type", "--other-user", "--close-from", "--command-timeout"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir", "--split-string"},
    "command": set(), "builtin": set(), "exec": {"-a"}, "time": set(), "nohup": set(),
    "nice": {"-n", "--adjustment"}, "ionice": {"-c", "-n", "-p"},
    "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "stdbuf": {"-i", "-o", "-e"}, "caffeinate": {"-t", "-w"},
    "xargs": {"-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "--max-args", "--max-procs", "--max-lines",
              "--delimiter", "--eof", "--max-chars", "--arg-file"},
    "parallel": {"-j", "--jobs", "-a", "--arg-file", "-I", "--replace", "-d", "--delimiter", "-n", "--max-args",
                 "-S", "--sshlogin", "--colsep", "-C"},
    "npx": {"-p", "--package", "-c", "--call"}, "bunx": {"-p", "--package"},
    "coproc": set(), "!": set(), "{": set(), "if": set(), "then": set(), "elif": set(), "else": set(), "do": set(),
    "while": set(), "until": set(), "watch": {"-n", "--interval"},
}
CLI_ALIASES = {"netlify-cli": "netlify", "firebase-tools": "firebase", "flyctl": "fly"}
NO_WAIT_ALIASES = {"awscli": "aws", "aws-cli": "aws", "ntl": "netlify", "hub": "gh", "eas-cli": "eas"}
TWO_WORD_WRAPPERS = {("npm", "exec"), ("pnpm", "exec"), ("pnpm", "dlx"), ("yarn", "dlx"), ("yarn", "exec"),
                     ("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("bundle", "exec")}
TWO_WORD_ARGS = {"-p", "--package", "-c", "--call", "-w", "--workspace", "--with", "--from"}
STRING_OPTS = {"-S", "--split-string", "-c", "--call"}  # wrapper option values that are command strings

GH_ASK = {
    "pr": {"merge"},  # the other PR verbs are PR_FAMILY: they pass for repos of the session's owners
    "release": {"delete", "delete-asset", "upload"},  # create and edit pass for the session's repo (owner decision 2026-12-11)
    "repo": {"create", "delete", "edit", "rename", "archive", "set-default"},  # set-default moves where gh pr goes
    "config": {"set"},  # e.g. http_unix_socket or a host's settings: where gh sends its requests
    "secret": {"set", "delete", "remove"},
    "variable": {"set", "delete", "remove"},
    "workflow": {"run", "enable", "disable"},
    "issue": {"delete", "transfer"},
    "label": {"delete"},
    "project": {"delete", "field-delete", "item-delete"},
    "alias": {"set", "import", "delete"},  # an alias can turn a harmless-looking `gh mm 12` into a merge
    "extension": {"install", "upgrade", "exec", "remove"},
    "ext": {"install", "upgrade", "exec", "remove"},
}
# Top-level gh commands. Anything else is an alias or an extension, which the gate cannot read.
GH_BUILTIN = {"accessibility", "agent-task", "alias", "api", "attestation", "auth", "browse", "cache", "codespace",
              "completion", "config", "copilot", "extension", "ext", "gist", "gpg-key", "help", "issue", "label",
              "licenses", "org", "pr", "preview", "project", "release", "repo", "ruleset", "run", "search", "secret",
              "ssh-key", "status", "variable", "version", "workflow"}
# gh api flags, read as spf13/pflag reads them (flag.go parseSingleShortArg): a value flag takes the next word
# whatever it starts with, or the rest of its word (-XPUT, -X=PUT, -iXPUT).
GH_API_SHORT = {"X": "--method", "H": "--header", "f": "--raw-field", "F": "--field", "q": "--jq", "t": "--template",
                "p": "--preview", "i": "--include", "h": "--help"}
GH_API_VALUE = {"--method", "--header", "--raw-field", "--field", "--input", "--jq", "--template", "--preview",
                "--hostname", "--cache"}
GH_API_BOOL = {"--include", "--paginate", "--slurp", "--silent", "--verbose", "--help"}
GH_API_BODY = {"--raw-field", "--field", "--input"}  # any of these makes gh send POST unless a method is given
API_ISSUES = re.compile(r"repos/[^/]+/[^/]+/issues(?:/.*)?", re.S)
# One link or one label off one issue: put back with one call. Not every label at once, a comment or the label itself.
API_ISSUE_UNLINK = re.compile(r"repos/[^/]+/[^/]+/issues/\d+/(?:sub_issue|dependencies/blocked_by/\d+|labels/[^/\s]+)")
API_PLACEHOLDERS = ("{owner}", "{repo}", "{branch}")  # gh fills these in itself; the shell leaves them alone
CONFIG_READ_FLAGS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list"}
# The only options a reading `git config` may carry; any other option word (a bundle such as -lz, --comment, --value,
# --url, --fixed-value, a write option) makes the call a write.
CONFIG_READ_OPTIONS = {"--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list", "--global", "--local",
                       "--system", "--worktree", "-f", "--file", "--blob", "--show-origin", "--show-scope", "-z",
                       "--null", "--type", "--bool", "--int", "--bool-or-int", "--path", "--expiry-date", "--default",
                       "--includes", "--no-includes", "--name-only", "--all", "--regexp", "--show-names"}
CONFIG_WRITE_SUBS = {"set", "unset", "rename-section", "remove-section", "edit"}
CONFIG_VALUE_OPTS = {"-f", "--file", "--blob", "--default", "--type"}
GH_READ_VERBS = {"list", "view", "status", "diff", "checks", "download", "watch", "get", "browse", "checkout"}
GH_READ_GROUPS = {"search", "browse", "status"}
# `gh run view $id`: gh picks the subcommand from the first two words, so once both are literal and only read, a word
# filled in at run time can change what is read, never what is done.
GH_FIXED_READS = {(g, v) for g in ("pr", "run", "issue", "workflow")
                  for v in ("list", "view", "status", "checks", "diff", "watch")}
TEST_PROGRAMS = ("[", "[[", "test")  # they only compare words; a $(...) inside one is scanned on its own
# The host is anchored: only https://[user[:pass]@]github.com/, ssh://git@github.com/ or git@github.com: may come
# before owner/repo, so a path that merely contains github.com (https://evil.example/github.com/me/own) never matches.
ORIGIN = re.compile(r"^(?:https://(?:[^@/?#\\\s]+@)?github\.com/|ssh://git@github\.com/|git@github\.com:)"
                    r"([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", re.I)
API_REPO = re.compile(r"/?repos/([^/]+)/([^/?#]+)")
API_URL = re.compile(r"https?://([^/]+)(/.*)?$", re.I)
HOOK_ENV = ("PGHOST", "PGHOSTADDR", "PGSERVICE", "DATABASE_URL", "MYSQL_HOST", "GH_REPO", "GH_HOST",
            "DOCKER_HOST", "DOCKER_CONTEXT")
ISSUE_URL = re.compile(r"https?://([^/]+)/([^/]+)/([^/]+)(?:/.*)?$", re.I)
DOCKER_ARGS = {"--context", "-c", "-H", "--host", "--config", "-l", "--log-level", "-f", "--file", "-p",
               "--project-name", "--profile", "--env-file", "--project-directory", "-u", "--user", "-e", "--env",
               "-w", "--workdir"}
DB_STATEMENT_FLAGS = {"psql": ("-c", "--command"), "mysql": ("-e", "--execute"), "mariadb": ("-e", "--execute"),
                      "mongosh": ("--eval",), "mongo": ("--eval",), "redis-cli": (), "dropdb": (),
                      "mysqladmin": (), "pg_restore": (), "mongorestore": ()}
SSH_VALUE_FLAGS = {"-p", "-i", "-l", "-o", "-F", "-J", "-L", "-R", "-D", "-b", "-c", "-e", "-E", "-I", "-m", "-O",
                   "-Q", "-S", "-w", "-W", "-B"}
SSH_FLAG_CLUSTER = re.compile(r"-[46AaCfGgKkMNnqsTtVvXxYy]+[pilFJLRDbcEeIOQSwWBmo]")  # no-value letters, then one with
SSH_RUNS_COMMAND = re.compile(r"(?:remote|proxy|local)command\s*=", re.I)
NO_VALUE_FLAGS = "AtqXaEsS1"  # psql and mysql letters that take no value, so "-tAhHOST" still names a host
DB_VALUE_FLAGS = {"-U", "--username", "-p", "--port", "-u", "--user", "--password", "-P", "-a", "-n", "-f", "--file"}
REDIS_VALUE_FLAGS = DB_VALUE_FLAGS | {"-h", "--host", "-s", "-r", "-i", "-x", "--pass"}
REDIS_READS = {"GET", "MGET", "EXISTS", "TTL", "PTTL", "TYPE", "KEYS", "SCAN", "HGET", "HGETALL", "HMGET", "HKEYS",
               "HVALS", "HLEN", "LLEN", "LRANGE", "LINDEX", "SCARD", "SMEMBERS", "SISMEMBER", "ZCARD", "ZRANGE",
               "ZSCORE", "STRLEN", "DBSIZE", "INFO", "PING"}
DB_ENV = {"PGHOST", "PGHOSTADDR", "PGSERVICE", "DATABASE_URL", "MYSQL_HOST"}
DB_URI = re.compile(r"(?:postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|rediss)://", re.I)
CONNINFO_HOST = re.compile(r"(?:^|\s)(?:host|hostaddr)\s*=\s*(\S+)")
AMBIGUOUS_HOST_FLAGS = re.compile(  # a short cluster with "h" that option_values skips; -pVALUE is a port or password
    rf"-(?![{NO_VALUE_FLAGS}]*h)(?!p)[^-]\w*h")
COMMENT = re.compile(r"/\*.*?\*/", re.S)
LOCAL_HOST = re.compile(r"localhost|[\w.-]*\.localhost|127(?:\.\d{1,3}){3}|::1", re.I)
DROP_DATABASE = re.compile(r"\bdrop\s+(?:database|schema)\b|dropDatabase", re.I)
SQL_READ_HEAD = re.compile(r"\s*(?:select|show|explain)\b|\s*\\", re.I)
SQL_WRITE_WORD = re.compile(
    r"\b(insert|update|delete|drop|truncate|alter|create|grant|revoke|merge|copy|call|do|into|outfile|analyze)\b", re.I)
SQL_READ_META = re.compile(r"\\(?:d[A-Za-z+]*|l\+?)(?![A-Za-z0-9_])")  # \d..., \l, \dt: describe and list only
KUBE_ARGS = {"-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s", "--server", "--token"}
KUBE_WRITES = {"apply", "create", "delete", "patch", "replace", "scale", "edit", "rollout", "drain"}
HELM_ARGS = {"-n", "--namespace", "--kube-context", "--kubeconfig"}
WHOLE_TREE = {".", "./", ":/", "*"}
LEX_BUDGET = [5000]  # lex() calls allowed per hook run
NO_WAIT_SECONDS = 7  # under no-wait a hook that ran into its 10 s timeout would let the command through, so it denies first


class OutOfTime(BaseException):
    """The no-wait checks took too long (raised by the timer, so no `except Exception` swallows it)."""



def close_paren(text, i):
    """Index of the ")" that closes a "(" opened just before i, or -1. Ignores quotes (fails toward more scanning)."""
    depth = 1
    for j in range(i, len(text)):
        if text[j] == "(":
            depth += 1
        elif text[j] == ")":
            depth -= 1
            if depth == 0:
                return j
    return -1


def raw_substitutions(text):
    """Command substitutions in an unquoted heredoc body, where quotes do not protect anything."""
    subs, i = [], 0
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "`":
            end = text.find("`", i + 1)
            if end < 0:
                raise ValueError("open backtick")
            subs.append(text[i + 1:end])
            i = end + 1
        elif text.startswith("$(", i):
            end = close_paren(text, i + 2)
            if end < 0:
                raise ValueError("open substitution")
            subs.append(text[i + 2:end])
            i = end + 1
        else:
            i += 1
    return subs


def lex(text):
    """Split shell text into tokens (text, is_operator), heredoc bodies (body, quoted) and command substitutions.

    Raises ValueError on an unclosed quote, substitution or heredoc, or when the lexing budget runs out.
    """
    return lex_marked(text)[:3]


def lex_marked(text):
    """lex plus two values. Fourth: the indexes of tokens the shell expands after the hook has judged them, because
    they hold an unquoted brace, glob character, a leading ~ or =, a ~ right after an unquoted = or :, or a $, $(,
    backtick, <( or >( outside all quotes (one word can become several at run time). Fifth, `dynamic`: the indexes
    of tokens whose text the shell fills in at run time, because they hold a $ or a backtick outside single and
    ANSI-C quotes, or a <( or >( substitution."""
    LEX_BUDGET[0] -= 1
    if LEX_BUDGET[0] < 0:  # bounds the substitution retries below on hostile input
        raise ValueError("lexing budget exhausted")
    tokens, bodies, subs, pending, marks, dynamic = [], [], [], [], set(), set()
    word, started, quoted, expands, filled, last = [], False, False, False, False, ""
    i, n = 0, len(text)

    def flush():
        nonlocal word, started, quoted, expands, filled, last
        if started:
            tokens.append(("".join(word), False))
            if expands:
                marks.add(len(tokens) - 1)
            if filled:
                dynamic.add(len(tokens) - 1)
            if len(tokens) > 1 and tokens[-2][1] and tokens[-2][0] in ("<<", "<<-"):
                pending.append(("".join(word), tokens[-2][0] == "<<-", quoted))
        word, started, quoted, expands, filled, last = [], False, False, False, False, ""

    def substitution(j):
        if text[j] == "`":
            end = text.find("`", j + 1)
            if end < 0:
                raise ValueError("open backtick")
            subs.append(text[j + 1:end])
            return end + 1
        end = close_paren(text, j + 2)
        if end < 0:
            raise ValueError("open substitution")
        # A heredoc body inside $( ) may hold an unmatched ")" (a "1) item" list). When the naive
        # match does not lex, take the first later ")" whose inner text does.
        candidate = end
        for _ in range(50 if "<<" in text[j + 2:end] else 1):
            try:
                lex(text[j + 2:candidate])
                end = candidate
                break
            except ValueError:
                candidate = text.find(")", candidate + 1)
                if candidate < 0:
                    break
        subs.append(text[j + 2:end])
        return end + 1

    def read_bodies(j):
        for delim, tabs, is_quoted in pending:
            pos = j
            while True:
                if pos >= n:
                    raise ValueError("heredoc without its closing delimiter")
                end = text.find("\n", pos)
                end = n if end < 0 else end
                line = text[pos:end]
                if (line.lstrip("\t") if tabs else line) == delim:
                    body = text[j:pos]
                    bodies.append((body, is_quoted))
                    if not is_quoted:
                        subs.extend(raw_substitutions(body))
                    j = min(end + 1, n)
                    break
                pos = end + 1
        pending.clear()
        return j

    while i < n:
        c = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        before, last = last, ""  # the previous character when it was plain and unquoted, else ""
        if c == "\\":
            if nxt != "\n":  # backslash-newline is a line continuation
                word.append(nxt)
                started = quoted = True
            i += 2
        elif c == "'":
            end = text.find("'", i + 1)
            if end < 0:
                raise ValueError("open single quote")
            word.append(text[i + 1:end])
            started = quoted = True
            i = end + 1
        elif c == '"':
            started = quoted = True
            i += 1
            while True:
                if i >= n:
                    raise ValueError("open double quote")
                c = text[i]
                if c == '"':
                    i += 1
                    break
                if c == "\\" and i + 1 < n and text[i + 1] in '$`"\\\n':
                    if text[i + 1] != "\n":
                        word.append(text[i + 1])
                    i += 2
                elif c == "`" or text.startswith("$(", i):
                    end = substitution(i)
                    word.append(text[i:end])
                    filled = True
                    i = end
                else:
                    filled = filled or c == "$"
                    word.append(c)
                    i += 1
        elif c == "$" and nxt == "'":  # ANSI-C quoting: bash decodes the escapes
            j = i + 2
            while j < n and text[j] != "'":
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                raise ValueError("open single quote")
            word.append(codecs.decode(text[i + 2:j].encode("latin-1", "backslashreplace"), "unicode_escape"))
            started = quoted = True
            i = j + 1
        elif c == "$" and nxt == '"':  # locale quoting: same as a double-quoted string
            i += 1
        elif c == "`" or (c in "$<>" and nxt == "("):
            end = substitution(i)
            word.append(text[i:end])
            started = filled = expands = True  # unquoted: bash splits and globs the result
            i = end
        elif c == "\n":
            flush()
            tokens.append(("\n", True))
            i += 1
            if pending:
                i = read_bodies(i)
        elif c in " \t\r":
            flush()
            i += 1
        elif c == "#" and not started:
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif c in OP_CHARS:
            if started and not quoted and c in "<>" and "".join(word).isdigit():
                word, started = [], False  # "2>" names a file descriptor, not an argument
            flush()
            j = i
            while j < n and text[j] in OP_CHARS:
                j += 1
            run = text[i:j]
            if run.endswith("<<") and text[j:j + 1] == "-":
                run, j = run + "-", j + 1
            tokens.extend((op, True) for op in OP_RE.findall(run))
            i = j
        else:  # bash also tilde-expands a ~ after an unquoted = or : (NAME=~/x, a:~/b)
            expands = expands or c in "{}*?[$" or (c in "~=" and not started) or (c == "~" and before in ("=", ":"))
            filled = filled or c == "$"
            word.append(c)
            started, last = True, c
            i += 1
    flush()
    if pending:
        raise ValueError("heredoc without a body")
    return tokens, bodies, subs, marks, dynamic


def pipelines(tokens):
    """Group tokens into pipelines of simple commands. Redirect operators stay inside their command."""
    result, line, seg = [], [], []
    for tok, is_op in tokens:
        if is_op and "<" not in tok and ">" not in tok:
            line.append(seg)
            seg = []
            if tok not in ("|", "|&"):
                result.append(line)
                line = []
        else:
            seg.append((tok, is_op))
    line.append(seg)
    result.append(line)
    return [[s for s in p if s] for p in result]


def split_redirects(seg):
    """Return (words, write targets, uses heredoc or herestring)."""
    words, writes, heredoc, i = [], [], False, 0
    while i < len(seg):
        tok, is_op = seg[i]
        if not is_op:
            words.append(tok)
            i += 1
            continue
        has_target = i + 1 < len(seg) and not seg[i + 1][1]
        target = seg[i + 1][0] if has_target else ""
        if tok.startswith("<<"):
            heredoc = True
        elif tok in WRITE_OPS or (tok == ">&" and not (target.isdigit() or target == "-")):
            writes.append(target)
        i += 2 if has_target else 1
    return words, writes, heredoc


def positionals(args, with_arg=()):
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-") and a != "-":
            skip = a in with_arg
        else:
            out.append(a)
    return out


def short_flags(args):
    return {c for a in args if a.startswith("-") and not a.startswith("--") for c in a[1:]}


def tmp_roots():
    roots = set()
    project = os.environ.get("CLAUDE_PROJECT_DIR")
    scratch = os.path.join(project, ".software-factory-tmp") if project else None  # per-session folders from scratch.py
    for root in (os.environ.get("TMPDIR"), "/tmp", "/private/tmp", scratch):
        if root:
            real = os.path.realpath(root)
            if real != os.sep:
                roots.add(real.rstrip(os.sep))
    return roots


def under_tmp(path, cwd):
    """True when path resolves strictly inside a temp directory (never the temp directory itself)."""
    path = os.path.expanduser(os.path.expandvars(path))
    if not path or any(ch in path for ch in "$`{}"):
        return False
    parts = path.split("/")
    if any(ch in part for part in parts[:-1] for ch in "*?["):
        return False  # a glob in a parent directory could match ".."
    real = os.path.realpath(os.path.join(cwd, path))
    return any(real.startswith(root + os.sep) for root in tmp_roots())


def safe_write_target(path, cwd):
    return path.startswith("/dev/") or under_tmp(path, cwd)


# Branches whose push needs the user's approval: shared, deployed or released ones (contract rule 9.7).
PROTECTED_BRANCH = re.compile(r"(main|master|trunk|dev|develop|development|staging|stage|prod|production|live|deploy"
                              r"|gh-pages|(releases?|hotfix)([/-].*)?)", re.I)
# A destination git expands to a full ref: x:heads/main updates refs/heads/main, x:tags/v1 a tag.
REF_PREFIX = re.compile(r"(refs|heads|tags|remotes)/", re.I)
PUSH_SAFE_FLAGS = {"-u", "--set-upstream", "-q", "--quiet", "-v", "--verbose", "--no-verify", "--force-with-lease",
                   "--porcelain", "--progress", "--no-progress", "--atomic"}


def has_ref(repo, ref):
    """True when the full ref exists in repo, False when it does not, None when that cannot be told."""
    try:
        return subprocess.run(["git", "-C", repo, "show-ref", "--verify", "--quiet", ref],
                              capture_output=True, timeout=2).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return None


def is_tag(name, repo):
    """True when refs/tags/<name> exists in repo, or when that cannot be told (a tag push asks)."""
    return has_ref(repo, f"refs/tags/{name}") is not False


def branch_name_ok(name):
    """True for a plain branch name: path segments of word characters, dots and dashes, none empty or starting with a
    dot, no "..", and no refs/, heads/, tags/ or remotes/ prefix that git would expand."""
    return bool(re.fullmatch(r"[\w-][\w.-]*(/[\w-][\w.-]*)*", name)) and ".." not in name \
        and not REF_PREFIX.match(name) and name != "HEAD"


def branch_source(src, repo):
    """True when the source side of a src:dst refspec is HEAD or a local branch (plain or refs/heads/<name>) that no
    tag shadows. git makes a new unqualified destination a tag when the source is a tag, so anything else asks."""
    if src == "HEAD":  # a branch when attached; git refuses a new unqualified destination from a detached HEAD
        return True
    name = src.removeprefix("refs/heads/")
    return bool(repo) and branch_name_ok(name) and has_ref(repo, f"refs/heads/{name}") is True \
        and not is_tag(name, repo)


def task_branch_push(args, repo=None):
    """True only for `git push [safe flags] <remote> <branch>...` where every target is a named, unprotected
    branch: no bare push, HEAD, variables, force (other than --force-with-lease), delete, tags, --all or --mirror.
    With repo, a target that is a tag there is no branch. A src:dst source must be HEAD or a branch of repo."""
    positional = []
    for a in args:
        if a.startswith("--force-with-lease="):
            continue
        if a.startswith("-"):
            if a not in PUSH_SAFE_FLAGS and not (a[1:2] != "-" and set(a[1:]) <= {"u", "q", "v"}):
                return False
            continue
        positional.append(a)
    if len(positional) < 2 or not re.fullmatch(r"[\w.-]+", positional[0]):
        return False
    for spec in positional[1:]:
        if spec.startswith(("+", ":")):
            return False  # forced update, or delete (empty source)
        if ":" in spec and not branch_source(spec.rpartition(":")[0], repo):
            return False
        dst = spec.rpartition(":")[2] if ":" in spec else spec
        dst = dst[len("refs/heads/"):] if dst.startswith("refs/heads/") else dst
        if (not dst or REF_PREFIX.match(dst) or dst == "HEAD" or PROTECTED_BRANCH.fullmatch(dst)
                or not re.fullmatch(r"[\w./-]+", dst) or ".." in dst or (repo and is_tag(dst, repo))):
            return False
    return True


def tag_ref(name, repo):
    """True when name is a tag source: refs/tags/<x>, tags/<x> (git reads both as that tag), or a plain name that is a
    local tag and no local branch."""
    if name.startswith(("refs/tags/", "tags/")):
        return bool(re.fullmatch(r"[\w.-]+(/[\w.-]+)*", name)) and ".." not in name
    return bool(repo) and branch_name_ok(name) and has_ref(repo, f"refs/tags/{name}") is True \
        and has_ref(repo, f"refs/heads/{name}") is False


def tag_destination_ok(dst, cwd, state):
    """True for a destination of `tag:dst`: refs/tags/<x>, or a name (also heads/<x>, refs/heads/<x>) that git may read
    as the remote BRANCH of that name, so it must be unprotected and proven non-prod by the facts (owner decision
    2026-12-11: a tag push never asks, but a tag source pushed to a prod branch does)."""
    if dst.startswith("refs/tags/"):
        return tag_ref(dst, None)
    name = dst.removeprefix("refs/heads/").removeprefix("heads/")
    return (branch_name_ok(name) and not PROTECTED_BRANCH.fullmatch(name)
            and branches_non_prod([name], cwd, state, push=True))


def tag_name_ok(name):
    """True for the bare `git push <remote> <tag>` (destination = the tag's own ref) when no protected name matches."""
    return branch_name_ok(name) and not PROTECTED_BRANCH.fullmatch(name)


def push_url_owner_trusted(cwd):
    """True when every URL of `git remote get-url --push --all origin` (after pushurl and insteadOf; git pushes to
    each) names a GitHub repo whose owner owns a repo of this session, the same trusted-owner set the issue rule uses.
    No facts needed."""
    try:
        urls = subprocess.run(["git", "-C", cwd, "remote", "get-url", "--push", "--all", "origin"],
                              capture_output=True, text=True, timeout=2).stdout.splitlines() if cwd else []
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(urls) and all(push_url_trusted(url, cwd) for url in urls)


def push_url_trusted(url, cwd):
    match = ORIGIN.search(url)
    slug = repo_slug("/".join(match.groups())) if match else None
    return bool(slug) and not other_owner(slug.partition("/")[0], cwd)


def tag_push(args, repo=None, cwd=None, state=None, plain=False):
    """True for a push that only creates tags (owner decision 2026-12-11): `git push origin --tags`, or
    `origin <tag>...` where each spec is a tag or tag:destination whose destination is no protected branch. No force
    (--force, -f, +spec, --force-with-lease), delete (--delete, -d, :spec), --all or --mirror. It needs git as the
    sole command (plain), origin as the first positional and an origin push URL under a trusted owner; a destination
    that may be a branch still needs the facts proof."""
    positional, tags = [], False
    for a in args:
        if a == "--tags":
            tags = True
        elif a.startswith("-"):
            plain_short = a[1:2] != "-" and set(a[1:]) <= {"u", "q", "v"}
            if a == "--force-with-lease" or (a not in PUSH_SAFE_FLAGS and not plain_short):
                return False
        else:
            positional.append(a)
    if not plain or positional[:1] != ["origin"] or bool(positional[1:]) == tags:
        return False  # origin alone in the command, then either --tags or tag specs
    if not push_url_owner_trusted(cwd):
        return False
    for spec in positional[1:]:
        src, colon, dst = spec.partition(":")
        if spec.startswith("+") or not tag_ref(src, repo) or (colon and not tag_destination_ok(dst, cwd, state)):
            return False
        if not colon and not tag_name_ok(src.removeprefix("refs/tags/").removeprefix("tags/")):
            return False
    return True


def deleted_branches(sub, rest):
    """Names of the branches `git push origin --delete`, `git push origin :name` or `git branch -D` removes, else None
    (another remote, any other flag, a tag or other ref, or a name git would read as something else)."""
    if sub == "push":
        delete, specs = False, []
        for a in rest:
            if a in ("--delete", "-d"):
                delete = True
            elif a in PUSH_SAFE_FLAGS:
                continue
            elif a.startswith("-"):
                return None
            else:
                specs.append(a)
        if len(specs) < 2 or specs[0] != "origin":  # the facts are read for origin; another remote is another repo
            return None
        names = [s[1:] if s.startswith(":") else s if delete else "" for s in specs[1:]]
    elif sub == "branch":
        if not (short_flags(rest) & {"d", "D"} or "--delete" in rest):
            return None
        if any(a.startswith("-") and not re.fullmatch(r"-[dDf]+|--delete|--force", a) for a in rest):
            return None
        names = [a for a in rest if not a.startswith("-")]
    else:
        return None
    names = [n.removeprefix("refs/heads/") for n in names]
    return names if names and all(branch_name_ok(n) for n in names) else None


def branches_non_prod(names, cwd, state, repo=None, push=False):
    """True when approvals.py proves every branch is non-prod in both copies of the facts (a main-session check).
    repo and push pass through to approvals.classify_branches."""
    payload = (state or {}).get("payload") or {}
    return bool(names and cwd) and classify_branches(names, cwd, os.environ, payload, repo, push)[0] == "non-prod"


def sole_command(name, args, state):
    """True when the whole Bash command is the one simple command `name args`: no compound, pipe, cd, wrapper,
    NAME=value (GIT_DIR, GIT_CONFIG_*, HOME, ...), earlier export or remote hop that could change where it runs or
    what it reaches."""
    words = single_simple_command(state.get("text", ""))
    return bool(words) and not state.get("remote") and words[0] == name and words[1:] == args


def removal_allowed(sub, rest, cwd, state, plain):
    """True when a branch removal may go without asking: git as the sole command with no global option (plain), a
    push to origin of names that are no local tag, and approvals.py proves every branch non-prod (for a push, also
    that origin pushes to the factory project's origin URL)."""
    names = deleted_branches(sub, rest)
    if not (names and plain and cwd):
        return False
    if sub == "push" and any(is_tag(n, cwd) for n in names):
        return False
    return branches_non_prod(names, cwd, state, push=sub == "push")


def remote_read(args):
    """True for `git remote`, `git remote -v`, `git remote show ...` and `git remote get-url ...`."""
    words = [a for a in args if a not in ("-v", "--verbose")]
    return not words or words[0] in ("show", "get-url")


def config_read(args):
    """True for a `git config` that only reads: a read option, the get or list subcommand, or exactly one key, with
    every option word in CONFIG_READ_OPTIONS and no write subcommand. Scope and output options (--global,
    --show-origin, -f FILE, ...) are no key."""
    flags, keys, skip = set(), [], False
    for a in args:
        if skip:
            skip = False
        elif a.startswith("-"):
            if a.partition("=")[0] not in CONFIG_READ_OPTIONS:
                return False
            flags.add(a.partition("=")[0])
            skip = a in CONFIG_VALUE_OPTS
        else:
            keys.append(a)
    if keys and keys[0] in CONFIG_WRITE_SUBS:
        return False
    return bool(flags & CONFIG_READ_FLAGS) or keys[:1] in (["get"], ["list"]) or len(keys) == 1


def git_rule(args, cwd=None, state=None):
    """cwd and state let a branch removal and a tag push be judged against the session's repo and its facts."""
    state = state or {}
    i, aliases, config, repo = 0, {}, False, cwd
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args) and repo:
            repo = os.path.join(repo, args[i + 1])
        if args[i] == "-c" and i + 1 < len(args) and args[i + 1].startswith("alias."):
            key, _, value = args[i + 1].partition("=")
            aliases[key[6:]] = value
        elif args[i] == "-c":
            config = config or not args[i + 1:i + 2] or not args[i + 1].startswith("core.hooksPath=")
        elif args[i] in ("--config-env", "--git-dir") or args[i].startswith(("--config-env=", "--git-dir=")):
            config = True  # e.g. core.sshCommand can change what a push runs or where it goes
        i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env") else 1
    if i >= len(args):
        return None
    # plain: git is the whole command, with no global option such as -C, -c or --work-tree
    sub, rest, plain = args[i], args[i + 1:], i == 0 and sole_command("git", args, state)
    if sub in aliases:  # inline alias: judge the expansion
        if aliases[sub].startswith("!"):
            return UNPARSED
        expansion = aliases[sub].split()
        if expansion:
            sub, rest = expansion[0], expansion[1:] + rest
    flags = short_flags(rest)
    if sub == "push":
        if "--dry-run" in rest or "-n" in rest:
            return None
        if config:
            return EXTERNAL
        if task_branch_push(rest, repo) or tag_push(rest, repo, cwd, state, plain):
            return None
        return None if removal_allowed("push", rest, cwd, state, plain) else EXTERNAL
    if (sub == "remote" and not remote_read(rest)) or (sub == "config" and not config_read(rest)):
        return REMOTE_CONFIG  # the approvals check trusts remote.origin.url to name the repo it checks
    if sub == "reset" and "--hard" in rest:
        return LOCAL
    if sub == "clean" and ("--force" in rest or "f" in flags):
        return LOCAL
    if sub == "branch" and ("D" in flags or (("--delete" in rest or "d" in flags) and ("--force" in rest or "f" in flags))):
        return None if removal_allowed("branch", rest, cwd, state, plain) else LOCAL
    if sub == "restore" and ("--staged" in rest or "S" in flags) and not ("--worktree" in rest or "W" in flags):
        return None  # only unstages
    if sub in ("checkout", "restore") and WHOLE_TREE & set(rest):
        return LOCAL
    if sub == "stash" and rest[:1] in (["drop"], ["clear"]):
        return LOCAL
    return None


def option_values(args, names):
    """Values of the options in names: "-h v", "-hv", "-tAhv" (after flags without values), "--host v", "--host=v"."""
    found = []
    for i, a in enumerate(args):
        following = args[i + 1] if i + 1 < len(args) else ""
        for name in names:
            if name.startswith("--"):
                if a == name:
                    found.append(following)
                elif a.startswith(name + "="):
                    found.append(a[len(name) + 1:])
            elif not a.startswith("--"):
                match = re.fullmatch(rf"-[{NO_VALUE_FLAGS}]*" + re.escape(name[1]) + r"(.*)", a, re.S)
                if match:
                    found.append(match.group(1) or following)
    return found


def repo_slug(value):
    """owner/name in lower case from "owner/name" or "github.com/owner/name", else None."""
    parts = value.lower().split("/")
    if len(parts) == 3 and parts[0] == "github.com":
        parts = parts[1:]
    return "/".join(parts) if len(parts) == 2 and all(re.fullmatch(r"[\w.-]+", p) for p in parts) else None


def hook_env():
    """The set HOOK_ENV values. Each is read by its literal name so the plugin directory scan can see which.
    DATABASE_URL is not read here: no client in DB_STATEMENT_FLAGS reads it from the environment, and it
    holds a password. It still counts when the command itself sets it (NAME=value) or passes "$DATABASE_URL"."""
    values = {
        "PGHOST": os.environ.get("PGHOST"), "PGHOSTADDR": os.environ.get("PGHOSTADDR"),
        "PGSERVICE": os.environ.get("PGSERVICE"),
        "MYSQL_HOST": os.environ.get("MYSQL_HOST"), "GH_REPO": os.environ.get("GH_REPO"),
        "GH_HOST": os.environ.get("GH_HOST"),
        "DOCKER_HOST": os.environ.get("DOCKER_HOST"), "DOCKER_CONTEXT": os.environ.get("DOCKER_CONTEXT"),
    }
    return {k: v for k, v in values.items() if v}


def effective_env(assigns, exported=None):
    """The hook's own variables that matter here, then those an earlier part of the command line exported, then the
    NAME=value words in front of the command."""
    env = {**hook_env(), **(exported or {})}
    for a in assigns:
        key, _, value = a.partition("=")
        env[key.rstrip("+")] = value
    return env


ORIGINS = {}  # path -> owner/name of its origin remote, or None; one hook run asks git at most once per path


def git_origin(path):
    if path not in ORIGINS:
        try:
            url = subprocess.run(["git", "-C", path, "remote", "get-url", "origin"], capture_output=True,
                                 text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            url = ""
        match = ORIGIN.search(url)
        ORIGINS[path] = repo_slug("/".join(match.groups())) if match else None
    return ORIGINS[path]


def origin_slugs(cwd):
    """The repo(s) this session works on: the origin of cwd, else those of the factory projects at or below it."""
    if git_origin(cwd):
        return {git_origin(cwd)}
    return {slug for root in factory_roots(cwd) if (slug := git_origin(str(root)))}


def other_repo(value, cwd, same_owner_ok=False):
    """True unless value names the repo the session works on. An unreadable origin or odd name counts as other.
    same_owner_ok: any repo of an account or org that owns one of those repos counts as the session's own."""
    target = repo_slug(value)
    if same_owner_ok:
        return not target or other_owner(target.partition("/")[0], cwd)
    return not (target and target in origin_slugs(cwd))


def gh_repo_option(args):
    """Values of --repo and of -R, which gh reads in any short-flag cluster (-fRowner/x, -fR owner/x). A cluster whose
    earlier letter takes a value would read R... as that value; reading it as -R only fails closed."""
    found = option_values(args, ("--repo",))
    for i, a in enumerate(args):
        match = None if a.startswith("--") else re.fullmatch(r"-[A-Za-z]*R(.*)", a, re.S)
        if match:
            found.append(match[1] or (args[i + 1] if i + 1 < len(args) else ""))
    return found


def other_owner(owner, cwd):
    """True unless owner (an account or org) owns one of the repos the session works on. @me is the signed-in user."""
    return owner != "@me" and owner.lower() not in {s.partition("/")[0] for s in origin_slugs(cwd)}


def issue_family(pos):
    """True for the gh commands that file or edit issues, labels, project items and PR comments (never delete,
    transfer or branch creation): the user's rule is that this work never asks. GH_ASK lists the verbs that ask."""
    return len(pos) >= 2 and ((pos[0] == "pr" and pos[1] in PR_FAMILY) or (
        pos[0] in ISSUE_GROUPS and pos[1] not in GH_ASK[pos[0]] and pos[1] not in ISSUE_NOT_FAMILY))


def url_targets(words):
    """owner/name of each issue or PR URL among words. A URL on another host, or one that does not read, is "?",
    which names no repo the session works on."""
    found = []
    for word in words:
        if word.lower().startswith(("http://", "https://")):
            match = ISSUE_URL.match(word)
            found.append(f"{match[2]}/{match[3]}" if match and match[1].lower() in ("github.com", "www.github.com")
                         else "?")
    return found


def issue_text_values(args):
    """Indexes of the words in args that are only the value of a text flag (--body X, --body=X) of an issue-family
    gh command. A text flag right after another flag may be that flag's value, so its next word is not trusted."""
    if not issue_family(positionals(args, {"-R", "--repo"})):
        return set()
    found = set()
    for i, a in enumerate(args):
        if a.startswith(ISSUE_TEXT_ASSIGN):
            found.add(i)
        elif a in ISSUE_TEXT_FLAGS and 0 < i < len(args) - 1 and not args[i - 1].startswith("-"):
            found.add(i + 1)
    return found


def mutation_fields(text):
    """Root field names of the mutation operations in a GraphQL document, aliases resolved to the field name.
    Anything unexpected at the root comes back as a name too, so it is not allowed. The caller has already refused
    fragments, comments and block strings (GRAPHQL_UNPARSED).
    nest counts open ( and [ plus the braces inside them; depth counts the top-level braces."""
    tokens = [t for t in GRAPHQL_TOKEN.findall(text) if t[0] != '"']
    fields, kind, depth, nest = [], "query", 0, 0
    for i, tok in enumerate(tokens):
        before = tokens[i - 1] if i else ""
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok in ("(", "["):
            nest += 1
        elif tok in (")", "]"):
            nest -= 1
        elif tok == "{" and not nest:
            depth += 1
        elif tok == "{":
            nest += 1
        elif tok == "}" and nest:
            nest -= 1
        elif tok == "}":
            depth -= 1
            kind = "query" if depth <= 0 else kind
        elif nest or tok == ":" or tok == "@":
            continue
        elif depth == 0 and tok in GRAPHQL_KEYWORDS and before != "mutation":
            kind = tok
        elif depth == 1 and kind == "mutation" and before != "@" and after != ":":
            fields.append(tok)
    return fields


def gh_repo_rule(args, pos, env, cwd):
    """EXTERNAL for a write that targets a repo other than the one the session works on (reads never ask).
    Issue-family writes may go to any repo of the same owner. Targets come from -R, GH_REPO, an issue or PR URL
    and --branch-repo; --owner and --target-owner name an account. A GH_HOST other than github.com always asks."""
    family = issue_family(pos)
    targets = gh_repo_option(args) or ([env["GH_REPO"]] if env.get("GH_REPO") else [])
    targets += option_values(args, ("--branch-repo",)) + ([] if pos[:2] == ["repo", "clone"] else url_targets(pos[2:]))
    owners = option_values(args, OWNER_FLAGS)
    if not pos[1:2] or pos[1] in GH_READ_VERBS or pos[1].endswith("-list") or pos[0] in GH_READ_GROUPS:
        return None
    if env.get("GH_HOST", "").lower() not in ("", "github.com"):
        return EXTERNAL
    if any(other_repo(t, cwd, family) for t in targets) or any(other_owner(o, cwd) for o in owners):
        return EXTERNAL
    return None


def lead_flag(args):
    """True when a flag word comes before the subcommand. gh reads the word after such a flag as its value, which
    moves the subcommand, so the gate cannot tell which command runs. -R and --repo are the only flags it reads there."""
    flag, seen, skip = False, 0, False
    for a in args:
        if skip:
            skip = False
        elif a in ("-R", "--repo"):
            skip = True
        elif a.startswith("--repo=") or re.match(r"-R.", a):
            continue
        elif a.startswith("-") and a != "-":
            flag = True
        elif flag:
            return True
        else:
            seen += 1
            if seen == 2 or a == "api" or a in GH_READ_GROUPS:  # later flags belong to the command itself
                return False
    return False


def gh_api_repo_rule(endpoint, method, env, cwd, hostname):
    """EXTERNAL for a non-GET call on another repo's endpoint. gh api has no -R flag: only the endpoint and GH_REPO."""
    if method == "GET":
        return None
    if (hostname or env.get("GH_HOST", "")).lower() not in ("", "github.com"):
        return EXTERNAL
    url = API_URL.match(endpoint)
    if url:
        if url.group(1).lower() not in ("api.github.com", "github.com"):
            return EXTERNAL
        endpoint = url.group(2) or ""
    endpoint = "/" + endpoint.lstrip("/")
    segments = re.split(r"[?#]", endpoint, maxsplit=1)[0].split("/")
    if any(s.startswith(".") for s in segments) or "%" in endpoint or endpoint.startswith("/repositories/"):
        return EXTERNAL  # a path that is rewritten, encoded or addressed by id cannot be compared with the origin
    match = API_REPO.match(endpoint)
    if not match:
        return None
    # placeholders resolve to GH_REPO, else to the current repo
    target = env.get("GH_REPO") if match.groups() == ("{owner}", "{repo}") else "/".join(match.groups())
    path = "/".join(segments).lstrip("/")  # a branch delete keeps the exact-repo rule: same owner is not enough
    return EXTERNAL if target and other_repo(target, cwd, issue_api_write(path, method)) else None


def issue_api_write(path, method):
    """True for a POST or PATCH to a repo's issues paths (comments, labels, sub-issues), or a DELETE that only takes a
    sub-issue link, a "blocked by" link or one label off an issue: issue work never asks."""
    if method == "DELETE":
        return bool(API_ISSUE_UNLINK.fullmatch(path))
    return method in ("POST", "PATCH") and bool(API_ISSUES.fullmatch(path))


def api_branch_delete(path, method):
    """(owner/name, branch) when this is a DELETE of repos/<owner>/<name>/git/refs/heads/<branch>, else None."""
    match = API_BRANCH_REF.fullmatch(path) if method == "DELETE" else None
    return (match[1], match[2]) if match and branch_name_ok(match[2]) else None


def classification(name, args, cwd, state):
    """(verdict, reason) from approvals.classify when this whole Bash command is the one simple command `name args`
    (no compound, pipe, wrapper, NAME=value or remote hop), else None. Any failure there counts as prod."""
    if not sole_command(name, args, state):
        return None
    try:
        return classify([name, *args], cwd, os.environ, state.get("payload") or {})
    except BaseException:
        return "prod", "the approvals check failed"


def ask_unless_non_prod(name, args, cwd, state):
    """EXTERNAL (with the prod reason when it was classified) unless approvals.classify proves non-prod, then None."""
    verdict = classification(name, args, cwd, state)
    if verdict is None:
        return EXTERNAL
    return None if verdict[0] == "non-prod" else f"{EXTERNAL}; {verdict[1]}"


def gh_api_parse(rest):
    """(flags, positionals) of the words after `gh api`, or None when a flag is unknown or lacks its value. flags is
    [(long name, value)] in order (pflag: the last value wins)."""
    flags, found, i = [], [], 0
    while i < len(rest):
        word, i = rest[i], i + 1
        if word == "--":
            found += rest[i:]
            break
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            if name not in GH_API_BOOL | GH_API_VALUE:
                return None
            if name in GH_API_VALUE and not equals:
                if i >= len(rest):
                    return None
                value, i = rest[i], i + 1
            flags.append((name, value))
        elif word.startswith("-") and word != "-":
            for k, letter in enumerate(word[1:], 2):  # a short cluster: flags until the first one that takes a value
                name = GH_API_SHORT.get(letter)
                if name is None:
                    return None
                if name in GH_API_BOOL:
                    flags.append((name, ""))
                    continue
                value = word[k:]
                value = value[1:] if len(value) > 1 and value[0] == "=" else value  # -X=PUT
                if not value:
                    if i >= len(rest):
                        return None
                    value, i = rest[i], i + 1
                flags.append((name, value))
                break
        else:
            found.append(word)
    return flags, found


def gh_api_call(rest):
    """(flags, endpoint) of the words after `gh api`, or None as for gh_api_parse. endpoint is the first positional, ""
    when none."""
    parsed = gh_api_parse(rest)
    return parsed and (parsed[0], (parsed[1] or [""])[0])


def gh_api_endpoint(args):
    """The endpoint word of a `gh api` call, or None when args are not one (or do not parse)."""
    if positionals(args, {"-R", "--repo"})[:1] != ["api"]:
        return None
    call = gh_api_call(args[args.index("api") + 1:])
    return call[1] if call else None


def plain_endpoint(word):
    """True when the shell leaves this endpoint word as written: only gh placeholders hold braces, no glob, and no
    "/" after the first "?" (a ? glob there could reach into path segments)."""
    for placeholder in API_PLACEHOLDERS:
        word = word.replace(placeholder, "")
    return not any(c in word for c in "{}*[") and not word.startswith(("-", "~", "=", "?")) \
        and "/" not in word.partition("?")[2]


def graphql_mutation_asks(arg):
    """True when arg may hold a mutation that is not wholly in GRAPHQL_ALLOWED. A word with no "{" has no selection
    set, so it cannot be a query document (a variable value that says "mutation")."""
    if not GRAPHQL_MUTATION.search(arg) or "{" not in arg:
        return False
    if any(token in arg for token in GRAPHQL_UNPARSED):
        return True
    fields = mutation_fields(arg)
    return not fields or not GRAPHQL_ALLOWED.issuperset(fields)


def gh_api_rule(rest, env, cwd, state):
    """Why a `gh api` call needs approval, or None. Only GET reads, issue work (issue_api_write), GraphQL queries,
    the GRAPHQL_ALLOWED mutations and the REST forms of gh commands that pass themselves (rest_form_rule) go."""
    call = gh_api_call(rest)
    if call is None:
        return UNPARSED
    flags, endpoint = call
    methods = [value for name, value in flags if name == "--method"]
    body = any(name in GH_API_BODY for name, _ in flags)
    method = (methods[-1] if methods else ("POST" if body else "GET")).upper()
    headers = [value for name, value in flags if name == "--header"]
    if "method" in endpoint.partition("?")[2].lower() or any("method" in h.lower() for h in headers):
        return EXTERNAL  # a method override (X-HTTP-Method-Override, ?_method=) cannot be verified
    hostname = ([value for name, value in flags if name == "--hostname"] or [""])[-1]
    found = gh_rest.read(sys.modules[__name__], rest) if gh_rest and opted_in(cwd) else None
    if found:
        return rest_form_rule(*found, rest, env, cwd, state)
    if method != "GET" and gh_api_repo_rule(endpoint, method, env, cwd, hostname):
        return EXTERNAL
    path = re.sub(r"^https?://api\.github\.com", "", re.split(r"[?#]", endpoint, maxsplit=1)[0], flags=re.I)
    path = path.lstrip("/")
    if path.lower() == "graphql":  # the exact path only: a REST path ending in /graphql takes the REST rule
        dynamic = state.get("dynamic") or set()
        unreadable = any(GRAPHQL_UNREADABLE.search(a) or a in dynamic for a in rest)
        return EXTERNAL if unreadable or any(graphql_mutation_asks(a) for a in rest) else None
    if method == "GET":
        return None
    target = api_branch_delete(path, method)
    if target:  # a non-prod branch of the session's repo may go. {owner}/{repo} asks: gh may resolve it to GH_REPO,
        repo, branch = target  # the set-default repo or an upstream remote, not to origin. A NAME=value such as
        sole = sole_command("gh", ["api", *rest], state)  # GH_CONFIG_DIR could change where gh sends it
        return None if sole and "{" not in repo and branches_non_prod([branch], cwd, state, repo=repo) else EXTERNAL
    return None if issue_api_write(path, method) else EXTERNAL


def rest_foreign(form, env, cwd):
    """True when a REST form may reach another repo than its gh command may: the session's own repo, or for `gh label`,
    `gh pr ready` and review threads any repo of its owner. GH_HOST and GH_REPO may not point elsewhere either."""
    if env.get("GH_HOST", "").lower() not in ("", "github.com") or (env.get("GH_REPO") and other_repo(env["GH_REPO"], cwd)):
        return True
    return other_repo(form.slug, cwd, form.op.family)


def rest_form_rule(form, why, rest, env, cwd, state):
    """Why the REST form of a gh command needs approval, or None: never less strict than that command. One that merges,
    reruns, dispatches or updates a branch goes only when approvals.py proves it non-prod."""
    if why:
        return f"{EXTERNAL}; {why}"
    if rest_foreign(form, env, cwd) or not form.words:
        return EXTERNAL  # no words: auto-merge, which has no proof, and review threads, a mutation that asks too
    if form.op.proof:
        return ask_unless_non_prod("gh", ["api", *rest], cwd, state)
    return gh_rule(form.words, env, cwd, state)


def pr_create_head(args):
    """True when `gh pr create` names its head branch literally (--head X, --head=X, -H X, -HX), so gh pushes
    nothing. A word right after a flag that takes a value may be that value, so it does not count."""
    for i, a in enumerate(args):
        before = args[i - 1] if i else ""
        if before.startswith("-") and "=" not in before and before not in PR_CREATE_BOOL:
            continue
        following = args[i + 1] if i + 1 < len(args) and a in ("--head", "-H") else ""
        value = a[len("--head="):] if a.startswith("--head=") else a[2:] if re.match(r"-H.", a) else following
        if value and not value.startswith("-") and not any(c in value for c in "$`"):
            return True
    return False


def gh_rule(args, env, cwd, state=None):
    if lead_flag(args) or any(a == "--delete-last" or a.startswith("--delete-last=") for a in args):
        return UNPARSED  # a flag before the subcommand moves it; --delete-last deletes a comment
    pos = positionals(args, {"-R", "--repo"})
    if pos[:1] == ["api"]:
        return gh_api_rule(args[args.index("api") + 1:], env, cwd, state or {})
    if pos and pos[0] not in GH_BUILTIN:
        return UNPARSED
    if pos[:2] == ["pr", "merge"]:
        why = ask_unless_non_prod("gh", args, cwd, state or {})
        return why or gh_repo_rule(args, pos, env, cwd)
    if pos[:2] == ["workflow", "run"]:
        # a dev deploy goes when approvals.py proves the ref and the workflow non-prod
        return ask_unless_non_prod("gh", args, cwd, state or {}) or gh_repo_rule(args, pos, env, cwd)
    if len(pos) >= 2 and pos[1] in GH_ASK.get(pos[0], ()):
        return EXTERNAL
    if pos[:2] == ["pr", "close"] and ("d" in short_flags(args) or any(a.startswith("--delete-branch") for a in args)):
        # -d deletes the PR's head branch: it goes only when approvals.py proves that branch non-prod
        return ask_unless_non_prod("gh", args, cwd, state or {}) or gh_repo_rule(args, pos, env, cwd)
    if pos[:2] == ["pr", "create"] and not pr_create_head(args):
        return EXTERNAL  # without --head gh pushes the current branch, which may be a prod one
    if pos[:2] == ["project", "edit"] and any(a == "--visibility" or a.startswith("--visibility=") for a in args):
        return EXTERNAL  # a private board made public can expose its draft items
    if pos[:2] == ["pr", "edit"] and ("--base" in args or "B" in short_flags(args)
                                      or any(a.startswith("--base=") for a in args)):
        return EXTERNAL  # a retargeted PR can merge into another branch than the one that was judged
    return gh_repo_rule(args, pos, env, cwd)


def bare_host(host):
    """Host without brackets or port: "[::1]:5432" -> "::1", "db:5432" -> "db"."""
    if host.startswith("["):
        return host[1:host.find("]")]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def uri_hosts(uri):
    if uri.lower().startswith("mongodb+srv://"):
        return ["?"]  # the real hosts sit in DNS
    try:
        parts = urlsplit(uri)
    except ValueError:
        return ["?"]
    named = parse_qs(parts.query).get("host")
    netloc = named[0] if named else parts.netloc.rpartition("@")[2]
    return [bare_host(h) for h in netloc.split(",")]


def conn_hosts(arg):
    """Hosts named by a URI or a conninfo string; "?" when it cannot be read literally."""
    if DB_URI.match(arg):
        return uri_hosts(arg)
    if re.search(r"(?:^|\s)service=", arg):
        return ["?"]
    return [h.strip("'\"") for h in CONNINFO_HOST.findall(arg)]


def is_local_host(host):
    return host == "" or host.startswith("/") or bool(LOCAL_HOST.fullmatch(host))


def split_hosts(value):
    return [bare_host(h) for h in value.split(",") if h]


def db_remote(name, args, statements, env):
    """True when the DB client may reach a host that is not this machine. Ambiguous counts as remote."""
    if env.get("PGSERVICE") or option_values(args, ("--defaults-file", "--defaults-extra-file", "--login-path")):
        return True
    free = [a for a in args if a not in statements]  # statement text is not connection info
    hosts = [h for v in option_values(free, ("-h", "--host")) for h in split_hosts(v)]
    hosts += ["?" for a in free if AMBIGUOUS_HOST_FLAGS.match(a)]  # a cluster like -Uhenry may hide a host
    hosts += [h for a in free + option_values(free, ("-d", "--dbname")) for h in conn_hosts(a)]
    hosts += split_hosts(env.get("PGHOSTADDR", ""))  # libpq prefers it over any host name
    if not hosts and name != "redis-cli":
        words = positionals(free, DB_VALUE_FLAGS)
        hosts = ["?" for w in words if re.search(r"[$`]", w)]
        if name in ("mongosh", "mongo"):  # host/db, host:port/db or a dotted host; a bare word is a local database
            hosts += [bare_host(w.split("/")[0]) for w in words if re.search(r"[/:.]", w) and not w.endswith(".js")]
    if not hosts:
        hosts = split_hosts(env.get("PGHOST", "")) + split_hosts(env.get("MYSQL_HOST", ""))
        hosts += uri_hosts(env["DATABASE_URL"]) if env.get("DATABASE_URL") else []
    return not all(is_local_host(h) for h in hosts)


def sql_read_only(statement):
    parts = [p for p in statement.split(";") if p.strip()]
    return (bool(parts) and all(SQL_READ_HEAD.match(p) for p in parts) and not SQL_WRITE_WORD.search(statement)
            and "\\" not in SQL_READ_META.sub("", statement))


def db_rule(name, args, env, remote=False, text=""):
    """Why this database client call needs approval, or None. text is the whole command, for piped input."""
    if name == "dropdb" or (name == "mysqladmin" and "drop" in args):
        statements = ["DROP DATABASE"]
    elif name == "redis-cli":
        command = positionals(args, REDIS_VALUE_FLAGS)
        statements = [" ".join(command)] if command else []
    else:
        statements = option_values(args, DB_STATEMENT_FLAGS[name])
        if name == "psql" and option_values(args, ("-f", "--file")):
            statements = []  # a script file runs next to -c: judge it as unreadable
    # The read-only scan sees comments as written: MySQL runs /*! ... */ and a quoted '/*' hides nothing from it.
    if remote or db_remote(name, args, statements, env):
        if name in ("mongosh", "mongo") or not statements:
            return EXTERNAL  # eval strings and scripts can write in ways a keyword scan misses
        if name == "redis-cli":
            return None if statements[0].split()[0].upper() in REDIS_READS else EXTERNAL
        return None if all(sql_read_only(s) for s in statements) else EXTERNAL
    piped_drop = name in ("psql", "mysql", "mariadb") and not statements and DROP_DATABASE.search(COMMENT.sub(" ", text))
    return LOCAL if piped_drop or any(DROP_DATABASE.search(COMMENT.sub(" ", s)) for s in statements) else None


def db_client(args):
    """(name, args) of the first database client in args, also inside one quoted "psql -c ..." argument."""
    for i, a in enumerate(args):
        head = a.split(None, 1)[:1]
        if head and command_name(head[0]) in DB_STATEMENT_FLAGS:
            try:
                words = [w for w, is_op in lex(a)[0] if not is_op] if " " in a else [a]
            except ValueError:
                words = a.split()
            return command_name(words[0]), words[1:] + args[i + 1:]
    return None


def docker_rule(name, args):
    dpos = (["compose"] if name == "docker-compose" else []) + positionals(args, DOCKER_ARGS)
    if (dpos[:1] == ["push"] or dpos[:2] in (["image", "push"], ["compose", "push"])
            or (dpos[:1] == ["buildx"] and any(a == "--push" or a.startswith("--output=type=registry") for a in args))):
        return EXTERNAL
    volumes = any(a.startswith("--volumes") for a in args) or "v" in short_flags(args)
    if (dpos[:1] == ["volume"] and dpos[1:2] in (["rm"], ["remove"], ["prune"])
            or (dpos[:2] == ["system", "prune"] and any(a.startswith("--volumes") for a in args))
            or (dpos[:2] in (["compose", "down"], ["compose", "rm"], ["container", "rm"]) or dpos[:1] == ["rm"])
            and volumes):
        return LOCAL
    return None


def container_findings(args, env, what, ctx, depth):
    """A command started in a container (docker|compose exec|run). Remote when the docker daemon is not local."""
    index = next((k for k, a in enumerate(args) if a in ("exec", "run")), None)
    if index is None:
        return []
    cwd, subagent, state = ctx
    rest = args[index + 1:]
    remote = bool(state.get("remote") or option_values(args[:index], ("-H", "--host", "--context", "-c"))
                  or env.get("DOCKER_HOST") or env.get("DOCKER_CONTEXT"))
    client = db_client(rest)
    if client:  # the container's own environment is not ours: only its -e NAME=value pairs count
        inner = {k: v for k, _, v in (a.partition("=") for a in option_values(rest, ("-e", "--env"))) if k in HOOK_ENV}
        why = db_rule(*client, inner, remote=remote, text=state["text"])
        return [("ask", what, why)] if why else []
    shell = next((k for k, a in enumerate(rest) if command_name(a) in SHELLS), None)
    if shell is None:
        return []
    return check_words(rest[shell:], [], False, [], (cwd, subagent, {**state, "remote": remote}), depth + 1)


def ssh_parts(args):
    """(options, command text): the text ssh sends to the remote shell, which re-parses it ("ssh host cd x && psql")."""
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "--":
            i += 1
            break
        takes_value = args[i] in SSH_VALUE_FLAGS or SSH_FLAG_CLUSTER.fullmatch(args[i])  # -tp 2222: p takes 2222
        i += 2 if takes_value else 1
    rest = args[i + 1:]
    return args[:i], " ".join(rest[1:] if rest[:1] == ["--"] else rest)


def runner_findings(name, args, env, what, ctx, depth):
    """Findings for commands started on another machine or in a container: ssh, kubectl exec|run, docker exec|run."""
    cwd, subagent, state = ctx
    remote_ctx = (cwd, subagent, {**state, "remote": True})
    if name == "ssh":
        options, command = ssh_parts(args)
        found = scan(command, remote_ctx, depth + 1)
        if SSH_RUNS_COMMAND.search(" ".join(options)):  # these options run a command the gate cannot read
            found.append(("ask", what, UNPARSED))
        return found
    if name == "kubectl":
        if positionals(args, KUBE_ARGS)[:1] in (["exec"], ["run"]) and "--" in args:
            return check_words(args[args.index("--") + 1:], [], False, [], remote_ctx, depth + 1)
        return []
    return container_findings(args, env, what, ctx, depth)


def rm_rule(args, cwd):
    recursive = force = done = False
    targets = []
    for a in args:
        if done or a == "-" or not a.startswith("-"):
            targets.append(a)
        elif a == "--":
            done = True
        elif a.startswith("--"):
            recursive |= len(a) > 2 and "--recursive".startswith(a)
            force |= len(a) > 2 and "--force".startswith(a)
        else:
            recursive |= "r" in a or "R" in a
            force |= "f" in a
    if recursive and force and not (targets and all(under_tmp(t, cwd) for t in targets)):
        return LOCAL
    return None


GCLOUD_VALUE_FLAGS = {"--project", "--account", "--format", "--configuration", "--impersonate-service-account",
                      "--billing-project", "--verbosity", "--flags-file"}
GCLOUD_ALERT_GROUPS = {"monitoring", "logging", "pubsub"}
GCLOUD_ALERT_WRITES = {
    "create", "update", "delete", "undelete", "cancel", "enable", "disable", "write", "publish", "ack", "seek",
    "modify-ack-deadline", "add-iam-policy-binding", "remove-iam-policy-binding", "set-iam-policy",
    "detach-subscription", "modify-push-config", "copy", "commit", "rollback", "ack-up-to",
    "modify-message-ack-deadline", "delete-revision", "redact"}


def gcloud_alert_write(args):
    """True for a write in the monitoring, logging or Pub/Sub groups: they can silence or flood alerts (S-2).

    The group is the first group word among the positionals, so an unlisted global value flag can only cause an
    extra ask, never a miss. A write verb after the group asks.

    shortcut: a resource named like a write verb asks too, and --flags-file asks even on reads in these groups
    because it may hold --auto-ack; upgrade by parsing the flags file when asks on reads become a nuisance.
    """
    pos = positionals(args, GCLOUD_VALUE_FLAGS)
    group_index = next((i for i, p in enumerate(pos) if p in GCLOUD_ALERT_GROUPS), None)
    if group_index is None:
        return False
    return bool(GCLOUD_ALERT_WRITES & set(pos[group_index + 1:])) or any(
        a.startswith(("--auto-ack", "--flags-file")) for a in args)


def rule(name, args, cwd, assigns=(), state=None):
    """Why this command needs the user's approval, or None.

    assigns are the NAME=value words in front of the command. state["env_loaded"] is True when an earlier part of
    the same command exported, sourced or assigned database variables; state["remote"] when the command runs on
    another machine (ssh, kubectl exec); state["text"] is the whole command, for piped input.

    shortcut: the gate sees one Bash command, so it cannot see exports from the user's shell profile (each Bash
    call starts a fresh shell), ~/.pg_service.conf, ~/.my.cnf, .pgpass, `gh repo set-default` or fork resolution
    when -R is absent, or a SELECT that calls a side-effecting function (SELECT drop_everything(),
    SELECT pg_terminate_backend(...)), which passes as read-only on a remote host. Upgrade by asking for the
    resolved target first; SR-01 already makes the agent resolve targets before writing.
    """
    pos = positionals(args)
    pairs = set(zip(pos, pos[1:]))
    if name == "git":
        return git_rule(args, cwd, state or {})
    state = state or {}
    if name == "gh":
        return gh_rule(args, effective_env(assigns, state.get("exported")), cwd, state)
    if name == "rm":
        return rm_rule(args, cwd)
    if name in DB_STATEMENT_FLAGS:
        env = effective_env(assigns)
        if state.get("env_loaded"):
            env["PGSERVICE"] = "?"  # an earlier export or source may have set any variable: ambiguous
        return db_rule(name, args, env, remote=state.get("remote", False), text=state.get("text", ""))
    if name in ("docker", "docker-compose"):
        return docker_rule(name, args)
    if name in ("terraform", "tofu"):
        tf_pos = positionals(args[2:] if args[:1] == ["-chdir"] else args)  # "-chdir DIR" takes its value as a word
        if tf_pos[:1] == ["apply"]:
            return ask_unless_non_prod(name, args, cwd, state)  # the allow itself comes from approvals.py
        hit = tf_pos[:1] in (["destroy"], ["import"]) or tf_pos[:2] == ["state", "rm"]
    elif name == "pulumi":
        hit = positionals(args, {"-C", "--cwd", "-s", "--stack"})[:1] in (["up"], ["update"], ["destroy"])
    elif name == "kubectl":
        kpos = positionals(args, KUBE_ARGS)
        hit = bool(kpos) and kpos[0] in KUBE_WRITES and not (kpos[0] == "rollout" and kpos[1:2] in (["status"], ["history"]))
    elif name == "helm":
        hit = positionals(args, HELM_ARGS)[:1] in (["install"], ["upgrade"], ["uninstall"], ["rollback"], ["delete"])
    elif name == "vercel":
        hit = any(a.startswith("--prod") for a in args)
    elif name == "netlify":
        hit = pos[:1] == ["deploy"] and any(a.startswith("--prod") for a in args)
    elif name in ("fly", "flyctl"):
        hit = positionals(args, {"-a", "--app", "-c", "--config"})[:1] == ["deploy"]
    elif name == "wrangler":
        hit = bool({"deploy", "publish", "delete"} & set(pos))
    elif name == "cf":
        hit = pos[:1] == ["deploy"]
    elif name == "firebase":
        hit = positionals(args, {"--project", "-P"})[:1] in (
            ["deploy"], ["firestore:delete"], ["database:remove"], ["functions:delete"], ["database:set"])
    elif name == "gcloud":
        hit = bool({"deploy", "delete"} & set(pos)) or gcloud_alert_write(args)
    elif name == "aws":
        hit = any(p.startswith("delete-") for p in pos) or bool(
            pairs & {("s3", "rm"), ("s3", "rb"), ("cloudformation", "deploy"), ("cloudformation", "delete-stack")})
    elif name == "supabase":
        hit = bool(pairs & {("db", "push"), ("db", "reset"), ("functions", "deploy")})
    elif name in ("npm", "pnpm", "yarn"):
        hit = "publish" in pos[:3] and "--dry-run" not in args
    elif name == "twine":
        hit = pos[:1] == ["upload"]
    elif name == "cargo":
        hit = [p for p in pos if not p.startswith("+")][:1] == ["publish"] and "--dry-run" not in args
    else:
        hit = False
    return EXTERNAL if hit else None


def in_place_flag(args, in_place_chars, stop_chars, long_flag=""):
    """True when a short option cluster sets in-place editing before an option that takes the rest of it."""
    for a in args:
        if a == "--":
            return False
        if long_flag and a.startswith(long_flag):
            return True
        if a.startswith("-") and not a.startswith("--"):
            j = 1
            while j < len(a):
                if a[j] in in_place_chars:
                    return True
                if a[j] in stop_chars:
                    break
                if a[j] in "0l":  # perl -0 and -l take optional digits
                    j += 1
                    while j < len(a) and a[j].isdigit():
                        j += 1
                    continue
                j += 1
    return False


def shell_write(name, args, writes, heredoc, bodies, cwd):
    """True when a factory subagent is writing a file from the shell instead of Edit/Write."""
    if heredoc:
        targets = writes + (positionals(args) if name == "tee" else [])
        if any(not safe_write_target(t, cwd) for t in targets):
            return True
    if name in ("sed", "gsed"):
        return in_place_flag(args, "iI", "efl", "--in-place")  # -I is BSD sed in-place
    if name == "perl":
        return in_place_flag(args, "i", "MmIdDxCeE")
    if PYTHON.fullmatch(name):
        codes = [args[k + 1] for k in range(len(args) - 1) if re.fullmatch(r"-[A-Za-z]*c", args[k])]
        if heredoc and not codes:
            codes = [body for body, _ in bodies]
        return any(PY_WRITE.search(code) for code in codes)
    return False


def unwrap(words, ctx, depth, findings):
    """Strip sudo, env, VAR=value, xargs, npx and similar. Returns (the real command first, the NAME=value words)."""
    assigns = []
    while words:
        head = os.path.basename(words[0])
        if head == "function":  # function NAME { body }: the body follows the name
            words = words[2:]
            continue
        if ASSIGNMENT.match(words[0]):
            assigns.append(words[0])
            words = words[1:]
            continue
        two_word = len(words) > 1 and (head, words[1]) in TWO_WORD_WRAPPERS
        if head not in WRAPPERS and not two_word:
            return words, assigns
        with_arg = TWO_WORD_ARGS if two_word else WRAPPERS[head]
        i = 2 if two_word else 1
        while i < len(words) and words[i].startswith("-") and words[i] != "-":
            if words[i] == "--":
                i += 1
                break
            opt, eq, value = words[i].partition("=")
            if not eq and (opt in with_arg or (len(opt) > 2 and opt[1] != "-" and "-" + opt[-1] in with_arg)):
                value = words[i + 1] if i + 1 < len(words) else ""  # also a cluster ending in such an option: -iu
                i += 2
            else:
                i += 1
            if opt in with_arg and opt in STRING_OPTS and value:
                findings.extend(scan(value, ctx, depth + 1))
        words = words[i:]
        if head in ("xargs", "parallel") and words and ctx[2].get("no_wait"):
            ctx[2]["cache"]["xargs"] = True
            if owner_policy.xargs_held(command_name(words[0]), words[1:]):
                findings.append(("rewrite", " ".join([head, *words])[:120], owner_policy.XARGS_HINT))
        elif head in ("xargs", "parallel") and words and (not re.fullmatch(r"[\w./@+-]+", words[0])
                                                         or command_name(words[0]) in ("gh", "terraform", "tofu")):
            # xargs and parallel add words read at run time, so the words that pick the rule are unseen (#318)
            findings.append(("ask", " ".join([head, *words])[:120], UNPARSED))
        if head == "timeout" and words:
            words = words[1:]  # the duration
    return words, assigns


def command_name(word):
    """Program name without its path or npx-style @version (wrangler@3 -> wrangler)."""
    name = os.path.basename(word)
    if "@" in name[1:]:
        name = name[:name.index("@", 1)]
    return CLI_ALIASES.get(name, name)


def here_strings(seg):
    """The words of a pipeline segment that follow a `<<<` operator."""
    return [seg[j + 1][0] for j in range(len(seg) - 1) if seg[j] == ("<<<", True) and not seg[j + 1][1]]


def remember_gh_env(state, assigns):
    """Keep the GH_REPO and GH_HOST an earlier part of the command line sets, so a later gh command is judged by them."""
    for a in assigns:
        key, _, value = a.partition("=")
        if key.rstrip("+") in ("GH_REPO", "GH_HOST"):
            state.setdefault("exported", {})[key.rstrip("+")] = value


def check_words(words, writes, heredoc, bodies, ctx, depth, piped=False, strings=()):
    findings = []
    cwd, subagent, state = ctx
    heads = [os.path.basename(w) for w in words if not ASSIGNMENT.match(w)][:1] if state.get("no_wait") else []
    words, assigns = unwrap(words, ctx, depth, findings)
    if heads == ["env"] and not words:
        findings.append(("never", "env", owner_policy.SECRET_HINT.format(what="every environment variable")))
    if not words:
        state["env_loaded"] |= any(a.partition("=")[0].rstrip("+") in DB_ENV for a in assigns)
        remember_gh_env(state, assigns)
        return findings
    name, args = command_name(words[0]), words[1:]
    name = NO_WAIT_ALIASES.get(name, name) if state.get("no_wait") else name
    if name in ("export", "declare", "typeset", "readonly"):
        remember_gh_env(state, [a for a in args if "=" in a])
    if (name in ("source", ".") or (name == "set" and "a" in short_flags(args))
            or (name in ("read", "printf", "export", "declare", "typeset", "readonly") and "GH_REPO" in args)):
        remember_gh_env(state, ["GH_REPO=?"])  # set from a file or an input the gate cannot read: asks like an unknown repo
    env_loaded = state["env_loaded"]  # read before this command's own effect: it only matters for later commands
    if name in ("export", "source", ".") or (name == "set" and "a" in short_flags(args)):
        state["env_loaded"] = True
    what = " ".join(words)
    if prod_command(words, cwd):
        findings.append(("ask", what, PROD_COMMAND))
    marked = state.get("marked") or set()
    endpoint = gh_api_endpoint(args) if name == "gh" else None
    dynamic = state.get("dynamic") or set()
    fixed_read = name == "gh" and tuple(args[:2]) in GH_FIXED_READS and not (set(args[:2]) & (marked | dynamic))
    # A bare `[` or `[[` is the test command, not a glob.
    if (words[0] in marked and words[0] not in ("[", "[[")) or (name in ("gh", "terraform", "tofu") and not fixed_read and any(
            a in marked and not (a == endpoint and plain_endpoint(a)) for a in args)):
        findings.append(("ask", what[:120], UNPARSED))  # a brace or glob can add a flag or pick the rule at run time
    # A word filled in at run time can pick the rule: in gh any such word asks, because gh's parser can read a value
    # word as a flag or a positional (#314). terraform and tofu flag words (an unquoted one is already marked) pass.
    # Exception: a quoted word that only fills a text flag of an issue-family command (--body "$(cat f)"). An unquoted
    # (marked) one still asks above, because the shell could split it into more flags.
    # In `gh api` a quoted word that can only be the path or an output filter of a read passes too (gh_rest.py).
    text_values = issue_text_values(args) if name == "gh" else set()
    if name == "gh" and gh_rest and opted_in(cwd):
        text_values |= gh_rest.quoted_run_time_words(sys.modules[__name__], args, marked, dynamic,
                                                     str(state.get("text", "")))
    if name in ("gh", "terraform", "tofu") and not fixed_read and any(
            a in dynamic and (name == "gh" or not a.startswith("-")) and i not in text_values
            for i, a in enumerate(args)):
        quoting_helps = endpoint in dynamic & marked and re.match(r"/?[a-z][a-z-]*/", endpoint) and opted_in(cwd)
        findings.append(("ask", what[:120], UNQUOTED if quoting_helps else UNPARSED))
    if subagent in GH_ONLY and name != "gh":
        findings.append(("deny", what, GH_ONLY_WHY))
    first = (positionals(args)[:1] or [""])[0]
    unresolved = re.search(r"[$`]", words[0])
    if ((unresolved or (name not in ("rm", "sed", "perl", *TEST_PROGRAMS) and re.search(r"[$`]", first))) and FALLBACK.search(what)) or (
            unresolved and RISKY.search(what)) or (name in ("git", "gh") and first.startswith("$")):
        findings.append(("ask", what[:120], UNPARSED))  # name or subcommand built at runtime
    if name in SHELLS:
        c_index = next((k for k, a in enumerate(args) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a)), None)
        if c_index is not None:
            rest = [a for a in args[c_index + 1:] if not a.startswith("-")]
            if rest:
                findings.extend(scan(rest[0], ctx, depth + 1))
        elif heredoc:
            for body, _ in bodies:
                findings.extend(scan(body, ctx, depth + 1))
            for text in strings:  # a here-string fed to a shell is a script (#319)
                findings.extend(scan(text, ctx, depth + 1))
                if text in dynamic:
                    findings.append(("ask", what, PIPED_SHELL))  # its text is only known at run time
        elif piped and not positionals(args):
            findings.append(("ask", what, PIPED_SHELL))
    elif name == "eval":
        findings.extend(scan(" ".join(args), ctx, depth + 1))
    elif name == "find":
        for k, a in enumerate(args):
            if a in ("-exec", "-execdir", "-ok", "-okdir"):
                inner = []
                for b in args[k + 1:]:
                    if b in (";", "+"):
                        break
                    inner.append(b)
                findings.extend(check_words(inner, [], False, bodies, ctx, depth + 1))
    elif PYTHON.fullmatch(name) and "-m" in args:
        findings.extend(check_words(args[args.index("-m") + 1:], [], False, bodies, ctx, depth + 1))
    if name in ("ssh", "kubectl", "docker", "docker-compose"):
        findings.extend(runner_findings(name, args, effective_env(assigns), what, ctx, depth))
    if state.get("no_wait"):
        held = owner_policy.review(sys.modules[__name__], name, args, words, assigns, cwd, {**state, "env_loaded": env_loaded},
                                   writes=writes, strings=strings, piped=piped, heredoc=heredoc)
        why = None
        if held and not (name in ("gh", "terraform", "tofu") and held[0] == "rewrite" and findings):
            findings.append((held[0], what, held[1]))  # an unreadable gh or terraform call already has its finding
    else:
        why = rule(name, args, cwd, assigns, {**state, "env_loaded": env_loaded})
    if why:
        findings.append(("ask", what, why))
    if subagent and shell_write(name, args, writes, heredoc, bodies, cwd):
        findings.append(("deny", what, ""))
    return findings


def fallback(text):
    return [("ask", text.strip()[:120], UNPARSED)] if FALLBACK.search(text) else []


def scan(text, ctx, depth=0):
    """Findings (decision, what, why) for one piece of shell text."""
    if depth > MAX_DEPTH:
        return [("ask", text.strip()[:120], UNPARSED)]
    try:
        tokens, bodies, subs, marks, dynamic = lex_marked(text)
    except ValueError:
        return [("ask", text.strip()[:120], UNPARSED)] if ctx[2].get("no_wait") else fallback(text)
    ctx[2].setdefault("marked", set()).update(tokens[i][0] for i in marks)
    ctx[2].setdefault("dynamic", set()).update(tokens[i][0] for i in dynamic)
    findings = []
    for inner in subs:
        findings.extend(scan(inner, ctx, depth + 1))
    if ctx[2].get("no_wait"):
        for (tok, is_op), (target, target_op) in zip(tokens, tokens[1:]):
            if is_op and tok in ("<", "<>") and not target_op and owner_policy.SECRET_FILE.search(target):
                findings.append(("never", f"< {target}", owner_policy.SECRET_HINT.format(what="a file that holds secrets")))
    for pipeline in pipelines(tokens):
        parts = [split_redirects(seg) for seg in pipeline]
        heredoc = any(h for _, _, h in parts)
        for k, ((words, writes, _), seg) in enumerate(zip(parts, pipeline)):
            findings.extend(check_words(words, writes, heredoc, bodies, ctx, depth, piped=k > 0,
                                        strings=here_strings(seg)))
    return findings


def in_factory_project(cwd):
    return bool(factory_roots(cwd))


def no_wait_decision(findings, command, cwd, session):
    """The deny for findings under `Approvals: no-wait`, or None. Never an ask, also not in container mode."""
    gate = sys.modules[__name__]
    held = [(f[0], f[1], f[2]) if f[0] in owner_policy.HELD else (kind, f[1], text)
            for f in findings for kind, text in [owner_policy.from_ask(gate, f[2], command)]]
    if not held:
        return None
    reason = owner_policy.answer(gate, held, command, cwd, factory_roots(cwd), session)
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def decision(findings, command=None):
    """The hook output for these findings, or None. `command` is the raw text, used only by container mode."""
    # Literal "deny" / "ask" only, never a variable: the plugin directory review must see this hook cannot approve.
    denies = [f for f in findings if f[0] == "deny"]
    if denies:
        what = "; ".join(dict.fromkeys(f"`{w[:120]}`" for _, w, _ in denies))
        why = next((w for _, _, w in denies if w), "")
        reason = f"{why} Denied: {what}." if why else (
            f"Software Factory gate: {what} writes a file from the shell. "
            "Use the Edit or Write tool for file changes (contract rule 9.12).")
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}
    if in_container() and command is not None and not CONTAINER_RISKY.search(command) \
            and not CONTAINER_GH_RISKY.search(command):
        # an unparsed plain command only touches the container's own volume; local and piped-shell asks stay (the volume
        # holds the only copy of sign-ins and unpushed work)
        findings = [f for f in findings if f[2] not in CONTAINER_QUIET]
    if findings:
        what = "; ".join(dict.fromkeys(f"`{w[:120]}` is {why}" for _, w, why in findings))
        reason = f"Software Factory gate: {what}. Approve only if the user approved this exact action."
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                                       "permissionDecisionReason": reason}}
    return None


def out_of_time(signum, frame):
    raise OutOfTime


NO_WAIT_LENGTH = 30000  # a longer command is not read: a single slow pattern cannot be interrupted by the timer
NO_WAIT_FAULT = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "deny",
    "permissionDecisionReason": "Software Factory gate (Approvals: no-wait) [rewrite] the checks failed or took too long, so "
                                "nothing ran. Run one short, plain command per Bash call, or try again in a moment."}}


def limited(judge, *args):
    """judge(*args) with a time limit and with every fault a deny: under no-wait nothing goes because a check broke."""
    try:
        signal.signal(signal.SIGALRM, out_of_time)
        signal.setitimer(signal.ITIMER_REAL, NO_WAIT_SECONDS)
        try:
            return judge(*args)
        finally:
            signal.setitimer(signal.ITIMER_REAL, 0)
    except BaseException:
        return NO_WAIT_FAULT


def judge_no_wait(command, cwd, subagent, state, facts, session):
    """The hook output for one Bash command under `Approvals: no-wait`: a deny, or None for go."""
    if len(command) > NO_WAIT_LENGTH:
        return NO_WAIT_FAULT
    state.update(no_wait=facts, roots=[str(root) for root in factory_roots(cwd)], cache={})
    findings = scan(command, (cwd, subagent, state))
    denies = [f for f in findings if f[0] == "deny"]  # a role's own limits first, as in every mode
    return decision(denies, command) if denies else no_wait_decision(findings, command, cwd, session)


def judge_mcp(payload, cwd):
    """The deny for an MCP tool that would do what the Bash gate holds under no-wait, or None. Silent in other modes."""
    tool, tool_input = payload["tool_name"], payload.get("tool_input")
    if os.environ.get("RETRO_DIGEST_SEND"):  # gmail_send_guard.py judges the digest call
        return None
    held = owner_policy.review_mcp(sys.modules[__name__], tool, tool_input if isinstance(tool_input, dict) else {}, cwd)
    return no_wait_decision([(held[0], tool, held[1])], tool, cwd, str(payload.get("session_id") or "")) if held else None


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return 0
    if not isinstance(payload, dict):
        return 0
    if str(payload.get("tool_name") or "").startswith("mcp__"):
        cwd = str(payload.get("cwd") or os.getcwd())
        out = limited(judge_mcp, payload, cwd) if no_wait_facts(cwd) else None
        if out:
            print(json.dumps(out))
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip():
        return 0
    cwd = str(payload.get("cwd") or os.getcwd())
    prefix, _, name = str(payload.get("agent_type") or "").rpartition(":")
    factory = prefix in ("", "software-factory") and name in FACTORY_AGENTS
    if not factory and not in_factory_project(cwd):
        return 0
    # The Team Lead may be the main session; every other factory agent is a specialist subagent.
    subagent = name if factory and (bool(payload.get("agent_id")) or name != "team-lead") else ""
    state = {"env_loaded": False, "remote": False, "text": command, "payload": payload}
    facts = no_wait_facts(cwd)
    if facts:
        out = limited(judge_no_wait, command, cwd, subagent, state, facts, str(payload.get("session_id") or ""))
        if out:
            print(json.dumps(out))
        return 0
    try:
        findings = scan(command, (cwd, subagent, state))
    except Exception:  # in scope, so an internal error fails toward asking
        findings = [("ask", command.strip()[:120], UNPARSED)]
    out = decision(findings, command)
    if out:
        print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
