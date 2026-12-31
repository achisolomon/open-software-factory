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
import glob
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from urllib.parse import urlsplit

import approvals
import gh_rest
from retro_scrub import GOOGLE_API_KEY, TOKEN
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
CLOUD_TAIL = " In this cloud session GitHub refuses `gh pr`, `gh issue`, `gh label`, `gh project` and `gh repo view`: use " \
             "`gh api repos/<owner>/<repo>/...` (handoff contract, rule 9.18)."

# ---- secrets -----------------------------------------------------------------------------------------------------

READERS = {"cat", "bat", "column", "less", "more", "head", "tail", "nl", "tac", "grep", "egrep", "fgrep", "rg", "awk", "gawk", "sed",
           "cut", "sort", "uniq", "base64", "xxd", "od", "hexdump", "strings", "jq", "yq", "diff", "paste", "fold", "rev"}
SECRET_FILE = re.compile(
    r"(?:^|[/:@=,])(?:[\w*-]*\.env\*?(?:\.(?!(?:example|sample|template|dist|defaults)$)[\w.*-]+)?|\.envrc|\.netrc|\.pypirc|\.pgpass"
    r"|\.git-credentials|id_(?:rsa|dsa|ecdsa|ed25519)|(?!(?:[\w.-]*[_.-])?(?:ca|cert|public|pub|chain|fullchain)\.)[\w.-]+\.pem"
    r"|[\w.-]+\.(?:p12|pfx|keystore|jks)|[\w.-]*private[\w.-]*\.key"
    r"|\.aws/credentials|\.docker/config\.json|\.config/gh/hosts\.yml|\.kube/config|credentials(?:\.json)?"
    r"|application_default_credentials\.json|service[-_]?account[\w.-]*\.json|proc/[^/]+/environ)$", re.I)
SECRET_NAME = re.compile(r"\$\{?!?\w*(?:TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|PRIVATE_KEY|CREDENTIAL)S?"
                         r"(?!_?(?:COUNT|LIMIT|TYPE|ID|NAME|USAGE|PATH|FILE|URL)S?\b)\w*", re.I)
SECRET_VERB = re.compile(r"(?!list-|describe-)[\w-]*(?:secret|password|token|credential|authorization)[\w-]*")
SECRET_CALLS = {  # program -> word runs that print a secret value
    "gcloud": (("secrets", "versions", "access"), ("auth", "print-access-token"), ("auth", "print-identity-token"),
               ("auth", "application-default", "print-access-token")),
    "aws": (("sts", "assume-role"),),
    "az": (("keyvault", "secret", "show"), ("account", "get-access-token")),
    "firebase": (("functions:secrets:access",),),
    "vault": (("read",), ("kv", "get")), "op": (("read",), ("item", "get")), "doppler": (("secrets",),),
    "security": (("find-generic-password",), ("find-internet-password",)), "heroku": (("config",), ("config:get",)),
    "pass": (("show",),),
}


def has_run(words, run):
    return any(tuple(words[i:i + len(run)]) == run for i in range(len(words) - len(run) + 1))


def prints_secret(name, args, gate, strings=(), piped_text=""):
    """What this command would print or send, or None. Common forms only: it is a guard, not a leak scanner."""
    words = [a for a in args if not a.startswith("-")]
    flagged = [a for a in args if a.startswith("-")]
    files = flagged + (words[1:] if name in ("jq", "yq", "grep", "egrep", "fgrep", "rg", "sed", "awk", "gawk")
                       and not set(args) & {"-e", "-f"} and len(words) > 1 else words)
    held_file = next((a for a in files if SECRET_FILE.search(a) and not a.endswith((".example", ".sample", ".template"))), None)
    names_only = name in ("grep", "egrep", "fgrep", "rg") and any(
        re.fullmatch(r"-[cqlEFiwvn]*[cql][cqlEFiwvn]*|--count|--quiet|--files-with-matches", a) for a in args)
    in_place = name in ("sed", "gsed") and gate.in_place_flag(args, "iI", "efl", "--in-place")
    if name in READERS and not names_only and not in_place and (held_file or any(SECRET_NAME.search(t) or SECRET_FILE.search(t)
                                                                for t in strings)):
        return "a file or variable that holds secrets"
    if held_file and (name in ("gh", "curl", "wget", "http", "xh", "mail") or (name == "git" and set(args[:4]) & {
            "show", "diff", "grep", "blame", "cat-file", "log"})):
        return "a file that holds secrets"
    if name in ("cat", "xargs") and any(SECRET_FILE.search(w.strip("'\"")) for w in piped_text.split()):
        return "a file that holds secrets"
    if name in ("echo", "printf") and any(SECRET_NAME.search(a) for a in args):
        return "a secret variable"
    if name == "printenv" or (name in ("export", "declare", "typeset") and args in ([], ["-p"], ["-x"], ["-px"])) \
            or (name == "set" and not args) or (name in ("jq", "yq") and any(re.search(r"\$ENV\b|(?<![.\w-])env\b", a) for a in words[:1])):
        return "every environment variable"
    pos = gate.positionals(args)
    if any(has_run(pos, run) for run in SECRET_CALLS.get(name, ())):
        return "a secret value"
    if name == "aws" and ("--with-decryption" in args or any(SECRET_VERB.fullmatch(p) for p in pos[1:3])):
        return "a secret value"
    if name in ("kubectl", "oc") and any(a.startswith("--raw") for a in args):
        return "a cluster sign-in"
    if name in ("kubectl", "oc") and any(a.startswith(("-o", "--output", "--template")) for a in args) and any(
            re.search(r"(?:^|,)secrets?(?:[./,]|$)", p) for p in pos):
        return "a secret value"
    return None


SECRET_HINT = ("prints or sends {what}. Check that a name is set with `grep -c '^NAME=' <file>` or `compgen -e`, and let the program "
               "that needs the value read it itself")

# ---- cloud tools: the listed reads and local commands go, everything else needs a proof ---------------------------------

def commands(text):
    return [tuple(line.split()) for line in text.replace("|", "\n").splitlines() if line.strip()]


KUBE_READS = """get|describe|logs|top|explain|diff|version|wait|port-forward|kustomize|cluster-info|api-resources|api-versions
    events|completion|config view|config get-contexts|config current-context|config get-clusters|auth can-i|auth whoami
    rollout status|rollout history|help"""
# tool -> the word runs its command may start with; "$" at the end means nothing may follow
CLOUD_READS = {tool: commands(text) for tool, text in {
    "firebase": """projects:list|apps:list|functions:log|functions:list|hosting:sites:list|hosting:channel:list|login:list|serve
        emulators:start|init|use|help|firestore:indexes|ext:list""",
    "vercel": """dev|build|link|pull|deploy|init|ls|list|inspect|logs|whoami|help|env ls|env pull|domains ls|projects ls|project ls
        alias ls|teams ls|dns ls""",
    "netlify": "dev|build|link|deploy|init|status|logs|sites:list|functions:list|watch|help",
    "wrangler": """dev|types|init|tail|whoami|docs|deployments list|versions list|kv namespace list|d1 list|r2 bucket list
        secret list""",
    "fly": """status|logs|apps list|machine list|machines list|releases|secrets list|volumes list|ips list|scale show|version|help
        config show|config validate|doctor""",
    "supabase": """start|stop|status|init|link|test|gen types|db diff|db lint|db start|db dump|migration new|migration list
        functions list|functions serve|functions new|projects list|secrets list|branches list|help""",
    "helm": """template|lint|list|ls|get|status|history|show|search|repo add|repo update|repo list|dependency|pull|package|env
        version|help""",
    "kubectl": KUBE_READS, "oc": KUBE_READS,
    "pulumi": "preview|about|stack $|stack ls|stack output|logs|whoami|version|help",
    "heroku": "logs|status|apps $|apps:info|ps $|releases $|releases:info|addons $|domains $|pg:info|help",
    "railway": "status|logs|whoami|list|help",
    "doctl": """apps list|apps get|apps logs|compute droplet list|compute droplet get|kubernetes cluster list|databases list
        account get|version""",
    "cf": "apps|app|logs|services|routes|version|help",
    "gsutil": "ls|cat|stat|du|version|help|hash", "bq": "ls|show|head|version|help",
    "cdk": "synth|synthesize|diff|ls|list|init|doctor|docs|metadata|version", "sam": "build|local|init|validate|list",
    "serverless": "offline|package|print|info|help", "sls": "offline|package|print|info|help", "sst": "version",
    "amplify": "status", "eas": "build:list|build:view|whoami|config", "fastlane": "test|tests|lanes",
    "argocd": "app list|app get|app diff|app history|app logs|version", "flux": "get|logs|check|version",
    "copilot": "app ls|svc ls|svc logs|svc status|version", "eb": "status|logs|health|list|events",
    "ansible": "", "ansible-playbook": "", "terragrunt": "plan|validate|init|output|show|run-all plan|hclfmt|graph",
    "glab": "mr list|mr view|mr diff|issue list|issue view|ci status|ci view|ci list|repo view|auth status",
}.items()}
GCLOUD_VERBS = {"list", "describe", "read", "tail", "info", "version", "help", "search", "get-iam-policy", "get-value"}
GCLOUD_GROUPS = set("""alpha beta run services jobs executions revisions app versions builds triggers logging logs metrics sinks
    projects compute instances disks images zones regions networks subnets firewall-rules addresses forwarding-rules sql databases
    backups users operations container clusters node-pools functions pubsub topics subscriptions snapshots secrets iam
    service-accounts keys roles monitoring policies dashboards channels artifacts repositories packages docker tags scheduler
    storage buckets objects config configurations auth dns managed-zones record-sets deploy delivery-pipelines releases rollouts
    targets firestore indexes redis billing accounts budgets endpoints tasks queues workflows eventarc kms keyrings
    organizations folders domain-mappings""".split())
