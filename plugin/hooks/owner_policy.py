"""What the gate does under `Approvals: no-wait`: go or deny, never ask (owner decision 2026-12-30).

gate.py reads the shell text and calls review() for every simple command it finds. The answer is None (go) or
(class, text), and gate.py turns every class into a deny that says what to do instead:

  rewrite       the gate cannot read or prove this form; the text gives a form it can judge
  save          work would be lost; commit and push first
  never         prints a secret, or force-pushes the main branch
  irreversible  not production, but hard to undo or aimed at outsiders; logged for the daily summary
  production    waits for the owner, in the owner inbox; the session carries on with other work

Two rules keep this safe. Nothing goes because a check failed: an unknown verb of a cloud tool, an unproven target or a
gh error is held. And whatever goes only because the facts call it non-prod is proven by approvals.py against the
working copy AND GitHub's default branch, for the whole Bash command, never for a part of one.

Known limits (docs/TRUST.md): the gate reads commands, not what a script or a program does when it runs.
"""

import fnmatch
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

import approvals
from retro_scrub import GOOGLE_API_KEY, JWT, KEY_ASSIGNMENT, PASSWORD_PAIR, TOKEN
from worktree_safety import GIT_PREFIX

HELD = ("never", "production", "irreversible", "save", "rewrite")  # strongest first
GIT_SECONDS = 3
INBOX_SECONDS = 2
DEPLOY_AGENT = "devops-engineer"  # the one subagent that may run a proven non-prod deploy, apply or variable change

TAIL = {
    "never": "Do not run this in any form.",
    "production": "Only the owner approves production, and nobody answers here. It is in the owner inbox "
                  "(`owner-inbox list`). Prepare everything else it needs, note it in status.md under what waits for the "
                  "owner, and carry on with other work. Do not try another route.",
    "irreversible": "Take a route that can be undone, or skip it. It is logged for the daily summary "
                    "(`owner-inbox skipped`).",
    "save": "Commit and push the work first; this goes when nothing would be lost.",
    "rewrite": "Run the form above as its own Bash call. Nobody needs to approve it.",
}

# ---- secrets -----------------------------------------------------------------------------------------------------

READERS = {"cat", "bat", "less", "more", "head", "tail", "nl", "tac", "grep", "egrep", "fgrep", "rg", "awk", "gawk", "sed",
           "cut", "sort", "uniq", "base64", "xxd", "od", "hexdump", "strings", "jq", "yq", "diff", "paste", "fold", "rev"}
SECRET_FILE = re.compile(
    r"(?:^|/|:)(?:\.env(?:\.(?!example$|sample$|template$|dist$|defaults$)[\w.-]+)?|\.envrc|\.netrc|\.pypirc|\.pgpass"
    r"|\.git-credentials|id_(?:rsa|dsa|ecdsa|ed25519)|[\w.-]+\.(?:pem|p12|pfx|keystore|jks)|[\w.-]*private[\w.-]*\.key"
    r"|\.aws/credentials|\.docker/config\.json|\.config/gh/hosts\.yml|\.kube/config|credentials(?:\.json)?"
    r"|application_default_credentials\.json|service[-_]?account[\w.-]*\.json|proc/[^/]+/environ)$", re.I)
SECRET_NAME = re.compile(r"\$\{?!?\w*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|CREDENTIAL)\w*", re.I)
SECRET_CALLS = {  # program -> word runs that print a secret value
    "gcloud": (("secrets", "versions", "access"), ("auth", "print-access-token"), ("auth", "print-identity-token"),
               ("auth", "application-default", "print-access-token")),
    "aws": (("secretsmanager", "get-secret-value"), ("ecr", "get-login-password"), ("sts", "get-session-token"),
            ("sts", "assume-role"), ("configure", "export-credentials")),
    "az": (("keyvault", "secret", "show"), ("account", "get-access-token")),
    "firebase": (("functions:secrets:access",),), "kubectl": (("get", "secret"), ("get", "secrets")),
    "vault": (("read",), ("kv", "get")), "op": (("read",), ("item", "get")), "doppler": (("secrets",),),
    "security": (("find-generic-password",), ("find-internet-password",)), "heroku": (("config",), ("config:get",)),
    "pass": (("show",),),
}


def has_run(words, run):
    return any(tuple(words[i:i + len(run)]) == run for i in range(len(words) - len(run) + 1))


def prints_secret(name, args, gate):
    """What this command would print, or None. Common forms only: it is a guard, not a leak scanner."""
    if name in READERS and not (gate.short_flags(args) & {"c", "q", "l"} and name in ("grep", "egrep", "fgrep", "rg")):
        hit = next((a for a in args if not a.startswith("-") and SECRET_FILE.search(a)), None)
        if hit:
            return "a file that holds secrets"
    if name == "git" and any(":" in a and SECRET_FILE.search(a) for a in args):
        return "a file that holds secrets"
    if name in ("echo", "printf") and any(SECRET_NAME.search(a) for a in args):
        return "a secret variable"
    if name == "printenv" or (name in ("export", "declare", "typeset") and args in ([], ["-p"], ["-x"], ["-px"])) \
            or (name == "set" and not args):
        return "every environment variable"
    if any(has_run(gate.positionals(args), run) for run in SECRET_CALLS.get(name, ())):
        return "a secret value"
    if name == "aws" and "--with-decryption" in args:
        return "a secret value"
    return None


SECRET_HINT = ("prints {what}. Check that a name is set with `grep -c '^NAME=' <file>` or `compgen -e`, and let the program "
               "that needs the value read it itself")

# ---- cloud tools: a verb on the read or local list goes, everything else needs a proof ---------------------------------

READ_VERBS = {"list", "ls", "describe", "get", "logs", "log", "read", "status", "info", "version", "help", "whoami", "search",
              "show", "view", "inspect", "top", "explain", "diff", "tail", "history", "validate", "lint", "print", "head",
              "stat", "du", "doctor", "docs"}
WRITE_VERBS = {"create", "update", "delete", "deploy", "set", "unset", "add", "remove", "rm", "apply", "destroy", "import",
               "enable", "disable", "start", "stop", "restart", "run", "execute", "exec", "invoke", "call", "submit", "patch",
               "replace", "scale", "promote", "rollback", "publish", "push", "cp", "mv", "rsync", "sync", "reset", "resize",
               "login", "logout", "activate", "ssh", "scp", "write", "copy", "move", "grant", "revoke", "sign", "access"}