CLOUD_VALUE_FLAGS = {  # flags with a separate value that may stand before the command words
    "aws": {"--profile", "--region", "--output", "--query", "--endpoint-url"},
    "firebase": {"--project", "-P", "--account"}, "vercel": {"--scope", "-S", "--token", "-t", "--cwd"},
    "fly": {"-a", "--app", "-c", "--config"}, "wrangler": {"-c", "--config", "-e", "--env"},
    "supabase": {"--workdir"}, "pulumi": {"-C", "--cwd", "-s", "--stack"}, "gsutil": {"-o", "-u", "-h", "-i"},
}
CLOUD_BARE_FLAGS = {"gsutil": {"-m", "-q", "-D"}, "aws": {"--no-cli-pager", "--debug", "--no-paginate"}, "gcloud": {"--quiet", "-q"}}
CLOUD = set(CLOUD_READS) | {"gcloud", "aws", "az"}
CLOUD_VERB_FLAGS = {"--version", "--help", "-h"}
AWS_READ = re.compile(r"(?:describe|list|get|batch-get|head|lookup|search|filter|estimate|validate|wait)-[\w-]+|ls|tail|help|wait|list")
TF_READS = {"plan", "init", "validate", "fmt", "show", "output", "providers", "version", "graph", "get", "console", "metadata"}
TF_SUB_READS = {"state": {"list", "show", "pull"}, "workspace": {"list", "show", "select", "new"}}


def command_words(name, args, gate):
    """The words of a cloud command up to its first flag, after leading global flags, or None when a leading flag is not a
    known one (its value could then pass for the command word)."""
    values = {"kubectl": gate.KUBE_ARGS, "oc": gate.KUBE_ARGS, "helm": gate.HELM_ARGS,
              "gcloud": gate.GCLOUD_VALUE_FLAGS}.get(name, set()) | CLOUD_VALUE_FLAGS.get(name, set())
    i = 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] in values:
            i += 2
        elif args[i] in CLOUD_VERB_FLAGS | CLOUD_BARE_FLAGS.get(name, set()) or (args[i].startswith("--") and "=" in args[i]):
            i += 1
        else:
            return None
    words = []
    for word in args[i:]:
        if word.startswith("-"):
            break
        words.append(word)
    return words


def names_production(name, args):
    """True for a deploy flag that means production, or a target that cannot be read."""
    for i, a in enumerate(args):
        flag, eq, value = a.partition("=")
        if flag.startswith("--prod") or (name == "netlify" and re.fullmatch(r"-[a-zA-Z]*p[a-zA-Z]*", a)):
            return True
        if flag == "--target" and (value if eq else "".join(args[i + 1:i + 2])) != "preview" and name == "vercel":
            return True
    return False


def cloud_local(name, args, gate):
    """True for a dry run or a command that stays on this machine whatever its flags say."""
    words = command_words(name, args, gate) or [""]
    return ((name in ("kubectl", "oc") and words[0] in ("apply", "create", "delete") and "--dry-run=client" in args)
            or (name == "wrangler" and words[0] == "deploy" and "--dry-run" in args)
            or (name == "wrangler" and words[0] == "d1" and "--local" in args and "--remote" not in args)
            or (name in ("vercel", "netlify") and words[0] in ("dev", "build") and args[:1] == words[:1]))


def cloud_read(name, args, gate):
    """True when a cloud tool only reads, plans, previews or works on this machine. The command words must match a listed
    command from the start, so a resource called `list` or `docs` never counts as the verb."""
    if names_production(name, args):
        return False
    words = command_words(name, args, gate)
    if words is None:
        return False
    if not words:
        return name == "vercel" or not args or set(args) <= CLOUD_VERB_FLAGS  # a bare `vercel` is a preview deploy
    if name.startswith("ansible"):
        return bool({"--syntax-check", "--list-hosts", "--list-tasks"} & set(args))
    if name == "aws":
        return len(words) > 1 and bool(AWS_READ.fullmatch(words[1])) or words[0] == "help"
    if name == "az":  # every az argument is a flag, so the last command word is the verb
        return bool(re.fullmatch(r"(?:list|show)(?:-[\w-]+)?|tail|version|help", words[-1]))
    if name == "gcloud":
        verb = next((w for w in words if w not in GCLOUD_GROUPS), None)
        if "jobs" in words[1:] and "run" in words[words.index("jobs", 1):]:
            return False  # `scheduler jobs run <name>`: there `run` is the verb
        return verb in GCLOUD_VERBS or "emulators" in words[:2] or words[:2] == ["builds", "log"]
    if name == "pulumi" and "--show-secrets" in args:
        return False
    return any(words == list(run[:-1]) if run[-1] == "$" else tuple(words[:len(run)]) == run for run in CLOUD_READS[name])


# ---- other programs ------------------------------------------------------------------------------------------------

REMOTE_READS = {"ls", "cat", "head", "tail", "grep", "egrep", "zgrep", "wc", "stat", "ps", "df", "du", "free", "uptime",
                "whoami", "id", "pwd", "cd", "echo", "uname", "journalctl", "which", "true", "test", "[", "uniq", "cut"}
STATUS_TOOLS = {"systemctl", "service", "git"}  # `systemctl status app` on another machine is a read
MAILERS = {"mail", "mailx", "sendmail", "mutt", "msmtp", "swaks"}
REMOTE_COPY = re.compile(r"(?:[\w.-]+@)?[\w.-]+:(?!//).*|(?:rsync|sftp|ftp|scp)://.*", re.S)
GITHUB_HTTP = "use gh for GitHub, so the gate can check the target: `gh api -X <METHOD> repos/<owner>/<repo>/... -f key=value`"
HTTP_TOOLS = {"curl", "wget", "http", "https", "xh", "xhs"}
CURL_READ_LONG = {  # long curl options a read may carry -> True when the next word is its value
    **dict.fromkeys("""silent show-error fail fail-with-body location head include remote-name remote-header-name compressed
        insecure verbose globoff no-progress-meter progress-bar create-dirs http1.1 http2 get no-buffer ipv4 ipv6 version help
        tlsv1.2 tlsv1.3 location-trusted retry-connrefused retry-all-errors no-keepalive path-as-is""".split(), False),
    **dict.fromkeys("""output output-dir header user-agent max-time connect-timeout retry retry-delay retry-max-time write-out url
        range cacert cert key user cookie cookie-jar dump-header referer continue-at limit-rate max-redirs time-cond""".split(),
                    True)}
CURL_DATA_LONG = {"data", "data-raw", "data-binary", "data-urlencode", "data-ascii", "form", "form-string", "upload-file", "json"}
CURL_FLAG_LETTERS, CURL_VALUE_LETTERS = set("sSfLIiOJkvgG#N46hV"), set("oHAmwuebcDCrzEyY")
WGET_READ = re.compile(r"-(?:q|c|S|r|N|O|nc|nv|np|nd|nH|qO-?|O-|P|T|t|U|l|qc|cq)|--(?:quiet|continue|spider|server-response|no-verbose"
                       r"|output-document(?:=.*)?|directory-prefix(?:=.*)?|header(?:=.*)?|timeout(?:=.*)?|tries(?:=.*)?|no-check-certificate"
                       r"|user-agent(?:=.*)?|no-clobber|recursive|no-parent|show-progress|version|help)")
WGET_VALUES = {"-O", "-P", "-T", "-t", "-U", "-l", "-qO", "--output-document", "--directory-prefix", "--header", "--timeout",
               "--tries", "--user-agent"}
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
GITHUB_HOSTS = {"api.github.com", "github.com", "uploads.github.com"}
LOCAL_HOSTS = {"0.0.0.0", "host.docker.internal"}
DOCKER_READS = {"ps", "logs", "images", "inspect", "info", "version", "stats", "top", "events", "ls", "port", "diff", "history"}
RUNNERS = {"npm", "pnpm", "yarn", "bun", "make", "gmake", "just", "task", "rake", "nx", "turbo", "mise"}
DEPLOY_WORD = re.compile(r"(?<![a-z])(?:deploy|promote|rollout|ship|(?:tf|terraform|k8s|infra)[-_:]?(?:apply|destroy))(?![a-z])", re.I)
PROD_WORD = re.compile(r"(?<![a-z])(?:prod|production|prd|live)(?![a-z])", re.I)
HARMLESS_WORD = re.compile(r"(?<![a-z])(?:build|test|tests|lint|bundle|compile|check|serve|start|watch|typecheck|analyze|install"
                           r"|report|status|logs|docs|diff|plan|dry-run)"
                           r"(?![a-z])", re.I)
REPORT_WORD = re.compile(r"(?<![a-z])(?:check|lint|report|status|logs|diff|plan|dry-run)(?![a-z])", re.I)  # "deploy:check"
NEGATED_FLAG = r"--?(?:no|skip|without|not|exclude|ignore)"
NEGATED = re.compile(NEGATED_FLAG + r"(?:[-_=]|$)|(?:no|skip|without|exclude|ignore)=", re.I)  # `--no-test`, `--skip=test`: no dev target
GITHUB_CODE = re.compile(r"\b(?:api|uploads)\.github\.com\b", re.I)
HTTP_CODE = re.compile(r"urllib|requests|httplib2|require\(['\"]https?['\"]\)|httpx|aiohttp|http\.client|HTTPSConnection|fetch|axios|https?\.(?:request|get)|Net::HTTP|open-uri|LWP"
                       r"|curl_|file_get_contents|Faraday|HTTParty", re.I)
JOINS = re.compile(r"(?<![a-z])and(?![a-z])", re.I)  # "deploy-and-check" also deploys
DEV_WORD = re.compile(r"(?<![a-z])(?:dev|development|staging|stage|stg|preview|test|qa|sandbox|local|dry-run)(?![a-z])", re.I)
# rm -rf of these is a rebuild, not a loss, when git ignores them
REGENERATED = {"node_modules", "dist", "build", "out", ".next", ".nuxt", ".turbo", ".cache", ".parcel-cache", "coverage",
               "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".venv", "venv", "target", ".gradle",
               "DerivedData", ".dart_tool", "htmlcov", ".software-factory-tmp", "test-results", "playwright-report"}


def says_dev(task):
    """True when a deploy task names a dev target (`deploy:test`, `dev-deploy`). In `test-and-deploy`, test is a step."""
    at = DEPLOY_WORD.search(task).start()
    return bool(DEV_WORD.search(task[at:]) or DEV_WORD.search(re.sub(r"(?i)test|qa|local", "", task[:at])))