LOCAL_VERBS = {  # these run on this machine, or only build, plan or preview
    "firebase": {"emulators:start", "emulators:exec", "serve", "init", "use", "functions:shell"},
    "vercel": {"dev", "build", "link", "pull", "deploy", "init"}, "netlify": {"dev", "build", "link", "deploy", "init"},
    "wrangler": {"dev", "types", "init"}, "supabase": {"start", "stop", "init", "gen", "test", "link"},
    "helm": {"template", "repo", "dependency", "pull", "package", "env"},
    "kubectl": {"config", "wait", "port-forward", "kustomize", "cluster-info", "api-resources", "api-versions", "auth",
                "events", "completion"},
    "pulumi": {"preview", "about", "stack", "config"}, "sam": {"build", "local", "init"}, "cdk": {"synth", "synthesize", "init"},
    "serverless": {"offline", "package"}, "sls": {"offline", "package"}, "fastlane": {"test", "tests", "lanes"},
}
CLOUD_VALUE_FLAGS = {
    "aws": {"--profile", "--region", "--output", "--query", "--endpoint-url"},
    "az": {"--subscription", "--output", "-o", "--query"}, "netlify": {"--filter", "--auth"},
    "firebase": {"--project", "-P", "--account"}, "vercel": {"--scope", "-S", "--token", "-t", "--cwd"},
    "fly": {"-a", "--app", "-c", "--config"}, "wrangler": {"-c", "--config", "-e", "--env"},
    "supabase": {"--workdir"}, "pulumi": {"-C", "--cwd", "-s", "--stack"},
}
CLOUD = {"gcloud", "gsutil", "bq", "aws", "az", "kubectl", "oc", "helm", "firebase", "vercel", "netlify", "fly", "wrangler",
         "supabase", "pulumi", "heroku", "railway", "doctl", "cf", "cdk", "sam", "serverless", "sls", "sst", "amplify", "eas",
         "fastlane", "ansible", "ansible-playbook", "argocd", "flux", "copilot", "eb"}
CLOUD_VERB_FLAGS = {"--version", "--help", "-h", "-v"}
AWS_READ = re.compile(r"(?:describe|list|get|batch-get|head|lookup|search|filter|estimate|validate|wait|ls|tail|help)(?:-.*)?")
TF_READS = {"plan", "init", "validate", "fmt", "show", "output", "providers", "version", "graph", "get", "console", "metadata"}
TF_SUB_READS = {"state": {"list", "show", "pull"}, "workspace": {"list", "show", "select", "new"}}
PROD_FLAG = re.compile(r"--prod(?:uction)?(?:=.*)?|--target=prod.*", re.I)


def cloud_read(name, args, gate):
    """True when a cloud tool only reads, plans, previews or works on this machine."""
    flags = gate_flags(gate).get(name, set()) | CLOUD_VALUE_FLAGS.get(name, set())
    pos = gate.positionals(args, flags)
    if any(PROD_FLAG.fullmatch(a) for a in args) or any(
            v.lower().startswith("prod") for v in gate.option_values(args, ("--target",))):
        return False
    if not pos:
        return name == "vercel" or not args or set(args) <= CLOUD_VERB_FLAGS  # a bare `vercel` is a preview deploy
    if name == "aws":
        return len(pos) > 1 and bool(AWS_READ.fullmatch(pos[1])) or pos[0] == "help"
    if name == "kubectl" and pos[0] == "auth":
        return pos[1:2] in (["can-i"], ["whoami"])
    if name == "kubectl" and pos[0] == "config":
        return pos[1:2] in (["view"], ["get-contexts"], ["current-context"], ["get-clusters"]) and "--raw" not in args
    if name == "kubectl" and pos[0] == "rollout":
        return pos[1:2] in (["status"], ["history"])
    if name == "pulumi" and pos[0] in ("stack", "config"):
        return "--show-secrets" not in args and pos[1:2] in ([], ["ls"], ["output"], ["get"])
    if name == "supabase" and pos[0] in ("db", "migration"):
        return pos[1:2] in (["diff"], ["lint"], ["start"], ["dump"], ["new"], ["list"])
    if pos[0] in LOCAL_VERBS.get(name, ()):
        return True
    if name == "gcloud":  # the first word is a group (`gcloud run services list`), after an optional alpha or beta
        pos = pos[1:] if pos[0] in ("alpha", "beta") else pos
        pos = pos[1:] if len(pos) > 1 else pos
    for word in pos:  # the first word that is a known verb decides; `apps:list` counts as `list`
        verb = word.rpartition(":")[2]
        if verb in READ_VERBS or verb.startswith(("get-", "list-", "describe-")):
            return True
        if verb in WRITE_VERBS:
            return False
    return False


def gate_flags(gate):
    return {"kubectl": gate.KUBE_ARGS, "helm": gate.HELM_ARGS, "gcloud": gate.GCLOUD_VALUE_FLAGS}


# ---- other programs ------------------------------------------------------------------------------------------------

REMOTE_READS = {"ls", "cat", "head", "tail", "grep", "egrep", "zgrep", "wc", "stat", "ps", "df", "du", "free", "uptime", "whoami",
                "hostname", "id", "pwd", "cd", "echo", "date", "uname", "journalctl", "which", "true", "test", "[", "sort",
                "uniq", "cut"}
MAILERS = {"mail", "mailx", "sendmail", "mutt", "msmtp", "swaks"}
REMOTE_COPY = re.compile(r"(?:[\w.-]+@)?[\w.-]+:(?!//).*|(?:rsync|sftp|ftp|scp)://.*", re.S)
HTTP_TOOLS = {"curl", "wget", "http", "https", "xh", "xhs"}
CURL_VALUE_LETTERS = set("AbcCdDeEFhHKmoPQrtTuUwxXyYz")
CURL_WRITE_LONG = ("--data", "--form", "--upload-file", "--json")
WGET_WRITE = ("--post-data", "--post-file", "--body-data", "--body-file")
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
GITHUB_HOSTS = {"api.github.com", "github.com", "uploads.github.com"}
LOCAL_HOSTS = {"0.0.0.0", "host.docker.internal"}
DOCKER_READS = {"ps", "logs", "images", "inspect", "info", "version", "stats", "top", "events", "ls", "port", "diff", "history"}
RUNNERS = {"npm", "pnpm", "yarn", "bun", "make", "gmake", "just", "task", "rake", "nx", "turbo", "mise"}
DEPLOY_WORD = re.compile(r"(?<![a-z])(?:deploy|promote|rollout|ship)(?![a-z])", re.I)
PROD_WORD = re.compile(r"(?<![a-z])(?:prod|production|prd|live)(?![a-z])", re.I)
DEV_WORD = re.compile(r"(?<![a-z])(?:dev|development|staging|stage|stg|preview|test|qa|sandbox|local|dry-run)(?![a-z])", re.I)
# rm -rf of these is a rebuild, not a loss, when git ignores them
REGENERATED = {"node_modules", "dist", "build", "out", ".next", ".nuxt", ".turbo", ".cache", ".parcel-cache", "coverage",
               "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".venv", "venv", "target", ".gradle",
               "DerivedData", ".dart_tool", "htmlcov", ".software-factory-tmp", "test-results", "playwright-report"}


def curl_write(name, args):
    """True when an HTTP client call sends data or uses a method other than GET, HEAD or OPTIONS."""
    if name in ("http", "https", "xh", "xhs"):
        words = [a for a in args if not a.startswith("-")]
        return bool(words) and ((words[0].isupper() and words[0] not in READ_METHODS)
                                or any(re.search(r"(?<!=)(?::=|=|@)(?!=)", w) for w in words[1:]
                                       if not URL.match(w) and "==" not in w))
    method, body = "", False
    for i, a in enumerate(args):
        following = args[i + 1] if i + 1 < len(args) else ""
        long_name, eq, value = a.partition("=")
        if long_name in ("--request", "--method"):
            method = value if eq else following
        elif a.startswith("--"):
            body = body or a.startswith(CURL_WRITE_LONG if name == "curl" else WGET_WRITE) or long_name == "--config"
        elif name == "curl" and a.startswith("-") and a != "-":
            for k, letter in enumerate(a[1:], 2):
                if letter == "X":
                    method = a[k:] or following
                body = body or letter in "dFTK"  # -K reads options from a file the gate cannot see
                if letter in CURL_VALUE_LETTERS:
                    break
    get = name == "curl" and ("--get" in args or any(re.fullmatch(r"-[a-zA-Z]*G[a-zA-Z]*", a) for a in args))
    return bool(method and method.upper() not in READ_METHODS) or (body and not get and not method)