def read_curl(args):
    """(sends data, urls), or None when an option is not on the read or data list: an abbreviated option, --next, --config,
    --connect-to and --resolve can all change what is sent or where."""
    method, body, get, urls, i = "", False, False, [], 0
    while i < len(args):
        a, following = args[i], args[i + 1] if i + 1 < len(args) else ""
        i += 1
        if a.startswith("--"):
            name, eq, value = a[2:].partition("=")
            if name == "request" or name in CURL_DATA_LONG or CURL_READ_LONG.get(name):
                value, i = (value, i) if eq else (following, i + 1)
            elif name not in CURL_READ_LONG:
                return None
            method = value if name == "request" else method
            body, get = body or name in CURL_DATA_LONG, get or name == "get"
            urls += [value] if name == "url" else []
        elif a.startswith("-") and a != "-":
            for k, letter in enumerate(a[1:], 2):
                if letter in CURL_FLAG_LETTERS:
                    get = get or letter == "G"
                    continue
                if letter not in CURL_VALUE_LETTERS | set("dFTX"):
                    return None
                value = a[k:]
                if not value:
                    value, i = following, i + 1
                method, body = value if letter == "X" else method, body or letter in "dFT"
                break
        else:
            urls.append(a)
    return bool(method and method.upper() not in READ_METHODS) or (body and not get), urls


def read_wget(args):
    urls, i = [], 0
    while i < len(args):
        a = args[i]
        i += 1
        if not a.startswith("-"):
            urls.append(a)
        elif not WGET_READ.fullmatch(a):
            return None
        elif a in WGET_VALUES:
            i += 1
    return False, urls


def read_httpie(args, piped):
    """`http [GET] <url>` with output options is a read; everything else counts as one that sends data."""
    words = [a for a in args if a not in ("-h", "-b", "-v", "--headers", "--body", "--verbose", "--follow", "-F")]
    words = words[1:] if words[:1] in (["GET"], ["HEAD"]) else words
    if any(w.startswith("-") for w in words):
        return None
    urls = [w for w in words if not re.fullmatch(r"[\w-]+(?:==|:=|=|@|:(?!//|\d)).*", w) and not re.fullmatch(r"[A-Za-z]+", w)
            or w == "localhost"]
    return piped or words != urls or len(words) != 1, urls


def url_host(value):
    """The host of one URL word (curl also takes one with no scheme); "?" when it cannot be read."""
    value = re.sub(r"^((?:https?://)?[\w.-]+):\$(?:\w+|\{\w+\})(?=/|$)", r"\1", value)  # a port filled in at run time
    if re.search(r"[$`{}\[\]]", value) and not re.match(r"(?:https?://)?\[[0-9a-f:]+\]", value, re.I):
        return "?"
    value = "http://localhost" + value if value.startswith(":") else value
    try:
        return (urlsplit(value if "://" in value else "http://" + value).hostname or "?").lower()
    except ValueError:
        return "?"


# ---- the review of one command ---------------------------------------------------------------------------------------