URL = re.compile(r"[a-z][a-z0-9+.-]*://", re.I)


def url_hosts(args):
    """Host of each word that reads as a URL; "?" for one that cannot be read. curl also takes a URL with no scheme."""
    hosts = []
    for i, a in enumerate(args):
        value = a.partition("=")[2] if a.startswith("--url=") else a
        if URL.match(value):
            try:
                hosts.append((urlsplit(value).hostname or "?").lower())
            except ValueError:
                hosts.append("?")
        elif value.startswith("$") or (not a.startswith("-") and re.match(r"[\w.-]+\.[a-z]{2,}(?::\d+)?(?:/|$)", value)
                                       and args[i - 1:i] not in (["-o"], ["--output"], ["-H"])):
            hosts.append("?" if "$" in value else re.split(r"[:/]", value)[0].lower())
        elif re.match(r":\d|localhost\b", value):
            hosts.append("localhost")
    return hosts or ["?"]


# ---- the review of one command ---------------------------------------------------------------------------------------

class Review:
    """One simple command of a Bash call. Every method returns None (go) or (class, text)."""

    def __init__(self, gate, name, args, words, assigns, cwd, state):
        self.gate, self.name, self.args, self.words = gate, name, args, words
        self.assigns, self.cwd, self.state = assigns, cwd, state
        self.payload = state.get("payload") or {}
        self.env = os.environ

    # -- helpers

    def alone(self):
        """True when this is the whole Bash command: no compound, pipe, cd, wrapper, NAME=value or remote hop."""
        whole = self.gate.single_simple_command(self.state.get("text", ""))
        return bool(whole) and not self.state.get("remote") and whole == self.words

    def not_alone(self):
        shown = " ".join(self.words)[:160]
        return "rewrite", f"run it as the only command of its own Bash call, with literal values and no cd, pipe, loop, " \
                          f"NAME=value or wrapper: `{shown}`"

    def git(self, *args, repo=None):
        """stdout of a read-only git call, or None when it fails."""
        try:
            done = subprocess.run([*GIT_PREFIX, "-C", str(repo or self.cwd), *args], capture_output=True, text=True,
                                  timeout=GIT_SECONDS)
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    def subagent_block(self, deploy=False):
        """Only the Team Lead merges and removes branches; DevOps may also run a proven non-prod deploy."""
        agent = str(self.payload.get("agent_type") or "").rpartition(":")[2]
        if not self.payload.get("agent_id") or (deploy and agent == DEPLOY_AGENT):
            return None
        return "rewrite", "the Team Lead runs this from the main session: return `Status: blocked` with the exact command"

    def lead_payload(self):
        return {k: v for k, v in self.payload.items() if k != "agent_id"}

    def proof(self, prove, *args, deploy=False):
        """None when approvals.py proves this whole command non-prod, else why not. Runs one proof per Bash call."""
        blocked = self.subagent_block(deploy)
        if blocked:
            return blocked
        if not self.alone():
            return self.not_alone()
        verdict, reason = approvals.judge(prove, *args)
        if verdict == "non-prod":
            return None
        if verdict == "fix":
            return "rewrite", f"{reason}. {self.fix_hint()}"
        return "production", reason

    def judged(self, deploy=False):
        """proof() for the commands approvals.classify knows (merge, apply, workflow run, rerun, ...)."""
        return self.proof(approvals.prove_non_prod, [self.words[0], *self.args], self.cwd, self.env, self.lead_payload(),
                          deploy=deploy)

    def fix_hint(self):
        pos = self.gate.positionals(self.args, {"-R", "--repo"})[:2] if self.name == "gh" else []
        slug = self.gate.git_origin(self.cwd) or "<owner>/<repo>"
        forms = {
            ("pr", "merge"): f"The form that goes: `gh pr merge <number> --squash --match-head-commit <sha>` on a PR that is "
                             f"ready and green, with the sha from `gh pr view <number> -R {slug} --json headRefOid`",
            ("workflow", "run"): f"The form that goes: `gh workflow run <file> --ref <branch> -R {slug} -f key=value`",
            ("run", "rerun"): f"The form that goes: `gh run rerun <id> --failed -R {slug}`",
            ("pr", "update-branch"): f"The form that goes: `gh pr update-branch <number> -R {slug}`",
            ("pr", "close"): f"The form that goes: `gh pr close <number> -d -R {slug}`",
        }
        if self.name in approvals.TF_PROGRAMS:
            return "The form that goes: `terraform -chdir=<abs path of a non-prod dir> apply -auto-approve`, no saved plan"
        return forms.get(tuple(pos), "Fix that and run it again. If the check itself keeps failing, leave it and carry on")

    def listed_prod(self, kind, name):
        """True when a Prod entry of the local facts names this target."""
        if "prod_entries" not in self.state:
            self.state["prod_entries"] = approvals.local_prod_entries(self.cwd)
        return any(k == kind and approvals.entry_matches(k, v, name) for k, v in self.state["prod_entries"])

    def listed_command(self, why):
        """A deploy tool or script: goes only as the exact Non-prod `cmd:` entry of the facts."""
        local = any(k == "cmd" and v.split() == self.words for f in self.state["no_wait"] for k, v in f.nonprod)
        if local or not self.alone():
            verdict = self.proof(approvals.prove_command, self.words, self.cwd, self.env, deploy=True)
            if local:
                return verdict
        return "production", f"{why}. The owner frees a dev command by listing it word for word under Non-prod targets " \
                             "(`cmd:`) in the project facts"

    # -- entry

    def run(self):
        what = prints_secret(self.name, self.args, self.gate)
        if what:
            return "never", SECRET_HINT.format(what=what)
        if self.state.get("remote") and self.name not in REMOTE_READS and self.name not in self.gate.SHELLS \
                and self.name not in self.gate.DB_STATEMENT_FLAGS and self.words[1:2] != ["status"]:
            return "production", "it runs on another machine, which the gate counts as production"
        method = {"git": self.review_git, "gh": self.review_gh, "rm": self.review_rm, "docker": self.review_docker,
                  "docker-compose": self.review_docker, "terraform": self.review_terraform, "tofu": self.review_terraform,
                  "kubectl": self.review_kubectl, "ssh": lambda: None}.get(self.name)
        if method:
            return method()
        if self.name in CLOUD:
            return self.review_cloud()
        if self.name in HTTP_TOOLS:
            return self.review_http()
        if self.name in self.gate.DB_STATEMENT_FLAGS:
            return self.review_database()
        if self.name in MAILERS:
            return "irreversible", "it sends a message"
        if self.name in ("scp", "rsync", "sftp", "ftp"):
            targets = [a for a in self.args if not a.startswith("-")]
            sends = self.name in ("sftp", "ftp") or (targets and REMOTE_COPY.fullmatch(targets[-1]))
            return ("production", "it writes to another machine, which the gate counts as production") if sends else None
        if self.legacy():
            return "irreversible", "it publishes to a public registry"  # npm, pnpm, yarn, cargo, twine
        return self.review_script()

    def legacy(self):
        """Why the prod-only gate would ask, or None."""
        return self.gate.rule(self.name, self.args, self.cwd, self.assigns, self.state)

    # -- git

    GLOBAL_OK = {"--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs", "--version", "--help", "-h", "-p",
                 "--paginate", "--bare"}
    KNOWN_SUBS = set("""add am annotate apply archive bisect blame branch bundle cat-file check-attr check-ignore check-ref-format
        checkout cherry cherry-pick clean clone commit config count-objects describe diff diff-files diff-index diff-tree
        difftool fetch for-each-ref format-patch fsck gc grep hash-object help init log ls-files ls-remote ls-tree maintenance
        merge merge-base merge-file merge-tree mergetool mv name-rev notes patch-id prune pull push range-diff read-tree rebase
        reflog remote repack rerere reset restore rev-list rev-parse revert rm shortlog show show-branch show-ref
        sparse-checkout stash status stripspace submodule switch symbolic-ref tag update-index var verify-commit verify-tag
        version whatchanged worktree write-tree lfs""".split())
    SAFE_CONFIG = re.compile(r"user\.(?:name|email)|pull\.(?:rebase|ff)|push\.autosetupremote|fetch\.prune|rebase\.autostash"
                             r"|init\.defaultbranch|rerere\.enabled|merge\.conflictstyle|core\.(?:autocrlf|filemode|ignorecase)",
                             re.I)

    def review_git(self):
        args, i, repo, odd = self.args, 0, self.cwd, False
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-C" and i + 1 < len(args):
                repo, i = os.path.join(repo, args[i + 1]), i + 2
                continue
            if args[i] == "-c" and args[i + 1:i + 2] and args[i + 1].startswith("core.hooksPath="):
                i += 2
                continue
            if args[i] not in self.GLOBAL_OK:
                odd = True
                i += 2 if args[i] in ("-c", "--git-dir", "--work-tree", "--namespace", "--config-env") else 1
                continue
            i += 1
        if i >= len(args):
            return None
        sub, rest, flags = args[i], args[i + 1:], self.gate.short_flags(args[i + 1:])
        plain_env = not any(a.startswith("GIT_") for a in self.assigns)
        reads = {"log", "show", "diff", "status", "rev-parse", "ls-files", "blame", "grep", "add", "commit", "rev-list"}
        if (odd or not plain_env) and sub not in reads:
            return "rewrite", f"drop the global git options and GIT_* values: `git {' '.join(args[i:])}`"[:400]
        if sub not in self.KNOWN_SUBS:
            return "rewrite", f"`{sub}` is an alias or a git command the gate does not know: write out the full git command"
        if sub == "push":
            return self.review_push(rest, i == 0)
        if sub == "remote" and not (self.gate.remote_read(rest) or rest[0] in ("update", "prune")):
            return "irreversible", "it changes where git sends the work, which the production check relies on"
        if sub == "config" and not self.gate.config_read(rest):
            words = [a for a in rest if a != "--local"]
            safe = len(words) == 2 and self.SAFE_CONFIG.fullmatch(words[0])
            return None if safe else ("irreversible", "it changes git settings the production check relies on")
        if sub == "reflog" and rest[:1] in (["expire"], ["delete"]):
            return "irreversible", "it deletes the only way back to lost commits"
        if self.discards(sub, rest, flags):
            if not self.alone():
                return self.not_alone()
            return self.review_discard(sub, rest, flags, repo)
        return None

    def discards(self, sub, rest, flags):
        """True for a local command that can throw work away."""
        force = "--force" in rest or "f" in flags
        return ((sub == "reset" and "--hard" in rest) or (sub == "clean" and force)
                or (sub == "branch" and ("D" in flags or (("--delete" in rest or "d" in flags) and force)))
                or (sub == "stash" and rest[:1] in (["drop"], ["clear"]))
                or (sub == "worktree" and rest[:1] == ["remove"])
                or (sub in ("checkout", "switch") and (force or "--discard-changes" in rest))
                or (sub in ("checkout", "restore") and bool(self.gate.WHOLE_TREE & set(rest))
                    and not (("--staged" in rest or "S" in flags) and not ("--worktree" in rest or "W" in flags))))

    def review_discard(self, sub, rest, flags, repo):
        if sub == "stash":
            return None if self.git("stash", "list", repo=repo) == "" else ("save", "a stash is work that is not pushed")
        if sub == "clean":
            left = self.git("clean", "-n", "-d", *(["-x"] if flags & {"x", "X"} else []), repo=repo)
            return None if left == "" else ("save", "it deletes files git does not have")
        if sub == "branch":
            names = [a for a in rest if not a.startswith("-")]
            if any(self.gate.PROTECTED_BRANCH.fullmatch(n) or self.listed_prod("branch", n) for n in names):
                return "irreversible", "it deletes a shared branch"
            heads = [self.git("rev-parse", "--verify", "--quiet", f"refs/heads/{n}", repo=repo) for n in names]
            lost = [n for n, head in zip(names, heads) if head and not self.pushed(head.strip(), repo)]
            return ("save", f"the branch `{lost[0]}` holds commits that are not on GitHub") if lost else None
        if sub == "worktree":
            paths = [a for a in rest[1:] if not a.startswith("-")]
            tree = os.path.join(repo, paths[0]) if len(paths) == 1 else ""
            if not os.path.isdir(tree):
                return None  # git refuses it
            return self.unsaved(tree)
        if sub == "reset" and [a for a in rest if not a.startswith("-") and a != "HEAD"]:
            return self.unsaved(repo)  # another commit: this one and files in its way could be lost
        return None if self.git("status", "--porcelain", "--untracked-files=no", repo=repo) == "" \
            else ("save", "it discards changes that are not committed")

    def unsaved(self, tree):
        """Why the checkout at tree holds work that is nowhere else, or None."""
        if self.git("status", "--porcelain", repo=tree) != "":
            return "save", "the checkout has changes that are not committed (or git cannot read it)"
        head = (self.git("rev-parse", "HEAD", repo=tree) or "").strip()
        return None if head and self.pushed(head, tree) else ("save", "its commits are not on GitHub")

    def pushed(self, sha, repo):
        """True when sha is in a remote-tracking branch, or GitHub has the commit (a squash-merged branch that was
        deleted there stays readable through its PR)."""
        if (self.git("for-each-ref", "--count=1", "--contains", sha, "refs/remotes", repo=repo) or "").strip():
            return True
        slug = self.gate.git_origin(repo)
        if not slug or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            return False
        try:
            done = subprocess.run(["gh", "api", f"repos/{slug}/commits/{sha}", "--jq", ".sha"], capture_output=True, text=True,
                                  timeout=GIT_SECONDS, env={**os.environ, "GH_PROMPT_DISABLED": "1"})
        except (OSError, subprocess.SubprocessError):
            return False
        return done.returncode == 0 and done.stdout.strip() == sha

    def default_branch(self):
        return (self.git("symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "").strip().removeprefix("origin/")

    def review_push(self, rest, plain):
        gate, cwd = self.gate, self.cwd
        if "--dry-run" in rest or "n" in gate.short_flags(rest):
            return None
        specs = gate.positionals(rest, {"-o", "--push-option", "--receive-pack", "--exec", "--repo"})
        remote, specs = (specs[0], specs[1:]) if specs else ("", [])
        force = "--force" in rest or "f" in gate.short_flags(rest) or any(s.startswith("+") for s in specs)
        lease = any(a.startswith("--force-with-lease") for a in rest)
        delete = "--delete" in rest or "d" in gate.short_flags(rest) or any(s.startswith(":") for s in specs)
        pairs = [(s.lstrip("+").partition(":")[0], (s.lstrip("+").partition(":")[2] or s.lstrip("+")).removeprefix(
            "refs/heads/").removeprefix("heads/")) for s in specs]
        default = self.default_branch()
        targets = [dst for _, dst in pairs]
        if (force or lease or "--mirror" in rest) and any(t in ("main", "master", default) for t in targets):
            return "never", "it force-pushes the main branch. Push a new commit or a revert instead"
        here = (self.git("branch", "--show-current") or "").strip() or "<branch>"
        if any(a.startswith(("--receive-pack", "--exec", "--repo")) for a in rest) or {"--all", "--mirror", "--branches"} & set(rest):
            return "rewrite", f"push one named branch: `git push -u origin {here}`"
        if not remote or (not specs and "--tags" not in rest) or any(t in ("HEAD", "@") for t in targets) \
                or any(re.search(r"[$`*?\[{~^]", s) for s in specs):
            return "rewrite", f"name the remote and the branch: `git push -u origin {here}`"
        if remote != "origin" and not self.trusted_remote(remote):
            return "irreversible", "it pushes to a repository outside this project's owner"
        if delete:
            return self.review_push_delete(rest, targets, plain)
        tags = [s for s, d in pairs if gate.tag_ref(s, cwd) or d.startswith("refs/tags/")]
        if "--tags" in rest or tags:
            return self.review_push_tags(rest, pairs, tags, force or lease, plain)
        if any(self.listed_prod("branch", t) for t in targets):
            return "production", "the project facts list that branch as production"
        shared = [t for t in targets if t == default or gate.PROTECTED_BRANCH.fullmatch(t)]
        if not shared:
            if force:
                return "rewrite", f"use --force-with-lease, which keeps other people's commits: `git push --force-with-lease " \
                                  f"{remote} {targets[0]}`"
            return None if gate.task_branch_push(rest, cwd) else (
                "rewrite", f"push plain branch names: `git push -u origin {here}`")
        if force or lease:
            return "irreversible", "it rewrites the history of a shared branch"
        if remote != "origin":
            return "production", "a shared branch on another remote than origin cannot be proven non-prod"
        blocked = self.subagent_block()
        if blocked:
            return blocked
        bad = next((d for s, d in pairs if not gate.branch_name_ok(d) or not (s == "HEAD" or gate.branch_source(s, cwd))), None)
        if bad:
            return "rewrite", f"push plain branch names: `git push origin {here}`"
        return self.proof(approvals.prove_shared_push, pairs, cwd, self.env)

    def trusted_remote(self, remote):
        urls = (self.git("remote", "get-url", "--push", "--all", remote) or "").splitlines()
        return bool(urls) and all(self.gate.push_url_trusted(url, self.cwd) for url in urls)

    def review_push_delete(self, rest, targets, plain):
        names = self.gate.deleted_branches("push", rest)
        if not names or any(self.gate.is_tag(n, self.cwd) for n in names):
            return "irreversible", "it deletes a tag or another ref on GitHub"
        if any(self.gate.PROTECTED_BRANCH.fullmatch(n) or n == self.default_branch() or self.listed_prod("branch", n)
               for n in targets):
            return "irreversible", "it deletes a shared branch"
        return self.proof(approvals.prove_branches_non_prod, names, self.cwd, self.env, self.lead_payload(), None, True)

    def review_push_tags(self, rest, pairs, tags, force, plain):
        if force:
            return "irreversible", "it moves a tag that others may already use"
        for source, target in pairs:  # `tag:branch` updates that branch
            name = target.removeprefix("refs/tags/")
            if source in tags and target != source and not target.startswith("refs/tags/") and (
                    self.gate.PROTECTED_BRANCH.fullmatch(name) or self.listed_prod("branch", name)):
                return "production", "it pushes a tag onto a shared or production branch"
        if not self.alone():
            return self.not_alone()
        names = [d.removeprefix("refs/tags/").removeprefix("tags/") for _, d in pairs]
        if "--tags" in rest:
            names += (self.git("tag", "--list") or "").split()
        held = self.review_tag_deploy(names, names[:1])
        if held:
            return held
        if self.gate.tag_push(rest, self.cwd, self.cwd, {**self.state, "payload": self.lead_payload()}, plain):
            return None
        return "rewrite", "push tags by plain name to origin: `git push origin <tag>`"

    TRIGGER_WORD = re.compile(r"\b(?:tags|release|create|registry_package)\b")
    TAG_CONDITION = re.compile(r"refs/tags|ref_type")

    def review_tag_deploy(self, names, refs):
        """Tags and releases go unless they deploy to production: a Prod `tag:` entry names one, or a workflow runs on tags
        or releases and the owner did not list the tag under Non-prod targets."""
        if any(self.listed_prod("tag", n) for n in names):
            return "production", "the project facts list that tag as a production release"
        read, triggered = False, None
        for ref in dict.fromkeys([*refs, "HEAD", "refs/remotes/origin/HEAD"]):
            files = self.git("ls-tree", "-r", "--full-tree", "--name-only", ref, "--", ".github/workflows")
            read = read or files is not None
            for path in (files or "").splitlines():
                text = self.git("show", f"{ref}:{path}") or "on:\n  tags:"
                block = re.search(r"^[\"']?on[\"']?[ \t]*:.*(?:\n(?:[ \t#-].*|))*", text, re.M)
                if self.TRIGGER_WORD.search(block.group(0) if block else "tags") or self.TAG_CONDITION.search(text):
                    triggered = path
        if read and not triggered:
            return None
        why = f"the workflow `{triggered}` may deploy on a tag or release" if triggered else "the workflows cannot be read"
        local = all(any(k == "tag" for k, _ in f.nonprod) for f in self.state["no_wait"])
        if local and names and self.alone():
            verdict, _ = approvals.judge(self.prove_tags, names)
            if verdict == "non-prod":
                return None
        return "production", f"{why}. The owner lists `tag:<pattern>` under Non-prod targets when it does not"

    def prove_tags(self, names):
        facts = approvals.no_wait_proof(self.cwd, self.env, approvals.Deadline(approvals.DEADLINE_SECONDS))[-1]
        if not all(approvals.is_non_prod(f, "tag", n) for f in facts for n in names):
            raise approvals.Prod("a tag is not listed as non-prod")

    # -- gh

    GH_GO = {
        "pr": {"list", "ls", "view", "status", "diff", "checks", "checkout", "co", "create", "comment", "ready", "close", "reopen",
               "edit", "review", "lock", "unlock", "revert"},
        "issue": {"list", "ls", "view", "status", "create", "edit", "comment", "close", "reopen", "develop", "pin", "unpin",
                  "lock", "unlock"},
        "label": {"list", "ls", "create", "edit", "clone"},
        "run": {"list", "ls", "view", "watch", "download", "cancel"}, "workflow": {"list", "ls", "view"},
        "release": {"list", "ls", "view", "download", "create", "edit", "upload", "verify", "verify-asset"},
        "repo": {"list", "ls", "view", "clone", "gitignore", "license", "read-dir", "read-file"},
        "variable": {"list", "ls", "get"}, "secret": {"list", "ls"}, "cache": {"list", "ls", "delete"},
        "gist": {"list", "ls", "view", "clone"}, "ruleset": {"list", "ls", "view", "check"},
        "config": {"get", "list", "ls", "clear-cache"}, "auth": {"status"}, "extension": {"list", "ls", "search", "browse"},
        "ext": {"list", "ls", "search", "browse"}, "alias": {"list", "ls"}, "attestation": {"verify", "download", "trusted-root"},
        "ssh-key": {"list", "ls"}, "gpg-key": {"list", "ls"}, "org": {"list", "ls"}, "codespace": {"list", "ls", "view", "logs"},
        "agent-task": {"list", "ls", "view"},
    }
    GH_FREE = {"search", "browse", "status", "help", "version", "completion", "licenses", "accessibility"}
    PROJECT_HELD = {"delete", "field-delete", "item-delete"}
    PRODUCTION_VERBS = {("workflow", "enable"), ("workflow", "disable"), ("repo", "sync")}

    def review_gh(self):
        gate, args, cwd = self.gate, self.args, self.cwd
        env = gate.effective_env(self.assigns, self.state.get("exported"))
        if gate.lead_flag(args) or any(a.startswith("--delete-last") for a in args):
            return "rewrite", "put the subcommand first and the flags after it: `gh <group> <verb> ... -R <owner>/<repo>`"
        pos = gate.positionals(args, {"-R", "--repo"})
        group, verb = (pos + ["", ""])[:2]
        if not group or group in self.GH_FREE:
            return None
        if group == "api":
            return self.review_api(args[args.index("api") + 1:], env)
        if group not in gate.GH_BUILTIN:
            return "rewrite", f"`gh {group}` is an alias or an extension: write out the gh command it stands for"
        if group == "auth":
            if verb == "token" or (verb == "status" and ("--show-token" in args or "t" in gate.short_flags(args))):
                return "never", SECRET_HINT.format(what="a sign-in token")
            return None if verb in ("status", "") else ("irreversible", "it changes the GitHub sign-in")
        foreign = gate.gh_repo_rule(args, pos, env, cwd)
        if foreign:
            return "irreversible", "it writes to a repository or account outside this project's owner"
        special = {
            ("pr", "merge"): self.judged, ("pr", "update-branch"): self.judged, ("run", "rerun"): self.judged,
            ("workflow", "run"): lambda: self.judged(deploy=True), ("variable", "set"): self.review_variable,
        }.get((group, verb))
        if special:
            return special()
        if (group, verb) in (("release", "create"), ("release", "edit")):
            tag = pos[2:3]
            return self.review_tag_deploy(tag, tag) if tag else ("rewrite", "name the tag: `gh release create <tag>`")
        if group == "release" and verb == "upload" and "--clobber" in args:
            return "irreversible", "--clobber replaces a published file"
        if group == "pr":
            held = self.review_pr(verb, args)
            if held:
                return held
        if group == "project":
            shows = any(a.startswith("--visibility") for a in args)
            return ("irreversible", "it deletes board data or changes who can see the board") \
                if verb in self.PROJECT_HELD or shows else None
        if (group, verb) in self.PRODUCTION_VERBS:
            return "production", "it changes what runs in or reaches production"
        if verb and verb not in self.GH_GO.get(group, ()):
            return "irreversible", "it changes credentials, permissions, settings or spending, or deletes something for good"
        return None

    def review_pr(self, verb, args):
        flags = self.gate.short_flags(args)
        if verb == "close" and ("d" in flags or any(a.startswith("--delete-branch") for a in args)):
            return self.judged()
        if verb == "create" and not self.gate.pr_create_head(args):
            here = (self.git("branch", "--show-current") or "").strip() or "<branch>"
            return "rewrite", f"push the branch, then name it: `gh pr create --head {here} --title ... --body-file ...`"
        if verb == "edit":
            bases = self.gate.option_values(args, ("--base", "-B"))
            if bases or "B" in flags:
                return self.proof(approvals.prove_branches_non_prod, bases or ["?"], self.cwd, self.env, self.lead_payload())
        return None

    def review_variable(self):
        envs = self.gate.option_values(self.args, ("--env", "-e"))
        if self.gate.option_values(self.args, ("--org", "-o")) or "-u" in self.args or "--user" in self.args:
            return "irreversible", "it changes a setting outside this repository"
        if len(envs) != 1 or not envs[0]:
            return "production", "a repository variable also reaches production. Set it on a dev environment instead: " \
                                 "`gh variable set NAME --env <dev environment> --body <value>`"
        return self.proof(approvals.prove_target, "env", envs[0], self.cwd, self.env, deploy=True)

    API_REVIEW = re.compile(r"repos/[^/]+/[^/]+/pulls/\d+/(?:comments(?:/\d+/replies)?|reviews(?:/\d+/events)?|requested_reviewers)")
    API_CANCEL = re.compile(r"repos/[^/]+/[^/]+/actions/runs/\d+/(?:force-)?cancel")
    API_REWRITES = (
        (re.compile(r"/pulls/\d+/merge$|/merges$|/pulls/\d+/update-branch$"), "gh pr merge <number> --squash --match-head-commit <sha>"),
        (re.compile(r"/pulls(?:/\d+)?$"), "gh pr create --head <branch> ... or gh pr edit <number> ..."),
        (re.compile(r"/actions/workflows/[^/]+/dispatches$"), "gh workflow run <file> --ref <branch> -R <owner>/<repo>"),
        (re.compile(r"/actions/(?:runs|jobs)/\d+/rerun"), "gh run rerun <id> --failed -R <owner>/<repo>"),
        (re.compile(r"/git/(?:refs|commits|trees|blobs|tags)|/contents/"), "git commit, then git push -u origin <branch>"),
        (re.compile(r"/releases$"), "gh release create <tag>"),
    )
    API_OUTSIDE = re.compile(r"/(?:keys|hooks|collaborators|invitations|transfer|teams|forks|generate|secrets)(?:/|$)"
                             r"|^(?:orgs|user|users|gists|teams|enterprises)(?:/|$)")
    MORE_MUTATIONS = {"resolveReviewThread", "unresolveReviewThread", "markPullRequestReadyForReview",
                      "convertPullRequestToDraft"}

    def review_api(self, rest, env):
        gate, cwd = self.gate, self.cwd
        state = {**self.state, "payload": self.lead_payload()}
        call = gate.gh_api_call(rest)
        if call is None:
            return "rewrite", "use plain gh api flags: `gh api -X <METHOD> repos/<owner>/<repo>/... -f key=value`"
        if gate.gh_api_rule(rest, env, cwd, state) is None:
            return None
        flags, endpoint = call
        methods = [v for n, v in flags if n == "--method"]
        method = (methods[-1] if methods else "POST").upper()
        path = re.sub(r"^https?://api\.github\.com", "", re.split(r"[?#]", endpoint, maxsplit=1)[0], flags=re.I).lstrip("/")
        if path.lower() == "graphql":
            return None if self.review_mutation(rest) else (
                "rewrite", "the gate cannot tell which repository a GraphQL mutation reaches: use the gh command for it "
                           "(`gh pr`, `gh issue`, `gh project`, ...)")
        if "method" in endpoint.partition("?")[2].lower() or any(n == "--header" and "method" in v.lower() for n, v in flags):
            return "rewrite", "name the method with -X, not with an override header or parameter"
        if gate.gh_api_repo_rule(endpoint, method, env, cwd, "".join(v for n, v in flags if n == "--hostname")):
            return "irreversible", "it writes to a repository outside this project, or one the gate cannot read from the path"
        if method == "POST" and (self.API_REVIEW.fullmatch(path) or self.API_CANCEL.fullmatch(path)):
            return None
        if method == "DELETE" or self.API_OUTSIDE.search(path):
            return "irreversible", "it deletes something on GitHub or changes who and what can reach the repository"
        for pattern, form in self.API_REWRITES:
            if pattern.search(path):
                return "rewrite", f"use the form the gate can check: `{form}`"
        return "production", "it changes repository settings through the API"

    def review_mutation(self, rest):
        """True when every mutation in a GraphQL call is allowed under no-wait."""
        gate, dynamic = self.gate, self.state.get("dynamic") or set()
        if any(gate.GRAPHQL_UNREADABLE.search(a) or a in dynamic for a in rest):
            return False
        for text in (a for a in rest if gate.GRAPHQL_MUTATION.search(a) and "{" in a):
            fields = gate.mutation_fields(text)
            if any(t in text for t in gate.GRAPHQL_UNPARSED) or not fields \
                    or not set(fields) <= gate.GRAPHQL_ALLOWED | self.MORE_MUTATIONS:
                return False
        return True

    # -- files

    def review_rm(self):
        if self.gate.rm_rule(self.args, self.cwd) is None:
            return None
        if re.search(r"\b(?:cd|pushd|popd)\b", self.state.get("text", "")):
            return "rewrite", "give rm absolute paths, with no cd before it"
        targets = [a for a in self.args if a == "-" or not a.startswith("-")]
        for target in targets:
            if re.search(r"[$`*?\[{]", target):
                return "rewrite", "name each folder literally, with no variable or wildcard: `rm -rf <abs path>`"
            held = None if self.gate.under_tmp(target, self.cwd) else self.review_removal(target)
            if held:
                return held
        return None

    def review_removal(self, target):
        real = os.path.realpath(os.path.join(self.cwd, os.path.expanduser(target)))
        if not os.path.lexists(real):
            return None
        parent = os.path.dirname(real)
        top = os.path.realpath((self.git("rev-parse", "--show-toplevel", repo=parent) or "").strip() or os.sep)
        roots = [os.path.realpath(r) for r in self.state["roots"]]
        if top == os.sep or not real.startswith(top + os.sep) or ".git" in Path(real).parts \
                or not any(real.startswith(r + os.sep) for r in roots):
            return "save", "it deletes a repository or files outside the project, which git cannot bring back"
        listed = self.git("status", "--porcelain", "-z", "--ignored=matching", "--untracked-files=all", "--", real, repo=top)
        if listed is None:
            return "save", "git cannot say what it would delete"
        for entry in filter(None, listed.split("\0")):
            parts = Path(entry[3:]).parts
            if not (entry.startswith("!!") and set(parts) & REGENERATED):
                return "save", f"`{entry[3:]}` is not in git"
        tracked = self.git("ls-files", "--", real, repo=top)
        head = (self.git("rev-parse", "HEAD", repo=top) or "").strip()
        return None if tracked == "" or (head and self.pushed(head, top)) else ("save", "its commits are not on GitHub")

    # -- cloud, data and network

    def review_docker(self):
        why = self.legacy()
        if why == self.gate.LOCAL:
            return "irreversible", "it deletes stored data with no backup. Leave the volumes: drop -v and --volumes"
        if why:
            return self.listed_command("it pushes an image to a registry a deploy may read")
        env = self.gate.effective_env(self.assigns)
        hosts = self.gate.option_values(self.args, ("-H", "--host")) + [env.get("DOCKER_HOST", "")]
        remote = any(h and not h.startswith("unix://") for h in hosts) or env.get("DOCKER_CONTEXT") \
            or self.gate.option_values(self.args, ("--context",))
        pos = [p for p in self.gate.positionals(self.args, self.gate.DOCKER_ARGS) if p != "compose"]
        if remote and pos[:1] and not DOCKER_READS & set(pos[:2]) and pos[0] not in ("exec", "context"):
            return "production", "it changes containers on another machine"
        return None

    def review_terraform(self):
        pos = self.gate.positionals(self.args[2:] if self.args[:1] == ["-chdir"] else self.args)
        if not pos or pos[0] in TF_READS or pos[1:2] and pos[1] in TF_SUB_READS.get(pos[0], ()):
            return None
        if pos[0] == "apply":
            return self.judged(deploy=True)
        return "production", f"`{self.name} {pos[0]}` changes or deletes real infrastructure or its state"

    def review_kubectl(self):
        if self.gate.positionals(self.args, self.gate.KUBE_ARGS)[:1] == ["exec"] and "--" in self.args:
            return None  # gate.py scans the command after `--` as one that runs on another machine
        return self.review_cloud()

    def review_cloud(self):
        if cloud_read(self.name, self.args, self.gate) and not self.legacy():
            return None
        return self.listed_command(f"the gate cannot prove that this `{self.name}` command stays off production")

    def review_database(self):
        why = self.gate.rule(self.name, self.args, self.cwd, self.assigns, self.state)
        if why == self.gate.LOCAL:
            return "irreversible", "it drops a database with no backup. Make a new one under another name"
        return ("production", "it may change data on a server the gate counts as production. A read (one SELECT with -c) "
                              "goes") if why else None

    def review_http(self):
        if not curl_write(self.name, self.args):
            return None
        hosts = url_hosts(self.args)
        remote = [h for h in hosts if not (self.gate.is_local_host(h) or h in LOCAL_HOSTS)]
        if not remote:
            return None
        if GITHUB_HOSTS & set(remote):
            return "rewrite", "use gh for GitHub, so the gate can check the target: `gh pr`, `gh issue`, `gh api ...`"
        if "?" in remote:
            return "rewrite", "write the URL out literally, with its scheme and host"
        if any(self.listed_prod("host", h) for h in remote):
            return "production", "the project facts list that host as production"
        listed = all(any(k == "host" and fnmatch.fnmatchcase(h, v) for f in self.state["no_wait"] for k, v in f.nonprod)
                     for h in remote)
        if listed and len(set(remote)) == 1:
            verdict, reason = approvals.judge(approvals.prove_target, "host", remote[0], self.cwd, self.env)
            return None if verdict == "non-prod" else ("production", reason)
        return "irreversible", "it sends data to a service outside the project. The owner lists a dev service as " \
                               "`host:<name>` under Non-prod targets"

    def review_script(self):
        """A task runner or a script whose name or words say deploy: held unless a dev word is there and no prod word."""
        words = approvals.script_words(self.words)
        if not words:
            return None
        name = os.path.basename(words[0])
        script = "/" in words[0] and not words[0].startswith(("/usr/", "/bin/", "/opt/")) or words is not self.words \
            or re.search(r"\.(?:sh|bash|zsh|py|js|ts|rb)$", name)
        if self.gate.PYTHON.fullmatch(name) or name in ("node", "ruby", "deno", "tsx", "ts-node"):
            rest = [a for a in words[1:] if not a.startswith("-")]
            if not rest or not re.search(r"\.\w{2,3}$", rest[0]):
                return None
            words, name, script = rest, os.path.basename(rest[0]), True
        if not script and name not in RUNNERS:
            return None
        target = name if script else next((w for w in words[1:] if DEPLOY_WORD.search(w)), "")
        text = " ".join([name, *words[1:]])
        if not DEPLOY_WORD.search(target) or (DEV_WORD.search(text) and not PROD_WORD.search(text)):
            return None
        return self.listed_command("its name says it deploys, and nothing says it is a dev target")


def review(gate, name, args, words, assigns, cwd, state):
    return Review(gate, name, args, words, assigns, cwd, state).run()


# ---- MCP tools: the ways around the Bash gate ----------------------------------------------------------------------------

MCP_OWN = re.compile(r"mcp__(?:claude|ccd|cowork|ide|remote-devices)", re.I)  # Claude's own session tools
MCP_GITHUB_HELD = {"merge", "push", "contents", "file", "files", "workflow", "run", "trigger", "rerun", "repository", "fork",
                   "secret", "release", "auto", "delete"}
MCP_READ = {"get", "list", "search", "read", "fetch", "find", "describe", "view", "query", "download"}
MCP_PRODUCTION = {"deploy", "promote", "rollback", "migration", "migrate", "sql", "restore", "pause", "apply", "publish"}
MCP_OUTSIDE = {"send", "reply", "forward", "delete", "trash", "share", "invite", "pay", "charge", "refund", "transfer",
               "purchase", "post", "remove"}


def name_words(text):
    return {w.lower() for w in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", text)}


def review_mcp(gate, tool, tool_input, cwd):
    """(class, text) for an MCP tool that would do what the Bash gate holds, else None."""
    if MCP_OWN.match(tool):
        return None
    _, _, rest = tool.partition("mcp__")
    server, _, action = rest.rpartition("__")
    words = name_words(action)
    first = (re.findall(r"[A-Za-z]+?(?=[A-Z_-]|$)", action) or [""])[0].lower()
    if first in MCP_READ or action.endswith(("_read", "_list", "_get")):
        return None
    if "github" in server.lower():
        owner = tool_input.get("owner")
        if isinstance(owner, str) and gate.other_owner(owner, cwd):
            return "irreversible", "it writes to a repository outside this project's owner"
        if words & MCP_GITHUB_HELD or (action == "update_pull_request" and tool_input.get("base")):
            return "rewrite", "use git or gh in a Bash call, so the gate can check the target"
        return None
    if words & MCP_PRODUCTION:
        query = tool_input.get("query")
        if "sql" in words and isinstance(query, str) and gate.sql_read_only(query):
            return None
        return "production", "it can change a live service"
    if words & MCP_OUTSIDE:
        return "irreversible", "it sends a message, shares or deletes something outside the project"
    return None


# ---- the answer --------------------------------------------------------------------------------------------------------

UNPARSED_HINT = ("the gate cannot read this form. Write one plain command per Bash call: literal values instead of $VAR, "
                 "$(...), wildcards, loops, xargs or pipes into a shell; put long text in a file with the Write tool and pass "
                 "it with --body-file")


def from_ask(gate, why, command):
    """(class, text) for a finding of the shared scan, which names its reason with one of gate.py's constants."""
    if why == gate.PROD_COMMAND:
        return "production", "the project facts list this command as production"
    if why == gate.PIPED_SHELL:
        return "rewrite", "a piped script cannot be checked: save it to a file, read it, then run the commands you need"
    if why == gate.UNPARSED:
        try:
            from shell_shape import corrected  # imported here: only a held command needs it
            fixed = corrected(command)
        except Exception:
            fixed = None
        return "rewrite", f"run instead, one call each: {fixed}"[:600] if fixed else UNPARSED_HINT
    return "production", why


def scrubbed(text):
    """The command with secret-looking values hidden: the inbox and the log are plain files."""
    for pattern in (TOKEN, JWT, GOOGLE_API_KEY, KEY_ASSIGNMENT, PASSWORD_PAIR):
        text = pattern.sub("[hidden]", text)
    text = re.sub(r"(://[^/\s:@]*:)[^@\s/]+@", r"\1[hidden]@", text)
    text = re.sub(r"(?i)(\bauthorization:\s*)[^'\"]+", r"\1[hidden]", text)
    text = re.sub(r"(?i)(--?(?:password|passwd|token|secret|api-?key|auth)[= ])\S+", r"\1[hidden]", text)
    text = re.sub(r"(\b[A-Z_]*(?:TOKEN|SECRET|PASSWORD|KEY)[A-Z_]*=)\S+", r"\1[hidden]", text)
    return re.sub(r"(\bsecret set\b.*?(?:--body|-b)[= ]?)(?:'[^']*'|\"[^\"]*\"|\S+)", r"\1[hidden]", text)


def link_for(gate, command, cwd):
    """The GitHub page where the owner can act on this command."""
    slug = gate.git_origin(cwd) or next(iter(gate.origin_slugs(cwd)), "")
    if not slug:
        return ""
    base = f"https://github.com/{slug}"
    pull = re.search(r"\bgh\b.*\bpr\s+\w[\w-]*\s+(?:https://github\.com/[\w./-]+/pull/)?(\d+)", command)
    workflow = re.search(r"\bgh\b.*\bworkflow\s+run\s+([\w.-]+)", command)
    return f"{base}/pull/{pull[1]}" if pull else f"{base}/actions/workflows/{workflow[1]}" if workflow else base


def record(gate, kind, command, why, cwd, roots, session):
    """Best effort: a production command goes to the owner inbox, an irreversible one to the skipped list."""
    script = Path(__file__).resolve().parents[1] / "scripts" / "owner-inbox"
    verb, tag = ("add", "[prod]") if kind == "production" else ("skip", "[skipped]")
    argv = [sys.executable, str(script), verb, "--project", str(roots[0]), "--tag", tag,
            f"--text={scrubbed(command)[:2000]}", f"--why={why}", f"--link={link_for(gate, command, cwd)}",
            f"--session={session}"]
    try:
        return subprocess.run(argv, capture_output=True, timeout=INBOX_SECONDS, check=False).returncode == 0
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def answer(gate, held, command, cwd, roots, session):
    """The deny reason for [(class, what, text)], strongest class first; files the owner's items."""
    held = sorted(dict.fromkeys(held), key=lambda h: HELD.index(h[0]))
    kind = held[0][0]
    filed = record(gate, kind, command, held[0][2], cwd, roots, session) if kind in ("production", "irreversible") else True
    lines = "; ".join(f"`{scrubbed(what)[:120]}`: {text}" for _, what, text in held if _ == kind)
    tail = TAIL[kind]
    if not filed:
        tail += " Filing it failed: write the exact command into status.md yourself."
    return f"Software Factory gate (Approvals: no-wait) [{kind}] {lines}. {tail}"