class Review:
    """One simple command of a Bash call. Every method returns None (go) or (class, text)."""

    def __init__(self, gate, name, args, words, assigns, cwd, state, writes=(), strings=(), piped=False, heredoc=False):
        self.gate, self.name, self.args, self.words = gate, name, args, words
        self.assigns, self.cwd, self.state = assigns, cwd, state
        self.writes, self.strings, self.piped, self.heredoc = writes, strings, piped, heredoc
        self.payload = state.get("payload") or {}
        self.env = os.environ

    # -- helpers

    def alone(self):
        """True when this is the whole Bash command: no compound, pipe, cd, wrapper, NAME=value or remote hop."""
        whole = self.gate.single_simple_command(self.state.get("text", ""))
        return bool(whole) and not self.state.get("remote") and whole == self.words

    def not_alone(self):
        op = self.gh_op()
        if op and gh_rest.cloud():
            return "rewrite", f"run it as the only command of its own Bash call, with literal values: {self.form(op)}"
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
        pos, op = self.gate.positionals(self.args, {"-R", "--repo"})[:1] if self.name == "gh" else [], self.gh_op()
        if pos[:1] == ["api"]:
            found = gh_rest.read(self.gate, self.args[1:])
            if found:
                return f"The form that goes: {self.form((found[0].op if not found[1] else found[0]).name, rest=True)}"
        if self.name in approvals.TF_PROGRAMS:
            return "The form that goes: `terraform -chdir=<abs path of a non-prod dir> apply -auto-approve`, no saved plan"
        return f"The form that goes: {self.form(op)}" if op else \
            "Fix that and run it again. If the check itself keeps failing, leave it and carry on"

    def gh_op(self):
        """The operation of gh_rest.py this gh command is, or None."""
        pos = self.gate.positionals(self.args, {"-R", "--repo"})[:2] if self.name == "gh" else []
        return {("pr", "merge"): "merge", ("workflow", "run"): "dispatch", ("run", "rerun"): "rerun", ("pr", "edit"): "edit",
                ("pr", "update-branch"): "update-branch", ("pr", "close"): "close"}.get(tuple(pos))

    def form(self, op, rest=None):
        return gh_rest.form(op, self.gate.git_origin(self.cwd) or next(iter(self.gate.origin_slugs(self.cwd)), ""), rest)

    def github(self):
        """(default branch, [working facts, GitHub facts]) with every copy opted in, or the (class, text) that holds it. What
        counts as production is never read from local state alone: the session can edit the facts and its git refs."""
        cache = self.state["cache"]
        if "github" not in cache:
            box = {}

            def prove():
                box["proof"] = approvals.no_wait_proof(self.cwd, self.env, approvals.Deadline(approvals.DEADLINE_SECONDS))
            verdict, reason = approvals.judge(prove)
            if verdict == "non-prod":
                cache["github"] = (box["proof"][3], box["proof"][4]), None
            elif verdict == "fix":
                cache["github"] = None, ("rewrite", f"the facts on GitHub's default branch could not be read ({reason}). They must "
                                                    "be there for `no-wait` to free anything. Try again in a moment")
            else:
                cache["github"] = None, ("production", reason)
        return cache["github"]

    def freed(self):
        """None (go) for a command prod-only would ask about, once GitHub's copy of the facts also says no-wait."""
        return self.github()[1]

    def listed_prod(self, kind, name):
        """True when a Prod entry names this target: in GitHub's copy, the working copy or the local origin/HEAD copy."""
        if "prod" not in self.state["cache"]:
            proven = self.github()[0]
            self.state["cache"]["prod"] = approvals.local_prod_entries(self.cwd) + [
                entry for facts in (proven[1] if proven else []) for entry in facts.prod]
        return any(k == kind and approvals.entry_matches(k, v, name) for k, v in self.state["cache"]["prod"])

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
        what = prints_secret(self.name, self.args, self.gate, self.strings,
                             self.state.get("text", "") if self.state["cache"].get("xargs") else "")
        if what:
            return "never", SECRET_HINT.format(what=what)
        if self.state.get("remote") and not self.remote_read():
            return "production", "it runs on another machine, which the gate counts as production"
        if self.name in self.gate.SHELLS or self.name in ("source", "."):
            fed = self.gate.positionals(self.args)[:1] in (["/dev/stdin"], ["-"]) or "-s" in self.args
            if (fed or any(a.startswith("/dev/fd") for a in self.args)) and not any(
                    re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a) for a in self.args):
                return "rewrite", "a script fed through stdin cannot be checked: run its commands directly"
        if self.name in ("export", "declare", "typeset"):
            self.state["cache"].setdefault("exports", []).extend(a for a in self.args if "=" in a)
        method = {"git": self.review_git, "gh": self.review_gh, "rm": self.review_rm, "docker": self.review_docker,
                  "docker-compose": self.review_docker, "terraform": self.review_terraform, "tofu": self.review_terraform,
                  "kubectl": self.review_kubectl, "oc": self.review_kubectl, "ssh": self.review_ssh,
                  "podman": self.review_docker, "find": self.review_find}.get(self.name)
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
            targets = self.gate.positionals(self.args, {"-P", "-i", "-F", "-o", "-c", "-J", "-l", "-S", "--exclude", "--include",
                                                        "--port", "-f", "--filter"})
            sends = self.name in ("sftp", "ftp") or any(REMOTE_COPY.fullmatch(t) for t in targets[-1:]) \
                or any(a in ("-e", "--rsh") or a.startswith(("--rsh=", "--rsync-path", "-S", "-o")) for a in self.args)
            return ("production", "it writes to another machine, which the gate counts as production") if sends else None
        if self.legacy():
            return "irreversible", "it publishes to a public registry"  # npm, pnpm, yarn, cargo, twine
        if self.gate.positionals(self.args)[:1] in (["publish"], ["unpublish"]) and "--dry-run" not in self.args:
            return "irreversible", "it publishes to, or removes from, a public registry"
        if self.name in ("prisma", "drizzle-kit", "knex", "typeorm", "sequelize", "alembic") and self.database_is_local():
            return None
        return self.review_data_target() or self.review_inline_code() or self.review_script() or self.review_unknown()

    def remote_read(self):
        """True for a command on another machine that only reads there. A shell is judged by the command it runs (-c)."""
        if any(not w.startswith("/dev/") for w in self.writes):
            return False
        if self.name in self.gate.SHELLS:
            return any(re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", a) for a in self.args)
        if self.name in STATUS_TOOLS and "status" in self.args[:2]:
            return True
        if self.name == "docker" and self.args[:1] and self.args[0] in ("ps", "logs", "images", "stats", "version", "info"):
            return True
        if self.name == "journalctl" and any(a.startswith(("--vacuum", "--rotate", "--flush", "--sync")) for a in self.args):
            return False
        return self.name in REMOTE_READS or self.name in self.gate.DB_STATEMENT_FLAGS

    def review_ssh(self):
        """gate.py scans the command in the arguments; here only the forms that hold no readable command."""
        options, command = self.gate.ssh_parts(self.args)
        if command or "-N" in options or "-V" in options or any(re.fullmatch(r"(?:git@)?github\.com", a) for a in self.args):
            return None
        return "production", "it opens a shell on another machine, which the gate counts as production"

    # programs whose words are data, packages or files, not another command
    PLAIN = set("""echo printf cat bat head tail less more nl grep egrep fgrep rg ag sed gsed awk gawk cut sort uniq tr wc ls ll tree
        cd pwd mkdir rmdir touch cp mv ln chmod chown stat file du df test [ [[ true false : which whereis type hash man help
        read export declare typeset readonly local unset alias set shopt let return exit break continue wait sleep kill pkill
        date basename dirname realpath readlink diff cmp comm patch jq yq tee tar zip unzip gzip gunzip md5sum shasum sha256sum
        base64 xxd od strings pip pip3 apt apt-get brew apk yum dnf go rustup rustc
        eslint prettier tsc jest vitest pytest mypy ruff black flake8 swift swiftc xcodebuild flutter dart open code vim nano
        ps top lsof netstat ss ping dig nslookup host openssl gpg ssh-keygen node ruby php perl lua java for case select
        function in esac done fi } ) seq yes id whoami uname hostname history jobs fg bg nvm rbenv pyenv corepack""".split())
    # these run project code, so they can reach whatever database the environment names
    RUNS_CODE = {"node", "ruby", "php", "perl", "lua", "java", "go", "dart", "flutter", "swift", "pytest", "jest", "vitest"}
    PACKAGE_VERBS = {"install", "i", "add", "remove", "uninstall", "rm", "ci", "view", "info", "why", "outdated", "update", "up",
                     "upgrade", "create", "init", "ls", "list", "search", "audit", "test", "t", "pack", "link", "config", "run",
                     "run-script", "version", "root", "prefix", "bin", "cache", "dedupe", "prune", "help", "tool", "pip", "sync",
                     "lock", "venv"}
    HELD_VERBS = {"deploy", "apply", "destroy", "promote", "rollback", "push", "undeploy", "redeploy", "teardown"}
    # tool -> the words that make it change something remote or public
    HELD_TOOLS = {
        "mvn": {"deploy", "release:perform"}, "gem": {"push", "yank"}, "cargo": {"release", "yank", "owner"},
        "semantic-release": None, "release-it": None, "np": None, "gh-pages": None, "goreleaser": {"release"},
        "helmfile": {"sync", "apply", "destroy"}, "skaffold": {"run", "deploy", "delete"}, "azd": {"up", "down", "deploy"},
        "func": {"publish"}, "eksctl": {"create", "delete", "upgrade", "scale"}, "kamal": {"setup", "redeploy", "remove"},
        "rclone": {"sync", "copy", "move", "delete", "purge", "copyto", "moveto"}, "s3cmd": {"sync", "put", "del", "rm", "mv"},
        "s5cmd": {"sync", "cp", "rm", "mv"}, "act": set(), "npm": {"deprecate", "dist-tag", "owner", "access", "token"},
    }
    DATA_WORD = re.compile(r"(?<![a-z])(?:migrat\w*|seed\w*|drop|upgrade|downgrade|push|deploy|execute|reset|rollback"
                           r"|delete\w*|purge|truncate|destroy|flush|wipe|cleanup|runner|console|dbconsole|shell)(?![a-z])", re.I)
    PROD_ENV = re.compile(r"(?:RAILS|NODE|APP|RACK|FLASK|DJANGO|MIX)_ENV=(?:prod|live)\w*", re.I)

    def review_unknown(self):
        """A program the gate does not know: when its words hold another command (setsid, flock, `yarn vercel`, `dotenv --`,
        `script -c "..."`), that command is judged; when its own verb changes something remote, it needs a proof."""
        gate, name, args = self.gate, self.name, self.args
        if name in self.HELD_TOOLS:
            words = self.HELD_TOOLS[name]
            hit = words is None or bool((words | self.HELD_VERBS) & set(gate.positionals(args)[:1 if name == "cargo" else 4])) and "--dry-run" not in args
            if hit and not (name == "npm" and gate.positionals(args)[1:2] == ["ls"]):
                return self.listed_command(f"this `{name}` command publishes or changes something remote")
            if words is not None and name not in ("npm", "cargo"):
                return None
        if name in ("gradle", "gradlew") and any(
                re.search(r"publish(?!\w*MavenLocal)|deploy|upload(?!ed)", a, re.I) for a in gate.positionals(args, {"--tests", "-p", "-x"})):
            return self.listed_command("this gradle task publishes or deploys")
        if name in self.PLAIN or name == "cargo" and gate.positionals(args)[:1] in (["test"], ["run"], ["build"], ["check"]) or gate.PYTHON.fullmatch(name) and "-m" not in args:
            return None
        first, second = (gate.positionals(args) + ["", ""])[:2]
        if name in ("npm", "pnpm", "yarn", "bun", "uv", "poetry") and first in self.PACKAGE_VERBS and not (
                first in ("run", "tool") and any(self.known_tool(a) for a in args)):
            return None
        known = self.known_tools()
        for i, word in enumerate(args):
            inner = None
            if self.known_tool(word) and i + 1 < len(args):
                inner = gate.check_words(args[i:], [], False, [], self.inner_context(), gate.MAX_DEPTH - 1)
            elif re.search(r"\s", word) and re.search(r"\b(?:%s)\s" % "|".join(map(re.escape, sorted(known))), word):
                inner = gate.scan(word, self.inner_context(), gate.MAX_DEPTH - 1)
            if inner:
                kind, _, text = inner[0]
                return (kind, text) if kind in HELD else from_ask(gate, text, self.state.get("text", ""))
            if inner is not None and not re.search(r"\s", word):
                break
        if any(p in self.HELD_VERBS for p in gate.positionals(args)[:3]) and "--dry-run" not in args:
            return self.listed_command(f"the gate does not know `{name}`, and the command says it changes something remote")
        return None

    def known_tools(self):
        return CLOUD | {"git", "gh", "terraform", "tofu", "docker", "ssh", "rm", "kubectl"} | self.gate.SHELLS

    def known_tool(self, word):
        name = self.gate.command_name(word)
        return self.gate.NO_WAIT_ALIASES.get(name, name) in self.known_tools()

    def review_data_target(self):
        """A program pointed at a database that is not near is held whatever it is called; one that only names a production
        environment is held when its words say it changes data."""
        if self.name in self.PLAIN - self.RUNS_CODE:
            return None
        words = [*self.state["cache"].get("exports", []), *self.assigns, *self.args]
        uris = [u for w in words for u in (w, w.partition("=")[2]) if self.gate.DB_URI.match(u)]
        risky = any(self.DATA_WORD.search(w) for w in (self.name, *self.args) if not self.gate.DB_URI.search(w))
        named = any(self.PROD_ENV.fullmatch(w) for w in words) or any(
            PROD_WORD.search(a) for a in self.args if re.match(r"-|prod", a, re.I) or "=" in a or ".env" in a)
        hosts = [w.partition("=")[2] for w in words if self.DB_HOST_NAME.match(w)]
        far = [h for v in hosts for h in v.split(",") if h and "$" not in v and not self.near_db_host(self.gate.bare_host(h))]
        if any(not self.near_database(u) for u in uris) or far or (risky and named):
            return "production", "it runs against a database or environment the gate counts as production"
        if any("$" in v for v in hosts):
            return "rewrite", "write the database host out literally, for example `DB_HOST=localhost ...`"
        return None

    def near_db_host(self, host):
        """near_host(), a Docker name of this machine, or a host both copies of the facts list as non-prod."""
        if self.near_host(host.lower()) or host in LOCAL_HOSTS:
            return True
        proven = self.github()[0]
        return bool(proven) and all(approvals.is_non_prod(f, "host", host) for f in proven[1])

    def near_database(self, uri):
        """True for a database on this machine or a compose service: a host name with no dot that does not say production."""
        return all(self.near_host(h) for h in self.gate.uri_hosts(uri))

    DB_HOST_NAME = re.compile(r"(?:--?)?\w*(?:DB|DATABASE|PG|PGSQL|POSTGRES|POSTGRESQL|MYSQL|MARIADB|MONGO|MONGODB|REDIS)_?(?:HOST|HOSTADDR|HOSTNAME)=",
                              re.I)

    def near_host(self, host):
        return bool(self.gate.is_local_host(host) or (re.fullmatch(r"[a-z][\w-]*", host) and not PROD_WORD.search(host)))

    CODE_FLAG = re.compile(r"-[A-Za-z]*[cerEp]|--(?:eval|print|run)(?:=.*)?", re.S)
    STARTS_PROCESS = re.compile(r"subprocess|os\.(?:system|popen|exec|spawn)|child_process|\b(?:system|popen|exec\w*|spawn\w*|qx"
                                r"|shell_exec|passthru|proc_open|run)\b\s*[(\s\"'{]|Open3|`|%x|\$`")
    GIT_WRITES = re.compile(r"\b(?:push|reset|clean|branch|checkout|restore|stash|worktree|config|remote|update-ref)\b")

    def review_inline_code(self):
        """Code written in the command (-c, -e, a heredoc) that starts a process and names a tool the gate judges. The code
        cannot be judged, so the tool has to be its own command. A script file stays a documented limit."""
        gate, name = self.gate, self.name
        if name in ("awk", "gawk"):
            code = " ".join(self.args) if any("system" in a or "|" in a for a in self.args) else ""
        elif gate.PYTHON.fullmatch(name) or name in ("node", "ruby", "perl", "php", "deno", "bun", "lua", "tsx", "ts-node"):
            flag = any(self.CODE_FLAG.fullmatch(a) for a in self.args) or name == "deno" and self.args[:1] == ["eval"]
            stdin = (self.heredoc or self.piped) and not [p for p in gate.positionals(self.args) if p != "-"]
            code = " ".join(self.args) if flag else self.state.get("text", "") if stdin else ""
        else:
            return None
        if GITHUB_CODE.search(code) and HTTP_CODE.search(code):
            return "rewrite", GITHUB_HTTP
        if not self.STARTS_PROCESS.search(code):
            return None
        tools = (CLOUD | {"gh", "terraform", "tofu", "ssh"}) & set(re.findall(r"[\w-]+", code))
        if tools or (re.search(r"\bgit\b", code) and self.GIT_WRITES.search(code)):
            return "rewrite", f"run `{min(tools or {'git'})}` as its own plain command, not from inside {name} code"
        return None

    def database_is_local(self):
        """True when this command itself names a local database for a migration tool."""
        urls = [a.partition("=")[2] for a in self.assigns if a.startswith("DATABASE_URL=")]
        return bool(urls) and all(self.gate.DB_URI.match(u) and self.near_database(u) for u in urls)

    def inner_context(self):
        return self.cwd, "", self.state

    def legacy(self):
        """Why the prod-only gate would ask, or None."""
        return self.gate.rule(self.name, self.args, self.cwd, self.assigns, self.state)

    # -- git

    GLOBAL_OK = {"--no-pager", "-P", "--no-optional-locks", "--literal-pathspecs", "--version", "--help", "-h", "-p",
                 "--paginate", "--bare", "--no-replace-objects"}
    SAFE_OVERRIDE = re.compile(r"(?:user\.(?:name|email)|(?:commit|tag)\.gpgsign|color\.[\w.]+|core\.(?:quotepath|hookspath|autocrlf"
                               r"|longpaths)|advice\.\w+|init\.defaultbranch|pull\.(?:rebase|ff)|gc\.auto|protocol\.version)=.*"
                               r"|(?:core|sequence)\.editor=(?:true|:)|core\.pager=(?:cat)?", re.I | re.S)
    # git accepts any unambiguous prefix of a long option, so for commands that can lose or publish work every long option
    # must be on this list, in full
    LONG = {sub: set(text.split()) for sub, text in {
        "push": """set-upstream quiet verbose no-verify force force-with-lease force-if-includes porcelain progress no-progress
            atomic delete mirror all branches tags dry-run repo receive-pack exec push-option""",
        "reset": "hard soft mixed merge keep quiet no-refresh pathspec-from-file",
        "clean": "force dry-run quiet exclude interactive",
        "checkout": """force quiet track no-track detach orphan ours theirs merge patch progress no-progress conflict guess no-guess
            ignore-other-worktrees recurse-submodules""",
        "switch": """create force-create force discard-changes quiet track no-track detach orphan merge guess no-guess
            ignore-other-worktrees recurse-submodules progress no-progress""",
        "restore": "source staged worktree quiet ours theirs merge patch progress no-progress ignore-unmerged",
        "branch": """delete force move copy list all remotes merged no-merged contains no-contains sort format track no-track
            set-upstream-to unset-upstream show-current verbose quiet points-at column no-column color no-color abbrev
            edit-description create-reflog ignore-case omit-empty""",
        "rm": "force cached quiet dry-run ignore-unmatch", "read-tree": "",
        "worktree": "force detach checkout no-checkout lock reason orphan porcelain verbose expire dry-run quiet track guess-remote",
        "fetch": """all append atomic depth deepen shallow-since shallow-exclude unshallow update-shallow dry-run force keep multiple
            prune prune-tags no-tags tags refetch jobs quiet verbose progress ipv4 ipv6 no-recurse-submodules recurse-submodules
            set-upstream filter porcelain""",
        "pull": """rebase no-rebase ff ff-only no-ff autostash no-autostash quiet verbose commit no-commit squash no-squash edit
            no-edit all depth unshallow tags no-tags prune force progress allow-unrelated-histories no-verify set-upstream jobs
            no-recurse-submodules recurse-submodules signoff stat no-stat log""",
        "rebase": """onto continue abort skip quit interactive autostash no-autostash autosquash no-autosquash rebase-merges root
            keep-base fork-point no-fork-point committer-date-is-author-date reset-author-date signoff no-verify verify quiet
            verbose stat no-stat update-refs no-update-refs merge apply empty reapply-cherry-picks edit-todo show-current-patch
            force-rebase no-ff ignore-whitespace""",
    }.items()}
    KNOWN_SUBS = set("""add am annotate apply archive bisect blame branch bundle cat-file check-attr check-ignore check-ref-format
        checkout cherry cherry-pick clean clone commit config count-objects describe diff diff-files diff-index diff-tree
        difftool fetch for-each-ref format-patch fsck gc grep hash-object help init log ls-files ls-remote ls-tree maintenance
        merge merge-base merge-file merge-tree mergetool mv name-rev notes patch-id prune pull push range-diff read-tree rebase
        reflog remote repack rerere reset restore rev-list rev-parse revert rm shortlog show show-branch show-ref
        sparse-checkout stash status stripspace submodule switch symbolic-ref tag update-index var verify-commit verify-tag
        version whatchanged worktree write-tree lfs""".split())
    SAFE_CONFIG = re.compile(r"user\.(?:name|email)|pull\.(?:rebase|ff)|push\.autosetupremote|fetch\.prune|rebase\.autostash"
                             r"|init\.defaultbranch|rerere\.enabled|merge\.conflictstyle|safe\.directory|core\.(?:autocrlf|filemode|ignorecase)",
                             re.I)

    def review_git(self):
        args, i, repo, odd = self.args, 0, self.cwd, False
        while i < len(args) and args[i].startswith("-"):
            if args[i] == "-C" and i + 1 < len(args):
                repo, i = os.path.join(repo, args[i + 1]), i + 2
                continue
            if args[i] == "-c" and args[i + 1:i + 2] and self.SAFE_OVERRIDE.fullmatch(args[i + 1]):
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
        harmless = re.compile(r"GIT_(?:SEQUENCE_)?EDITOR=(?:true|:)|GIT_PAGER=(?:cat|)|GIT_TERMINAL_PROMPT=\d"
                              r"|GIT_(?:AUTHOR|COMMITTER)_(?:NAME|EMAIL|DATE)=.*", re.S)
        plain_env = all(harmless.fullmatch(a) for a in self.assigns if a.startswith("GIT_"))
        if odd or not plain_env:
            return "rewrite", f"drop the global git options and GIT_* values: `git {' '.join(args[i:])}`"[:400]
        if sub not in self.KNOWN_SUBS:
            return "rewrite", f"`{sub}` is an alias or a git command the gate does not know: write out the full git command"
        unknown = self.unknown_option(sub, rest)
        if unknown:
            return "rewrite", f"write the git option in full, or leave it out: the gate does not know `{unknown[:60]}`"
        if self.runs_other(sub, rest, flags):
            return "rewrite", "git would run another command here: run that command directly, in its own Bash call"
        if sub in ("fetch", "pull"):
            return self.review_fetch(rest, flags, repo)
        if sub == "symbolic-ref" and len(self.gate.positionals(rest, {"-m"})) + ("-d" in rest or "--delete" in rest) > 1 \
                or sub in ("read-tree", "update-index") and any(a in ("-u", "--reset", "-m") for a in rest):
            return "irreversible", "it rewrites git's own records, which the checks here rely on"
        if sub == "push":
            return self.review_push(rest, i == 0)
        if sub == "remote" and not (self.gate.remote_read(rest) or rest[0] in ("update", "prune")):
            return "irreversible", "it changes where git sends the work, which the production check relies on"
        if sub == "config" and not self.gate.config_read(rest):
            words = [a for a in rest if a not in ("--local", "--global", "--add")]
            safe = len(words) == 2 and self.SAFE_CONFIG.fullmatch(words[0])
            return self.freed() if safe else ("irreversible", "it changes git settings the production check relies on")
        if sub == "reflog" and rest[:1] in (["expire"], ["delete"]):
            return "irreversible", "it deletes the only way back to lost commits"
        if sub == "worktree" and rest[:1] == ["add"] and "B" in flags:
            return self.unpushed_branches(self.gate.option_values(rest, ("-B",)), repo)
        if self.discards(sub, rest, flags, repo):
            if not self.alone():
                return self.not_alone()
            held = self.review_discard(sub, rest, flags, repo)
            return held or (self.freed() if sub != "worktree" else None)
        return None

    def unknown_option(self, sub, rest):
        """The first long option that is not written in full or not known for sub, or a short push cluster that hides -o."""
        known = self.LONG.get(sub)
        if known is None:
            return None
        for a in rest:
            if a == "--":
                return None
            if a.startswith("--") and a[2:].partition("=")[0] not in known:
                return a
            if sub == "push" and re.fullmatch(r"-[^-].*", a) and a != "-o" and set(a[1:]) - set("uqvfdn46"):
                return a
        return None

    def runs_other(self, sub, rest, flags):
        """True when a git option or subcommand runs a command the gate does not see."""
        return ((sub == "rebase" and "x" in flags) or (sub == "bisect" and rest[:1] == ["run"])
                or (sub == "submodule" and "foreach" in rest) or sub in ("filter-branch", "mergetool")
                or (sub == "difftool" and bool(rest)) or (sub == "grep" and "O" in flags)
                or any(a.startswith(("--upload-pack", "--exec", "--extcmd", "--open-files", "--ext-diff", "--textconv"))
                       for a in rest) and sub != "push")

    def review_fetch(self, rest, flags, repo):
        """Fetch and pull go, except into the remote-tracking refs by hand: those say what counts as pushed."""
        pos = self.gate.positionals(rest, {"-j", "--jobs", "--depth", "--deepen", "--filter", "-s", "-X"})
        if pos[:1] == ["."] or any(re.match(r"\+?[^:]*:(?:refs/)?remotes/", p) for p in pos[1:]) \
                or any(p.startswith(("/", "./", "../", "file:", "ext:")) for p in pos[:1]):
            return "irreversible", "it writes git's record of what is on GitHub by hand. Use `git fetch origin`"
        force = "--force" in rest or "f" in flags
        over = [p.rpartition(":")[2].removeprefix("refs/heads/") for p in pos[1:] if ":" in p and (force or p.startswith("+"))]
        return self.unpushed_branches(over, repo)

    def discards(self, sub, rest, flags, repo):
        """True for a local command that can throw work away."""
        force = "--force" in rest or "f" in flags
        return ((sub == "reset" and {"--hard", "--merge"} & set(rest)) or (sub == "clean" and force)
                or (sub == "branch" and (flags & {"D", "M", "C"} or force))
                or (sub == "stash" and rest[:1] in (["drop"], ["clear"]))
                or (sub == "worktree" and rest[:1] == ["remove"]) or (sub == "rm" and force)
                or (sub in ("checkout", "switch") and (force or "--discard-changes" in rest or flags & {"B", "C"}
                                                       or "--force-create" in rest))
                or (sub in ("checkout", "restore") and bool(self.lost_paths(sub, rest, repo))
                    and not (("--staged" in rest or "S" in flags) and not ("--worktree" in rest or "W" in flags))))

    def lost_paths(self, sub, rest, repo):
        """The paths of a checkout or restore that hold edits git has no copy of, or that cannot be told: magic, a wildcard,
        or a path after a cd."""
        paths = rest[rest.index("--") + 1:] if "--" in rest else self.gate.positionals(rest, {"-s", "--source"})
        moved = re.search(r"\b(?:cd|pushd)\b", self.state.get("text", ""))
        if sub == "checkout" and "--" not in rest:  # a word that is no commit or branch is a path
            if self.gate.short_flags(rest) & {"b", "B"} or "--orphan" in rest:
                return []
            paths = [p for p in paths if p in self.gate.WHOLE_TREE or p.startswith(":") or (
                (moved or os.path.lexists(os.path.join(repo, p)))
                and self.git("rev-parse", "--verify", "--quiet", p, repo=repo) is None
                and self.git("rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{p}", repo=repo) is None)]
        if moved:
            return paths
        return [p for p in paths if self.git("status", "--porcelain", "--untracked-files=no", "--", p, repo=repo) != ""]

    def review_discard(self, sub, rest, flags, repo):
        if sub == "stash":
            return None if self.git("stash", "list", repo=repo) == "" else ("save", "a stash is work that is not pushed")
        if sub == "clean":
            paths = self.gate.positionals(rest, {"-e", "--exclude"})
            left = self.git("clean", "-n", "-d", *(["-x"] if flags & {"x", "X"} else []), "--", *paths, repo=repo)
            return None if left == "" else ("save", "it deletes files git does not have")
        names = [a for a in rest if not a.startswith("-")]
        if sub == "branch":
            deletes = "D" in flags or "d" in flags or "--delete" in rest
            moved = names if deletes else names[-1:] if flags & {"M", "C"} else names[:1]
            if (deletes or "M" in flags) and any(self.gate.PROTECTED_BRANCH.fullmatch(n) or self.listed_prod("branch", n)
                                                 for n in names):
                return "irreversible", "it deletes or renames a shared branch"
            return self.unpushed_branches(moved, repo)
        if sub in ("checkout", "switch") and (flags & {"B", "C"} or "--force-create" in rest):
            held = self.unpushed_branches(names[:1], repo)
            if held or not (flags & {"f"} or "--force" in rest):
                return held
        if sub == "worktree":
            paths = [a for a in rest[1:] if not a.startswith("-")]
            tree = os.path.join(repo, paths[0]) if len(paths) == 1 else ""
            if not os.path.isdir(tree):
                return None  # git refuses it
            return self.unsaved(tree)
        if sub == "reset" and [a for a in names if a != "HEAD"]:
            return self.unsaved(repo)  # another commit: this one and files in its way could be lost
        if sub in ("checkout", "restore") and not (flags & {"f"} or "--force" in rest):
            return ("save", "it discards changes that are not committed") if self.lost_paths(sub, rest, repo) else None
        return None if self.git("status", "--porcelain", "--untracked-files=no", repo=repo) == "" \
            else ("save", "it discards changes that are not committed")

    def unpushed_branches(self, names, repo):
        for name in names:
            head = self.git("rev-parse", "--verify", "--quiet", f"refs/heads/{name}", repo=repo)
            if head and not self.pushed(head.strip(), repo):
                return "save", f"the branch `{name}` holds commits that are not on GitHub"
        return None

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
        proven = self.github()[0]
        return proven[0] if proven else (self.git("symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "").strip().removeprefix("origin/")

    def review_push(self, rest, plain):
        gate, cwd = self.gate, self.cwd
        if "--dry-run" in rest or "n" in gate.short_flags(rest):  # unknown_option refused --no-dry-run and -on
            return None
        specs = gate.positionals(rest, {"-o", "--push-option", "--receive-pack", "--exec", "--repo"})
        remote, specs = (specs[0], specs[1:]) if specs else ("", [])
        force = "--force" in rest or "f" in gate.short_flags(rest) or any(s.startswith("+") for s in specs)
        lease = any(a.startswith("--force-with-lease") for a in rest)
        delete = "--delete" in rest or "d" in gate.short_flags(rest) or any(s.startswith(":") for s in specs)
        pairs = [(s.lstrip("+").partition(":")[0], (s.lstrip("+").partition(":")[2] or s.lstrip("+")).removeprefix(
            "refs/heads/").removeprefix("heads/")) for s in specs]
        here = (self.git("branch", "--show-current") or "").strip()
        if here and self.alone() and [d for _, d in pairs] == ["HEAD"]:
            pairs = [("HEAD", here)]  # git pushes HEAD to the branch of the same name
        targets, own = [dst for _, dst in pairs], gate.git_origin(cwd) in gate.origin_slugs(self.state["roots"][0])
        proven, unread = self.github() if own else (None, None)
        if unread and unread[0] == "rewrite":
            return unread
        default = self.default_branch() if own else (
            self.git("symbolic-ref", "--short", "refs/remotes/origin/HEAD") or "").strip().removeprefix("origin/")
        if (force or lease or "--mirror" in rest) and any(t in ("main", "master", default) for t in targets):
            return "never", "it force-pushes the main branch. Push a new commit or a revert instead"
        here = here or "<branch>"
        if any(a.startswith(("--receive-pack", "--exec", "--repo")) for a in rest) or {"--all", "--mirror", "--branches"} & set(rest):
            return "rewrite", f"push one named branch: `git push -u origin {here}`"
        if not remote or (not specs and "--tags" not in rest) or any(t in ("HEAD", "@") for t in targets) \
                or any(re.search(r"[$`*?\[{~^]", s) for s in specs):
            return "rewrite", f"name the remote and the branch: `git push {'--force-with-lease' if lease else '-u'} origin {here}`"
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
            plain_specs = [f"{s}:{d}" if s != d else d for s, d in pairs]
            return None if gate.task_branch_push([remote, *plain_specs], cwd) else (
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
        held = self.review_tag_deploy(names, [s for s, _ in pairs] + (names if "--tags" in rest else []))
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
        held = self.freed()
        if held:
            return held
        if len(refs) > 20:
            return "rewrite", "push the tags by name, a few at a time"
        if any(self.listed_prod("tag", n) for n in names):
            return "production", "the project facts list that tag as a production release"
        read, triggered = True, None
        for ref in dict.fromkeys([*refs, "HEAD", "refs/remotes/origin/HEAD"]):
            files = self.git("ls-tree", "-r", "--full-tree", "--name-only", ref, "--", ".github/workflows")
            read = read and (files is not None or ref == "refs/remotes/origin/HEAD")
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
            if verb == "token" or (verb == "status" and (any(a.startswith("--show-token") for a in args)
                                                         or "t" in gate.short_flags(args))):
                return "never", SECRET_HINT.format(what="a sign-in token")
            return None if verb in ("status", "") else ("irreversible", "it changes the GitHub sign-in")
        if group == "config" and any("token" in a for a in args):
            return "never", SECRET_HINT.format(what="a sign-in token")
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
            tags = pos[2:3] + gate.option_values(args, ("--tag",))
            refs = [t for t in tags if gate.has_ref(cwd, f"refs/tags/{t}")]
            for target in gate.option_values(args, ("--target",)):
                refs.append(target if re.fullmatch(r"[0-9a-f]{7,64}", target) else f"refs/remotes/origin/{target}")
            return self.review_tag_deploy(tags, refs) if pos[2:3] else ("rewrite", "name the tag: `gh release create <tag>`")
        if group == "release" and verb == "upload":
            return ("irreversible", "--clobber replaces a published file") if any(a.startswith("--clobber") for a in args) \
                else self.freed()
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
            return "rewrite", "push the branch, then name it: " + self.form("create").replace(
                "<branch>", here, 1)
        if verb == "edit":
            bases = self.gate.option_values(args, ("--base", "-B"))
            if bases or "B" in flags:
                return self.proof(approvals.prove_branches_non_prod, bases or ["?"], self.cwd, self.env,
                                  self.lead_payload()) or self.freed()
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
        (re.compile(r"/pulls/[^/]+/merge/*$|/merges/*$|/ccr/auto_merge/*$"), "merge"),
        (re.compile(r"/pulls/[^/]+/update-branch/*$"), "update-branch"),
        (re.compile(r"/pulls/*$"), "create"), (re.compile(r"/pulls/[^/]+/*$"), "edit"),
        (re.compile(r"/actions/workflows/[^/]+/dispatches/*$"), "dispatch"),
        (re.compile(r"/actions/(?:runs|jobs)/[^/]+/rerun"), "rerun"),
        (re.compile(r"/git/(?:refs|commits|trees|blobs|tags)|/contents/"), "`git commit`, then `git push -u origin <branch>`"),
        (re.compile(r"/releases$"), "`gh release create <tag>`"),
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
        flags, endpoint = call
        overrides = "method" in endpoint.partition("?")[2].lower() or any(n == "--header" and "method" in v.lower() for n, v in flags)
        found = None if overrides else gh_rest.read(gate, rest)
        if found and not found[1]:
            return self.review_rest(found[0], env)
        if gate.gh_api_rule(rest, env, cwd, state) is None:
            return None
        methods = [v for n, v in flags if n == "--method"]
        method = (methods[-1] if methods else "POST").upper()
        path = re.sub(r"^https?://api\.github\.com", "", re.split(r"[?#]", endpoint, maxsplit=1)[0], flags=re.I).lstrip("/")
        if path.lower() == "graphql":
            return self.freed() if self.review_mutation(rest) else (
                "rewrite", "GraphQL is refused in a cloud session: use the REST path for it, `gh api repos/<owner>/<repo>/...`"
                if gh_rest.cloud() else "the gate cannot tell which repository a GraphQL mutation reaches: use the gh command for "
                                        "it (`gh pr`, `gh issue`, `gh project`, ...)")
        if overrides:
            return "rewrite", "name the method with -X, not with an override header or parameter"
        if gate.gh_api_repo_rule(endpoint, method, env, cwd, "".join(v for n, v in flags if n == "--hostname")):
            return "irreversible", self.ELSEWHERE
        if found:
            return "rewrite", f"{found[1]}. The form that goes: {self.form(found[0].name, rest=True)}"
        if method == "POST" and (self.API_REVIEW.fullmatch(path) or self.API_CANCEL.fullmatch(path)):
            return self.freed()
        if method == "DELETE" or self.API_OUTSIDE.search(path):
            return "irreversible", "it deletes something on GitHub or changes who and what can reach the repository"
        for pattern, form in self.API_REWRITES:
            if pattern.search(path):
                return "rewrite", f"use the form the gate can check: {form if ' ' in form else self.form(form, rest=True)}"
        return "production", "it changes repository settings through the API"

    ELSEWHERE = "it writes to a repository outside this project, or one the gate cannot read from the path"

    def review_rest(self, form, env):
        """The REST form of a gh command, read exactly (gh_rest.py): the verdict of that command."""
        gate, op = self.gate, form.op
        if gate.rest_foreign(form, env, self.cwd):
            return "irreversible", self.ELSEWHERE
        if op.name == "auto-merge":
            return "rewrite", f"auto-merge merges later, when nobody checks what is merged. Wait for the checks, then use {self.form('merge')}"
        if op.proof:
            return self.judged(deploy=op.name == "dispatch")
        if op.name == "resolve":
            return self.freed()
        return self.review_pr(form.words[1], form.words[2:]) if form.words[0] == "pr" else None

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
        flags = self.gate.short_flags(self.args)
        if not (flags & {"r", "R"} or any(len(a) > 2 and "--recursive".startswith(a) for a in self.args)):
            return None
        if re.search(r"\b(?:cd|pushd|popd)\b", self.state.get("text", "")):
            return "rewrite", "give rm absolute paths, with no cd before it"
        targets = [a for a in self.args if a == "-" or not a.startswith("-")]
        if not targets:
            return "rewrite", "name each folder literally: `rm -rf <abs path>`"
        for target in targets:
            folder, _, last = target.rpartition("/")
            if re.search(r"[$`{]", target) or re.search(r"[*?\[]", folder):
                return "rewrite", "name each folder literally, with no variable: `rm -rf <abs path>`"
            if self.gate.under_tmp(target, self.cwd):
                continue
            found = glob.glob(os.path.join(self.cwd, target)) if re.search(r"[*?\[]", last) else [target]
            held = next(filter(None, map(self.review_removal, found[:200])), None) or (
                ("save", "it deletes too many entries to check") if len(found) > 200 else None)
            if held:
                return held
        return self.freed() if self.gate.rm_rule(self.args, self.cwd) else None

    def review_find(self):
        """-exec is scanned by gate.py. -delete goes only with a name or path filter."""
        if "-delete" in self.args and not {"-name", "-iname", "-path", "-regex", "-empty"} & set(self.args):
            return "save", "it deletes whole folders. Use `rm -rf <abs path>`, which can be checked"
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
        why = self.gate.docker_rule("docker" if self.name == "podman" else self.name, self.args)
        if why == self.gate.LOCAL:
            return "irreversible", "it deletes stored data with no backup. Leave the volumes: drop -v and --volumes"
        if why:
            return self.listed_command("it pushes an image to a registry a deploy may read")
        env = self.gate.effective_env(self.assigns)
        hosts = self.gate.option_values(self.args, ("-H", "--host")) + [env.get("DOCKER_HOST", "")]
        held = self.review_container_command()
        if held:
            return held
        top = self.gate.positionals(self.args, self.gate.DOCKER_ARGS)[:2]
        if (top[:1] in (["stack"], ["swarm"], ["service"]) and not set(top[1:]) & {"ls", "ps", "logs", "inspect", "services"}) or (
                "build" in self.args and any(a.startswith("--push") or re.search(r"type=registry|push=true", a)
                                             for a in self.args)) or top == ["context", "use"]:
            return self.listed_command("it changes a shared registry or a swarm")
        remote = any(h and not h.startswith("unix://") for h in hosts) or env.get("DOCKER_CONTEXT") \
            or self.gate.option_values(self.args, ("--context",)) or "-c" in self.args[:1]
        pos = [p for p in self.gate.positionals(self.args, self.gate.DOCKER_ARGS) if p != "compose"]
        if remote and pos[:1] and not DOCKER_READS & set(pos[:2]) and pos[0] not in ("exec", "context"):
            return "production", "it changes containers on another machine"
        return None

    CONTAINER_VALUES = {"--name", "-e", "--env", "--env-file", "-v", "--volume", "--mount", "-w", "--workdir", "-p", "--publish",
                        "--network", "--net", "-u", "--user", "--platform", "--entrypoint", "-l", "--label", "-m", "--memory",
                        "--cpus", "--add-host", "-h", "--hostname", "--restart", "--pull", "--gpus", "--ulimit", "--index"}

    def review_container_command(self):
        """`docker run <image> <command>`: the image may itself be a known tool (hashicorp/terraform:1.5), else its command
        is judged like one of this machine."""
        gate, args = self.gate, self.args
        run = next((k for k, a in enumerate(args) if a in ("run", "exec")), None)
        if run is None:
            return None
        k = run + 1
        while k < len(args) and args[k].startswith("-"):
            k += 2 if args[k] in self.CONTAINER_VALUES else 1
        image = os.path.basename(args[k]).partition(":")[0].partition("@")[0] if k < len(args) else ""
        tool = gate.NO_WAIT_ALIASES.get(image, image)
        inner = args[k + 1:]
        words = [tool, *inner] if tool in CLOUD | {"terraform", "tofu", "gh"} else inner
        if words and words[0] == image and words[1:2] == [tool]:
            words = words[1:]
        while words and words[0].startswith("-"):
            words = words[1:]
        env = [a for a in gate.option_values(args[run:k], ("-e", "--env")) if gate.ASSIGNMENT.match(a)]
        found = gate.check_words([*env, *words], [], False, [], self.inner_context(), gate.MAX_DEPTH - 1) if words else []
        # the container has its own files: only what reaches outside it counts
        found = [f for f in found if gate.command_name(f[1].split()[0] if f[1].split() else "") not in ("rm", "git", "find")]
        return self.first_held(found)

    def first_held(self, found):
        if not found:
            return None
        kind, _, text = found[0]
        return (kind, text) if kind in HELD else from_ask(self.gate, text, self.state.get("text", ""))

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
        if self.name == "firebase" and self.args[:1] == ["emulators:exec"]:  # runs its argument next to local emulators
            inner = [f for a in self.args[1:] if not a.startswith("-")
                     for f in self.gate.scan(a, self.inner_context(), self.gate.MAX_DEPTH - 1)]
            if not inner:
                return None
            return (inner[0][0], inner[0][2]) if inner[0][0] in HELD else from_ask(self.gate, inner[0][2], "")
        if cloud_local(self.name, self.args, self.gate):
            return None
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
        read = read_curl(self.args) if self.name == "curl" else read_wget(self.args) if self.name == "wget" \
            else read_httpie(self.args, self.piped)
        if read is None:
            return "rewrite", "use only common options, written in full: `curl -sS -X POST <url> -H ... -d ...`, one URL per call"
        sends, urls = read
        if not sends:
            return None
        remote = [h for h in map(url_host, urls or ["?"]) if h == "?" or not (self.gate.is_local_host(h) or h in LOCAL_HOSTS)]
        if not remote:
            return None
        if GITHUB_HOSTS & set(remote):
            return "rewrite", GITHUB_HTTP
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
        if self.name in ("source", ".") and self.args:
            words = self.args
            name = os.path.basename(words[0])
        if self.name in self.gate.SHELLS and any(re.fullmatch(r"-[a-z]*n[a-z]*", a) for a in self.args[:1]):
            return None  # bash -n only checks the syntax
        script = "/" in words[0] and not words[0].startswith(("/usr/bin/", "/bin/")) or words is not self.words \
            or re.search(r"\.(?:sh|bash|zsh|py|js|ts|rb)$", name)
        if self.gate.PYTHON.fullmatch(name) or name in ("node", "ruby", "deno", "tsx", "ts-node"):
            rest = [a for a in words[1:] if not a.startswith("-")]
            if not rest or not re.search(r"\.\w{2,3}$", rest[0]):
                return None
            words, name, script = rest, os.path.basename(rest[0]), True
        if not script and name not in RUNNERS:
            return None
        flags = {"-w", "--workspace", "--prefix", "--cwd", "-C", "--dir", "--filter", "-F", "-f", "--file", "-j"}
        tasks = self.gate.positionals(words[1:words.index("--")] if "--" in words else words[1:], flags)
        target = name if script else " ".join(w for w in tasks if "=" not in w)
        text = " ".join([name, *(w.rpartition("=")[2] for w in words[1:])])
        parts = [target] if script else [t for t in tasks if "=" not in t]  # `make lint deploy` runs two tasks
        deploys = [t for t in parts if DEPLOY_WORD.search(t) and (
            JOINS.search(t) or PROD_WORD.search(t) or not REPORT_WORD.search(t))]
        if not deploys and PROD_WORD.search(target) and not (HARMLESS_WORD.search(target) or DEV_WORD.search(target)
                                                             or "reload" in target):
            return self.listed_command("its name says production")
        others = [w if NEGATED.match(w) else w.rpartition("=")[2] for w in words[1:] if script or w not in tasks or "=" in w]
        others = [w for i, w in enumerate(others) if not NEGATED.match(w) and not (i and re.fullmatch(NEGATED_FLAG, others[i - 1]))]
        aimed = all(says_dev(t) for t in deploys) or any(DEV_WORD.search(w) for w in others)
        if not deploys or (aimed and not PROD_WORD.search(text)):
            return None
        return self.listed_command("its name says it deploys, and nothing says it is a dev target")


XARGS_HINT = "xargs adds words the gate cannot see. Run the command once per item, with the item written out"
XARGS_GIT = {"add", "log", "show", "diff", "blame", "ls-files", "grep", "check-ignore"}


def xargs_held(name, args):
    """True when words read at run time could pick what this command does."""
    if name == "git":
        return not args or args[0] not in XARGS_GIT
    return name in CLOUD | HTTP_TOOLS | {"rm", "gh", "terraform", "tofu", "docker", "podman", "ssh", "scp", "rsync", "env", "sudo",
                                         "bash", "sh", "zsh", "dash", "ksh", "fish", "eval", "psql", "mysql", "redis-cli"}


def review(gate, name, args, words, assigns, cwd, state, **shell):
    return Review(gate, name, args, words, assigns, cwd, state, **shell).run()


# ---- MCP tools: the ways around the Bash gate ----------------------------------------------------------------------------

# Claude's own session tools, by exact server name. Connectors (`mcp__claude_ai_<Service>__...`) are not on the list.
MCP_OWN = re.compile(r"mcp__(?:claude-code-remote|claude-artifacts|claude-in-chrome|Claude_Browser|Claude_in_Chrome|ccd_\w+?|cowork"
                     r"|ide|remote-devices|computer-use|visualize|scheduled-tasks)__(?!.*__)")
MCP_GIT_HELD = {"merge", "push", "contents", "file", "files", "workflow", "run", "trigger", "rerun", "repository", "fork",
                "secret", "release", "auto", "delete", "ref", "refs", "tag", "deployment", "project", "protection"}
MCP_READ = {"get", "list", "search", "read", "fetch", "find", "describe", "view", "download"}
MCP_PRODUCTION = {"deploy", "redeploy", "deployment", "promote", "rollback", "migration", "migrate", "restore", "pause", "apply",
                  "publish", "merge", "push", "exec", "scale", "reset", "restart", "reboot", "terminate", "drop"}
MCP_OUTSIDE = {"send", "reply", "forward", "delete", "trash", "share", "invite", "pay", "charge", "refund", "transfer",
               "purchase", "post", "remove", "respond", "cancel"}
MCP_COMMAND_KEYS = ("command", "cmd", "script", "cli_command", "args")
SQL_START = "select|insert|update|delete|drop|alter|create|truncate|grant|revoke|merge|copy|call|do|with|begin|set|vacuum|/\\*|--"
MCP_SQL_KEYS = ("sql", "statement", "query")


def name_words(text):
    return {w.lower() for w in re.findall(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", text)}


def review_mcp(gate, tool, tool_input, cwd):
    """(class, text) for an MCP tool that would do what the Bash gate holds, else None."""
    if MCP_OWN.match(tool):
        return None
    server, _, action = tool.partition("mcp__")[2].rpartition("__")
    words = name_words(action)
    first = (re.findall(r"[A-Za-z]+?(?=[A-Z_-]|$)", action) or [""])[0].lower()
    reads = first in MCP_READ or action.endswith(("_read", "_list", "_get"))
    for key in MCP_COMMAND_KEYS:
        value = tool_input.get(key)
        if isinstance(value, list):  # {"command": "gcloud", "args": [...]}, or run_gcloud_command {"args": [...]}
            value = shlex.join(map(str, value))
        if isinstance(value, str) and key != "args" and isinstance(tool_input.get("args"), list):
            value += " " + shlex.join(map(str, tool_input["args"]))
        if isinstance(value, str) and key == "args":
            tool_name = next((w for w in re.split(r"[_-]", action) if w in CLOUD | {"terraform", "git", "gh"}), "")
            value = f"{tool_name} {value}" if tool_name and not value.startswith(tool_name) else value
        if isinstance(value, str) and not reads:
            state = {"env_loaded": False, "remote": False, "text": value, "payload": {}, "cache": {},
                     "no_wait": approvals.no_wait_facts(cwd), "roots": [str(r) for r in gate.factory_roots(cwd)]}
            found = gate.scan(value, (cwd, "", state))
            if found:
                return (found[0][0], found[0][2]) if found[0][0] in HELD else from_ask(gate, found[0][2], value)
    text = next((tool_input[k] for k in MCP_SQL_KEYS if isinstance(tool_input.get(k), str)), "")
    if words & {"sql", "statement"} or (words & {"query", "execute"} and re.match(r"\s*(?:%s)\b" % SQL_START, text, re.I)):
        reads_only = gate.sql_read_only(text)
        return None if reads_only or (not text and reads) else ("production", "it can change data on a live service")
    if re.search(r"github|gitlab|gitea|bitbucket", server, re.I):
        owner = tool_input.get("owner")
        if reads:
            return None
        if isinstance(owner, str) and gate.other_owner(owner, cwd):
            return "irreversible", "it writes to a repository outside this project's owner"
        if words & MCP_GIT_HELD or (action == "update_pull_request" and tool_input.get("base")):
            return "rewrite", "use `git` or `gh api repos/<owner>/<repo>/...` in a Bash call, so the gate can check the target"
        return None
    if reads:
        return None
    if words & MCP_PRODUCTION:
        return "production", "it can change a live service"
    if words & MCP_OUTSIDE:
        return "irreversible", "it sends a message, shares or deletes something outside the project"
    if (first == "call" and "aws" in words) or ("mongo" in server.lower() and first in ("update", "insert", "rename")) \
            or ("terraform" in server.lower() and "run" in words):
        return "production", "it can change a live service"
    return None


# ---- the answer --------------------------------------------------------------------------------------------------------

UNPARSED_HINT = ("the gate cannot read this form. Write one plain command per Bash call: literal values instead of $VAR, "
                 "$(...), wildcards, loops, xargs or pipes into a shell; put long text in a file with the Write tool and pass "
                 "it with {text_file}")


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
        if fixed and gh_rest.cloud() and re.search(r"\bgh\s+(?:pr|issue|label|project|repo)\b", fixed):
            fixed = None  # refused in a cloud session: the hint and the tail name the REST form
        return "rewrite", f"run instead, one call each: {fixed}"[:600] if fixed else UNPARSED_HINT.replace(
            "{text_file}", "`-F body=@<file>`" if gh_rest.cloud() else "--body-file")
    if why == gate.UNQUOTED:
        return "rewrite", why.partition(" (contract")[0]
    return "production", why


TEXT_LIMIT = 2000  # what the scrub and the link search read: their patterns are too slow for a huge command
VALUE_COMMANDS = re.compile(  # these carry a value that may be a secret: only the program, the verb and the name are kept
    r"\b(?:secrets?\s+(?:set|put|import|create|versions\s+add)|secrets?:set|variables?\s+(?:set|--set)|configure\s+set|config:set|env\s+add|env:set|config\s+set|docker\s+login)\b")
SECRET_WORD = r"(?:pass(?:word|wd|phrase)?|pwd|token|secret|api-?_?key|access-?_?key|(?<!-)auth|credentials?|private-?_?key|sig|signature)"
SCRUBS = tuple((re.compile(pattern, re.I | re.S), new) for pattern, new in (
    (r"(://[^/\s:@]*:)[^@\s/]+@", r"\1[hidden]@"), (r"(https?://hooks\.[^/\s]+/)[^\s'\"]+", r"\1[hidden]"),
    (r"((?:authorization|cookie|x-[\w-]+)\s*:\s*)(?:(?:bearer|basic|token)\s+)?[^\s'\"]+", r"\1[hidden]"),
    (r"(\bcurl\b.{0,400}?\s(?:-(?-i:u|b)|--user|--cookie)[ =]?)(?:'[^']*'|\"[^\"]*\"|\S+)", r"\1[hidden]"),
    (r"([\"']?[\w.-]{0,40}" + SECRET_WORD + r"[\w.-]{0,20}[\"']?\s?[=:]\s?)(?:'[^']*'|\"[^\"]*\"|[^\s&'\"}]+)", r"\1[hidden]"),
    (r"((?<![\w-])--?[\w-]{0,30}" + SECRET_WORD + r"[\w-]{0,20}[ =])(?!-)(?:'[^']*'|\"[^\"]*\"|\S+)", r"\1[hidden]"),
    (r"(--(?:set|set-env-vars|update-env-vars|set-secrets|otp)[ =]|\bsshpass\s+-p\s?|\bpsql\b.{0,200}?\s-W\s?)"
     r"(?:'[^']*'|\"[^\"]*\"|\S+)", r"\1[hidden]"),
    (r"((?:^|[;&|]\s*|\bexport\s+|\[hidden\]\s+)\w{1,60}=)(?:'[^']*'|\"[^\"]*\"|[^\s;&|]+)", r"\1[hidden]"),
    (r"(--from-literal[ =]\S+?=|--secret-string[ =])(?:'[^']*'|\"[^\"]*\"|\S+)", r"\1[hidden]"),
    (r"(\b(?:mysql|mariadb|mysqladmin|twine|redis-cli)\b.{0,200}?\s-[pa]\s?)(?:'[^']*'|\"[^\"]*\"|\S+)", r"\1[hidden]"),
))


def scrubbed(text):
    """The command with values that may be secret hidden: the inbox and the log are plain files. A command that sets a
    secret or a variable is cut after the name, and what is piped into it is dropped."""
    cut = len(text) > TEXT_LIMIT
    text = text[:TEXT_LIMIT]
    sets = VALUE_COMMANDS.search(text)
    if sets:
        start = max(text.rfind(c, 0, sets.start()) for c in "|;&\n") + 1
        name = re.match(r"\s+[\w.-]+", text[sets.end():])
        env = re.search(r"\s(?:--env|-e)[ =]\s?[\w.-]+", text[sets.end():])
        text = text[start:sets.end()].strip() + (name[0] if name else "") + (env[0] if env else "") + " [value hidden]"
        text = re.sub(r"^(?:\w+=\S+\s+)+", "", text)
    for pattern, new in SCRUBS:
        text = pattern.sub(new, text)
    for pattern in (TOKEN, GOOGLE_API_KEY, re.compile(r"\beyJ[\w-]{10,}\.[\w.-]+")):
        text = pattern.sub("[hidden]", text)
    return text + (" [cut]" if cut else "")


def link_for(gate, command, cwd):
    """The GitHub page where the owner can act on this command."""
    slug = gate.git_origin(cwd) or next(iter(gate.origin_slugs(cwd)), "")
    if not slug:
        return ""
    base, command = f"https://github.com/{slug}", command[:TEXT_LIMIT]
    pull = re.search(r"\bgh\b[^\n;|&]{0,200}?\b(?:pr\s+\w[\w-]*\s+(?:https://github\.com/[\w./-]+/pull/)?|repos/[\w.-]+/[\w.-]+/pulls/)(\d+)",
                     command)
    workflow = re.search(r"\bgh\b[^\n;|&]{0,200}?\b(?:workflow\s+run\s+|actions/workflows/)([\w.-]+)", command)
    return f"{base}/pull/{pull[1]}" if pull else f"{base}/actions/workflows/{workflow[1]}" if workflow else base


def record(gate, kind, command, why, cwd, roots, session):
    """Best effort: a production command goes to the owner inbox, an irreversible one to the skipped list."""
    script = Path(__file__).resolve().parents[1] / "scripts" / "owner-inbox"
    verb, tag = ("add", "[prod]") if kind == "production" else ("skip", "[skipped]")
    argv = [sys.executable, str(script), verb, "--project", str(roots[0]), "--tag", tag,
            f"--text={scrubbed(command)}", f"--why={why}", f"--link={link_for(gate, command, cwd)}",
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
    lines = "; ".join(f"`{scrubbed(what)[:160]}`: {text}" for _, what, text in held if _ == kind)
    tail = TAIL[kind]
    if kind == "rewrite" and gh_rest.cloud() and any(re.search(r"\b(?:gh|github)\b", f"{what} {text}") for _, what, text in held):
        tail += CLOUD_TAIL
    if not filed:
        tail += " Filing it failed: write the exact command into status.md yourself."
    return f"Software Factory gate (Approvals: no-wait) [{kind}] {lines}. {tail}"
