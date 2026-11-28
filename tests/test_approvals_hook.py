"""Tests for the prod-only approvals hook (approvals.py) and the asks gate.py keeps beside it (T-022).

The fixture is a throwaway factory project (a git repo with an origin ref and committed facts), plus fake `gh`,
`terraform` and `tofu` programs on PATH in a folder outside the project. No network, no real cloud tools.
"""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import warnings
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
HOOKS = ROOT / "plugin" / "hooks"
FIXTURES = ROOT / "tests" / "fixtures" / "tfplan"
sys.path.insert(0, str(HOOKS))

import approvals  # noqa: E402
import gate  # noqa: E402

FACTS = "docs/architecture/project-facts.md"
# Variables the hooks read, blanked so the developer's own environment cannot change a verdict.
BLANK_ENV = dict.fromkeys(("PGHOST", "PGHOSTADDR", "PGSERVICE", "MYSQL_HOST", "DATABASE_URL", "GH_REPO", "GH_HOST",
                           "DOCKER_HOST", "DOCKER_CONTEXT", "TF_CLI_ARGS", "TF_CLI_ARGS_apply", "TF_DATA_DIR",
                           "TF_WORKSPACE", "CLAUDE_PROJECT_DIR", "TMPDIR", "GH_CONFIG_DIR", "XDG_CONFIG_HOME",
                           "FAKE_GH_SLEEP", "FAKE_GH_FAIL", "FAKE_GH_CONTENTS_FAIL", "FAKE_GH_CONTENTS_SLEEP",
                           "FAKE_GH_DEFAULT_FAIL", "FAKE_GH_SOCKET", "FAKE_GH_SOCKET_FAIL", "FAKE_GH_LOG",
                           "FAKE_GH_LISTING_FAIL", "FAKE_TF_LOG", "FAKE_TF_SWAP_FROM", "FAKE_TF_SWAP_TO",
                           "FAKE_TF_SHOW_FAIL"), "")
DEFAULT_PROD = "branch:main, tag:*, dir:infra/prod, workspace:prod"
DEFAULT_NONPROD = "branch:dev, branch:*, dir:infra/dev, workspace:dev"
MERGE = "gh pr merge 12 --squash --match-head-commit abc123"
APPLY = "terraform -chdir=infra/dev apply tfplan"
MAIN_TF = (FIXTURES / "main.tf").read_text()  # the code the golden dev and override plans were made from
LOCK = ".terraform.lock.hcl"
DEV_CONFIG = {"path": "dev.tfstate", "workspace_dir": None}
NO_DELETE_PLAN = {"resource_changes": [{"change": {"actions": ["no-op"]}}, {"change": {"actions": ["update"]}}]}
# FAKE_GH_SOCKET and FAKE_GH_SOCKET_FAIL name the exact `config get` argument string that prints a socket or fails.
FAKE_GH = """#!/bin/sh
[ -n "$FAKE_GH_LOG" ] && printf '%s\\n' "$*" >> "$FAKE_GH_LOG"
[ -n "$FAKE_GH_SLEEP" ] && exec sleep "$FAKE_GH_SLEEP"
[ -n "$FAKE_GH_FAIL" ] && exit 1
if [ "$1 $2" = "config get" ]; then
  [ "$*" = "$FAKE_GH_SOCKET_FAIL" ] && exit 1
  [ "$*" = "$FAKE_GH_SOCKET" ] && echo /tmp/s
  exit 0
fi
if [ "$1 $2" = "pr view" ]; then cat "$FAKE_GH_JSON"; exit 0; fi
if [ "$1" = "api" ]; then
  case "$*" in
    *contents/docs/architecture/project-facts.md*)
      [ -n "$FAKE_GH_CONTENTS_FAIL" ] && exit 1
      [ -n "$FAKE_GH_CONTENTS_SLEEP" ] && exec sleep "$FAKE_GH_CONTENTS_SLEEP"
      cat "$FAKE_GH_FACTS"; exit 0;;
    *contents*)
      [ -n "$FAKE_GH_LISTING_FAIL" ] && exit 1
      for arg; do case "$arg" in repos/*) endpoint=$arg;; esac; done
      folder=${endpoint#*/contents}; folder=${folder%%\\?*}; folder=${folder#/}
      key=$(printf '%s' "${folder:-.}" | tr '/' '_')
      [ -f "$FAKE_GH_LISTINGS/$key.json" ] || exit 1
      cat "$FAKE_GH_LISTINGS/$key.json"; exit 0;;
    *)
      [ -n "$FAKE_GH_DEFAULT_FAIL" ] && exit 1
      cat "$FAKE_GH_DEFAULT"; exit 0;;
  esac
fi
echo "unexpected: $*" >&2
exit 1
"""
# Logs its argv and the sha256 of the plan path `show` got; FAKE_TF_SWAP_FROM/TO copy a file during `show`.
FAKE_TF = "#!" + sys.executable + """
import hashlib, os, shutil, sys
args, log = sys.argv[1:], os.environ.get("FAKE_TF_LOG")
def note(line):
    if log:
        with open(log, "a") as out:
            out.write(line + "\\n")
note(" ".join(args))
if args[1:3] != ["show", "-json"]:
    sys.exit(1)
with open(args[-1], "rb") as plan:
    note("sha256 " + args[-1] + " " + hashlib.sha256(plan.read()).hexdigest())
if os.environ.get("FAKE_TF_SWAP_FROM"):
    shutil.copy(os.environ["FAKE_TF_SWAP_FROM"], os.environ["FAKE_TF_SWAP_TO"])
if os.environ.get("FAKE_TF_SHOW_FAIL"):
    sys.exit(1)
with open(os.environ["FAKE_TF_JSON"]) as shown:
    sys.stdout.write(shown.read())
"""


def pr_view(**changes):
    view = {"baseRefName": "dev", "url": "https://github.com/o/r/pull/12", "isDraft": False,
            "statusCheckRollup": [{"__typename": "CheckRun", "status": "COMPLETED", "conclusion": "SUCCESS"}],
            "headRefName": "feature/x", "headRefOid": "abc123", "isCrossRepository": False,
            "files": [{"path": "src/app.py"}], "changedFiles": 1}
    view.update(changes)
    return view


def varint(number):
    out = b""
    while number > 0x7F:
        out, number = out + bytes([number & 0x7F | 0x80]), number >> 7
    return out + bytes([number])


def pb_field(number, payload, wire=2):
    """One protobuf field: a varint value (wire 0) or length-delimited bytes (wire 2)."""
    key = varint(number << 3 | wire)
    return key + (varint(payload) if wire == 0 else varint(len(payload)) + payload)


def mp(value):
    """msgpack for the values a backend config holds: None, bool, small int, short str, list, dict."""
    if value is None:
        return b"\xc0"
    if isinstance(value, bool):
        return b"\xc3" if value else b"\xc2"
    if isinstance(value, int):
        return bytes([value])
    if isinstance(value, str):
        raw = value.encode()
        return bytes([0xA0 | len(raw)]) + raw
    if isinstance(value, list):
        return bytes([0x90 | len(value)]) + b"".join(mp(item) for item in value)
    return bytes([0x80 | len(value)]) + b"".join(mp(key) + mp(item) for key, item in value.items())


def golden_entries(name="dev"):
    """The tfconfig entries of a golden plan, as (entry name, bytes)."""
    with zipfile.ZipFile(FIXTURES / f"{name}.tfplan") as archive:
        return [(entry, archive.read(entry)) for entry in archive.namelist() if entry.startswith("tfconfig/")]


def golden_tfplan(name="dev"):
    with zipfile.ZipFile(FIXTURES / f"{name}.tfplan") as archive:
        return archive.read("tfplan")


def zip_bytes(entries):
    """A zip from (name, bytes) pairs; a repeated name makes a duplicate entry, as a forged plan could."""
    buffer = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(buffer, "w") as archive:
        warnings.simplefilter("ignore")  # zipfile warns about a duplicate name; making one on purpose is the point
        for name, data in entries:
            archive.writestr(name, data)
    return buffer.getvalue()


def build_plan(backend_type="local", config_msgpack=None, workspace="default", extra_fields=b"", backend_extra=b"",
               version=3, backend=True, tfplan=None, entries=(), tfconfig=None):
    """A saved-plan zip (bytes): the golden dev tfconfig snapshot (or `tfconfig` entries) plus a hand-encoded
    `tfplan` record."""
    config = mp(DEV_CONFIG) if config_msgpack is None else config_msgpack
    record = pb_field(1, version, wire=0)
    if backend:
        body = pb_field(1, backend_type.encode()) + pb_field(2, pb_field(1, config)) + pb_field(3, workspace.encode())
        record += pb_field(13, body + backend_extra)
    record += extra_fields
    snapshot = golden_entries() if tfconfig is None else tfconfig
    return zip_bytes([*snapshot, ("tfplan", record if tfplan is None else tfplan), *entries])


def module_entries(root_files, modules=(), children=None):
    """tfconfig entries: the manifest (the root record plus `modules`), the root files and {key: {name: bytes}}."""
    records = [{"Key": "", "Dir": "."}, *modules]
    entries = [("tfconfig/modules.json", json.dumps(records).encode())]
    entries += [(f"tfconfig/m-/{name}", data) for name, data in root_files.items()]
    for key, files in (children or {}).items():
        entries += [(f"tfconfig/m-{key}/{name}", data) for name, data in files.items()]
    return entries


def blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def golden_lock():
    with zipfile.ZipFile(FIXTURES / "dev.tfplan") as archive:
        return archive.read(".terraform.lock.hcl")


GOLDEN_LOCK = golden_lock()  # the lock bytes Terraform 1.16.6 wrote for the golden plans (header comment only)


def decision_of(result):
    """The permissionDecision a hook printed, or None for silence."""
    assert result.returncode == 0 and result.stderr == "", result.stderr
    if not result.stdout.strip():
        return None
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"]


def reason_of(result):
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


class FactsGrammarTests(unittest.TestCase):
    def parse(self, prod, nonprod, approvals_value="prod-only"):
        return approvals.parse_facts(f"- Approvals: {approvals_value}\n- Prod targets: {prod}\n"
                                     f"- Non-prod targets: {nonprod}\n")

    def test_note_grammar_is_accepted_and_commas_inside_backticks_are_kept(self):
        facts = self.parse("branch:main, tag:*, dir:infra/prod, workspace:prod, cmd:`./promote prod, now`",
                           "branch:*, dir:infra/dev, workspace:dev")
        self.assertIn(("cmd", "./promote prod, now"), facts.prod)
        self.assertEqual(facts.nonprod[0], ("branch", "*"))

    def test_prose_prod_targets_is_all_prod(self):
        with self.assertRaises(approvals.Prod):
            self.parse("main is prod, everything else is fine", "branch:*")

    def test_missing_nonprod_line_allows_nothing(self):
        with self.assertRaises(approvals.Prod):
            approvals.parse_facts("- Approvals: prod-only\n- Prod targets: branch:main\n")

    def test_unknown_kind_empty_value_and_approvals_all_are_prod(self):
        for prod, nonprod, value in (("repo:x", "branch:*", "prod-only"), ("branch:", "branch:*", "prod-only"),
                                     ("branch:main,", "branch:*", "prod-only"), ("branch:main", "cmd:`x`", "prod-only"),
                                     ("branch:main", "branch:*", "all")):
            with self.subTest(prod=prod, nonprod=nonprod, approvals=value), self.assertRaises(approvals.Prod):
                self.parse(prod, nonprod, value)

    def test_both_match_is_prod(self):
        facts = self.parse("branch:main", "branch:main, branch:*")
        self.assertFalse(approvals.is_non_prod(facts, "branch", "main"))

    def test_a_target_that_matches_nothing_is_prod(self):
        facts = self.parse("branch:main", "branch:dev")
        self.assertFalse(approvals.is_non_prod(facts, "branch", "other"))

    def test_glob_never_frees_a_shared_branch_but_a_literal_does(self):
        facts = self.parse("tag:*", "branch:*")
        self.assertFalse(approvals.is_non_prod(facts, "branch", "master", shared=True))
        self.assertTrue(approvals.is_non_prod(facts, "branch", "feature", shared=False))
        literal = self.parse("tag:*", "branch:main")
        self.assertTrue(approvals.is_non_prod(literal, "branch", "main", shared=True))


class SingleSimpleCommandTests(unittest.TestCase):
    def test_gate_and_approvals_share_one_predicate(self):
        self.assertIs(gate.single_simple_command, approvals.single_simple_command)

    def test_one_plain_command_gives_its_words(self):
        self.assertEqual(approvals.single_simple_command("gh pr merge 12 --body 'a; b'"),
                         ["gh", "pr", "merge", "12", "--body", "a; b"])

    def test_anything_compound_or_wrapped_is_not_simple(self):
        for text in ("cd ../x && gh pr merge 12", "echo 12 | xargs gh pr merge", "GH_REPO=o/r gh pr merge 12",
                     "sudo gh pr merge 12", "env gh pr merge 12", "gh pr merge 12; ls", "gh pr merge $(echo 12)",
                     "gh pr merge `echo 12`", "gh pr merge $N", "gh pr merge 12 > out.txt", "gh pr merge 12\nls",
                     "cat <<EOF\nx\nEOF", "gh pr merge 'unclosed", "", "   "):
            with self.subTest(text=text):
                self.assertIsNone(approvals.single_simple_command(text))


class ProjectFixture(unittest.TestCase):
    """The project, the fake tools and the helpers that drive classify and both hooks."""

    @classmethod
    def setUpClass(cls):
        scratch = ROOT / ".software-factory-tmp"  # outside every temp root the hook excludes, unlike /tmp
        scratch.mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(dir=scratch, prefix="approvals-")
        cls.base = Path(os.path.realpath(cls.temp.name))
        cls.bin = cls.base / "bin"
        cls.bin.mkdir()
        for name, body in (("gh", FAKE_GH), ("terraform", FAKE_TF), ("tofu", FAKE_TF)):
            (cls.bin / name).write_text(body)
            (cls.bin / name).chmod(0o755)
        cls.project = cls.base / "project"
        cls.project.mkdir()
        cls.git("init", "-q", "-b", "main")
        cls.git("remote", "add", "origin", "https://github.com/o/r.git")
        for name, text in (("docs/factory/status.md", "# Status\n"), ("infra/dev/main.tf", MAIN_TF),
                           ("infra/prod/tfplan", "plan"), ("infra/prod/eu/tfplan", "plan")):
            (cls.project / name).parent.mkdir(parents=True, exist_ok=True)
            (cls.project / name).write_text(text)
        cls.git("add", "-A")
        cls.git("commit", "-q", "-m", "project")
        cls.view_file, cls.plan_file = cls.base / "view.json", cls.base / "plan.json"
        cls.facts_file, cls.default_file = cls.base / "facts.md", cls.base / "default.txt"
        cls.listings = cls.base / "listings"  # GitHub contents listings the fake gh serves, one JSON file per folder
        cls.listings.mkdir()
        cls.env = {**os.environ, **BLANK_ENV, "PATH": f"{cls.bin}{os.pathsep}{os.environ['PATH']}",
                   "CLAUDE_PROJECT_DIR": str(cls.project), "FAKE_GH_JSON": str(cls.view_file),
                   "FAKE_TF_JSON": str(cls.plan_file), "FAKE_GH_FACTS": str(cls.facts_file),
                   "FAKE_GH_DEFAULT": str(cls.default_file), "FAKE_GH_LISTINGS": str(cls.listings)}

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    @classmethod
    def git(cls, *args, cwd=None):
        config = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", "-C", str(cwd or cls.project), *config, *args], capture_output=True, text=True)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    def setUp(self):
        gate.LEX_BUDGET[0] = 5000
        approvals.CMD_ENTRIES.clear()
        patcher = mock.patch.object(approvals, "temp_roots", return_value=[])
        self.temp_roots = patcher.start()
        self.addCleanup(patcher.stop)
        dev = self.project / "infra" / "dev"
        for stale in (dev / ".terraform" / "environment", dev / "extra.tf", dev / "extra.tofu", dev / "main.tf.json",
                      dev / LOCK, *self.listings.iterdir()):
            if stale.is_symlink() or stale.exists():
                stale.unlink()
        (dev / "main.tf").write_text(MAIN_TF)
        self.install_golden(dev)
        self.serve_listing("infra/dev", {"main.tf": MAIN_TF.encode(), LOCK: GOLDEN_LOCK})
        self.default_file.write_text("main\n")
        self.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
        self.write_facts(f"- Approvals: prod-only\n- Prod targets: {DEFAULT_PROD}\n"
                         f"- Non-prod targets: {DEFAULT_NONPROD}\n")
        self.set_view(pr_view())
        self.plan_file.write_text(json.dumps(NO_DELETE_PLAN))

    def write_facts(self, working, github=None, local=None):
        """The facts as the work tree (`working`), as GitHub's default branch (`github`, served by the fake gh) and
        as the local origin ref (`local`, which the hook must never trust). Each defaults to `working`."""
        path = self.project / FACTS
        path.parent.mkdir(parents=True, exist_ok=True)
        github = working if github is None else github
        self.facts_file.write_text(github)
        path.write_text(github if local is None else local)
        self.git("add", FACTS)
        self.git("commit", "-q", "--allow-empty", "-m", "facts")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        path.write_text(working)

    def install_golden(self, directory, plan="dev", record="dev"):
        """Golden plan `plan` as `directory/tfplan` and golden init record `record` as DIR's `.terraform` record."""
        directory = Path(directory)
        shutil.copy(FIXTURES / f"{plan}.tfplan", directory / "tfplan")
        (directory / ".terraform").mkdir(exist_ok=True)
        shutil.copy(FIXTURES / f"{record}.terraform.tfstate", directory / ".terraform" / "terraform.tfstate")
        (directory / LOCK).write_bytes(GOLDEN_LOCK)

    def serve_listing(self, folder, files, raw=None):
        """GitHub's listing of the repo folder `folder` on the default branch: {name: bytes} as file entries with
        real blob ids, or `raw` text as the whole answer."""
        listing = [{"name": name, "path": f"{folder}/{name}", "type": "file", "size": len(data), "sha": blob_id(data)}
                   for name, data in files.items()]
        (self.listings / f"{folder.replace('/', '_')}.json").write_text(json.dumps(listing) if raw is None else raw)

    def write_plan(self, data, directory=None):
        """A built plan (zip bytes) as `tfplan` in DIR (infra/dev by default)."""
        (Path(directory or self.project / "infra" / "dev") / "tfplan").write_bytes(data)

    def snapshot_plan(self, files=None, manifest=True):
        """A plan whose `tfconfig/m-/` snapshot is `files` (the golden main.tf by default), with the dev backend."""
        files = {"main.tf": MAIN_TF.encode()} if files is None else files
        entries = [("tfconfig/modules.json", b'{"Modules":[]}')] if manifest else []
        entries += [(name if "/" in name else f"tfconfig/m-/{name}", data) for name, data in files.items()]
        self.write_plan(zip_bytes([*entries, ("tfplan", golden_tfplan())]))

    def facts_text(self, prod, nonprod, approvals_value="prod-only"):
        return f"- Approvals: {approvals_value}\n- Prod targets: {prod}\n- Non-prod targets: {nonprod}\n"

    def set_view(self, view):
        self.view_file.write_text(json.dumps(view))

    def worktree(self):
        """A new linked worktree inside the project folder, where Claude Code puts session worktrees."""
        path = self.project / ".claude" / "worktrees" / f"wt-{time.monotonic_ns()}"
        self.git("worktree", "add", "-q", "-b", path.name, str(path))
        return path

    def logged(self, name):
        """A fresh call log for the fake `gh` or `terraform`: (env to pass, a function that reads the lines)."""
        log = self.base / f"{name}-{time.monotonic_ns()}.log"
        return {f"FAKE_{name.upper()}_LOG": str(log)}, lambda: log.read_text().splitlines() if log.exists() else []

    def classify(self, command, cwd=None, env=None, payload=None):
        words = approvals.single_simple_command(command)
        return approvals.classify(words, str(cwd or self.project), {**self.env, **(env or {})}, payload or {})

    def assert_prod(self, command, **kwargs):
        verdict, reason = self.classify(command, **kwargs)
        self.assertEqual(verdict, "prod", f"{command}: {reason}")
        return reason

    def assert_non_prod(self, command, **kwargs):
        verdict, reason = self.classify(command, **kwargs)
        self.assertEqual(verdict, "non-prod", f"{command}: {reason}")

    def payload(self, command, cwd=None, **extra):
        return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd or self.project), **extra}

    def run_hook(self, hook, command, cwd=None, env=None, hooks_dir=HOOKS, **extra):
        return subprocess.run([sys.executable, str(hooks_dir / hook)], input=json.dumps(self.payload(command, cwd, **extra)),
                              capture_output=True, text=True, env={**self.env, **(env or {})}, timeout=60)

    def gate_says(self, command, **kwargs):
        return decision_of(self.run_hook("gate.py", command, **kwargs))

    def approvals_says(self, command, **kwargs):
        return decision_of(self.run_hook("approvals.py", command, **kwargs))


class MergeAllowTests(ProjectFixture):
    def test_the_allowed_merge_prints_allow_and_gate_prints_nothing(self):
        self.assertEqual(self.approvals_says(MERGE), "allow")
        self.assertIsNone(self.gate_says(MERGE))

    def test_base_main_prints_nothing_and_gate_asks_naming_main(self):
        self.set_view(pr_view(baseRefName="main"))
        self.assertIsNone(self.approvals_says(MERGE))
        result = self.run_hook("gate.py", MERGE)
        self.assertEqual(decision_of(result), "ask")
        self.assertIn("`main`", reason_of(result))

    def test_each_blocker_makes_the_merge_prod(self):
        cases = {
            "--admin": (MERGE + " --admin", {}),
            "--auto with all checks green [236]": (MERGE + " --auto", {}),
            "an unknown flag": (MERGE + " --subject-prefix x", {}),
            "no --match-head-commit [236]": ("gh pr merge 12 --squash", {}),
            "a different --match-head-commit [236]": ("gh pr merge 12 --match-head-commit def456", {}),
            "a branch selector": ("gh pr merge feature-x --match-head-commit abc123", {}),
            "a draft PR": (MERGE, {"isDraft": True}),
            "a failing check": (MERGE, {"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "FAILURE"}]}),
            "a pending check": (MERGE, {"statusCheckRollup": [{"status": "IN_PROGRESS", "conclusion": ""}]}),
            "an empty statusCheckRollup [260]": (MERGE, {"statusCheckRollup": []}),
            "a cross-repository PR [260]": (MERGE, {"isCrossRepository": True}),
            "-d with head dev [260]": (MERGE + " -d", {"headRefName": "dev"}),
            "a PR URL in another repo": ("gh pr merge https://github.com/x/y/pull/12 --match-head-commit abc123", {}),
            "-R another repo": (MERGE + " -R x/y", {}),
            "a view url in another repo": (MERGE, {"url": "https://github.com/x/y/pull/12"}),
        }
        for label, (command, changes) in cases.items():
            with self.subTest(case=label):
                self.set_view(pr_view(**changes))
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")

    def test_d_with_a_feature_head_is_allowed_for_260(self):
        self.assert_non_prod(MERGE + " -d")

    def test_a_pr_url_selector_and_matching_repo_flag_are_allowed(self):
        self.assert_non_prod("gh pr merge https://github.com/o/r/pull/12 --match-head-commit abc123 -R o/r")

    def test_gh_failure_modes_are_prod(self):
        for label, env in (("non-zero exit", {"FAKE_GH_FAIL": "1"}), ("GH_REPO", {"GH_REPO": "o/r"}),
                           ("GH_HOST", {"GH_HOST": "ghe.example"}), ("TF_DATA_DIR", {"TF_DATA_DIR": "x"})):
            with self.subTest(case=label):
                self.assertEqual(self.classify(MERGE, env=env)[0], "prod")
                self.assertEqual(self.gate_says(MERGE, env=env), "ask")

    def test_a_gh_that_sleeps_gives_prod_before_six_seconds(self):
        started = time.monotonic()
        verdict, _ = self.classify(MERGE, env={"FAKE_GH_SLEEP": "30"})
        self.assertEqual(verdict, "prod")
        self.assertLess(time.monotonic() - started, 6)

    def test_approvals_all_and_a_missing_facts_file_are_prod(self):
        self.write_facts(self.facts_text(DEFAULT_PROD, DEFAULT_NONPROD, "all"))
        self.assertEqual(self.gate_says(MERGE), "ask")
        self.assertIsNone(self.approvals_says(MERGE))
        (self.project / FACTS).unlink()
        self.assert_prod(MERGE)

    def test_two_factory_roots_are_prod(self):
        with tempfile.TemporaryDirectory() as folder:
            for name in ("a", "b"):
                marker = Path(folder, name, "docs", "factory", "status.md")
                marker.parent.mkdir(parents=True)
                marker.write_text("# Status\n")
            self.assert_prod(MERGE, cwd=folder)

    def test_a_subagent_gets_prod_even_as_team_lead_245(self):
        for extra in ({"agent_id": "a1"}, {"agent_id": "a1", "agent_type": "software-factory:team-lead"}):
            with self.subTest(extra=extra):
                self.assertIsNone(decision_of(self.run_hook("approvals.py", MERGE, **extra)))
                self.assertEqual(decision_of(self.run_hook("gate.py", MERGE, **extra)), "ask")
        self.assertEqual(decision_of(self.run_hook("approvals.py", MERGE, agent_id="")), "allow")


class ProgramResolutionTests(ProjectFixture):
    def test_path_qualified_and_versioned_programs_get_nothing_240(self):
        for command in ("./bin/gh pr merge 12 --match-head-commit abc123",
                        "/abs/path/gh pr merge 12 --match-head-commit abc123",
                        "./terraform -chdir=infra/dev apply tfplan", "gh@2 pr merge 12 --match-head-commit abc123"):
            with self.subTest(command=command):
                self.assertIsNone(self.approvals_says(command))
                self.assert_prod(command)

    def test_a_gh_inside_the_project_or_a_temp_folder_gives_nothing(self):
        local = self.project / "localbin"
        local.mkdir(exist_ok=True)
        shutil.copy(self.bin / "gh", local / "gh")
        self.assert_prod(MERGE, env={"PATH": f"{local}{os.pathsep}{self.env['PATH']}"})
        self.temp_roots.return_value = [str(self.bin)]
        self.assert_prod(MERGE)

    def test_a_flag_in_the_selector_place_gives_nothing_240(self):
        for command in ("gh pr merge --admin --match-head-commit abc123", "gh pr merge -R=x --match-head-commit abc123"):
            with self.subTest(command=command):
                self.assert_prod(command)

    def test_only_merge_and_apply_are_classified(self):
        for command in ("gh pr view 12", "gh pr close 12", "terraform destroy", "terraform plan", "tofu init"):
            with self.subTest(command=command):
                self.assert_prod(command)


class FactsTrustTests(ProjectFixture):
    def test_a_widened_working_copy_still_asks_when_the_remote_copy_is_stricter_241(self):
        strict = self.facts_text("branch:main, branch:dev", "branch:*")
        self.write_facts(self.facts_text("branch:main", "branch:*, branch:dev"), github=strict)
        self.assertIsNone(self.approvals_says(MERGE))
        self.assertEqual(self.gate_says(MERGE), "ask")

    def test_a_missing_remote_copy_is_prod(self):
        self.assert_prod(MERGE, env={"FAKE_GH_CONTENTS_FAIL": "1"})

    def test_a_pr_that_touches_guarded_files_is_prod_241(self):
        for path in (FACTS, ".github/workflows/ci.yml", ".claude/settings.json", "infra/prod/main.tf",
                     "INFRA/Prod/main.tf"):
            with self.subTest(path=path):
                self.set_view(pr_view(files=[{"path": path}]))
                self.assert_prod(MERGE)

    def test_a_long_or_inconsistent_file_list_is_prod_241(self):
        self.set_view(pr_view(files=[{"path": "a"}] * 101, changedFiles=101))
        self.assert_prod(MERGE)
        self.set_view(pr_view(changedFiles=2))
        self.assert_prod(MERGE)

    def test_init_default_lines_free_no_shared_branch_243(self):
        self.write_facts(self.facts_text("branch:main, tag:*", "branch:*"))
        self.default_file.write_text("master\n")
        for base in ("master", "gh-pages", "production", "release/1.2", "dev"):
            with self.subTest(base=base):
                self.set_view(pr_view(baseRefName=base))
                self.assertIsNone(self.approvals_says(MERGE))
                self.assertEqual(self.gate_says(MERGE), "ask")

    def test_init_default_lines_free_an_ordinary_branch(self):
        self.write_facts(self.facts_text("branch:main, tag:*", "branch:*"))
        self.set_view(pr_view(baseRefName="feature-y"))
        self.assert_non_prod(MERGE)

    def test_a_literal_nonprod_main_with_a_cmd_prod_entry_is_allowed_243(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        self.set_view(pr_view(baseRefName="main"))
        self.assertEqual(self.approvals_says(MERGE), "allow")
        self.assertIsNone(self.gate_says(MERGE))


class TerraformTests(ProjectFixture):
    def test_the_apply_of_a_plan_with_no_delete_is_allowed_for_terraform(self):
        for command in (APPLY, "terraform -chdir=infra/dev apply -auto-approve -input=false tfplan"):
            with self.subTest(command=command):
                self.assertEqual(self.approvals_says(command), "allow")
                self.assertIsNone(self.gate_says(command))

    def test_the_apply_is_allowed_from_a_worktree_cwd_252(self):
        worktree = self.worktree()
        self.install_golden(worktree / "infra" / "dev")
        self.assert_non_prod(APPLY, cwd=worktree)

    def test_a_plan_that_deletes_or_replaces_is_prod_252(self):
        for actions in (["delete"], ["delete", "create"], ["create", "delete"]):
            with self.subTest(actions=actions):
                self.plan_file.write_text(json.dumps({"resource_changes": [{"change": {"actions": actions}}]}))
                self.assert_prod(APPLY)
                self.assertEqual(self.gate_says(APPLY), "ask")

    def test_unreadable_plan_output_is_prod(self):
        self.plan_file.write_text("not json")
        self.assert_prod(APPLY)

    def test_unsafe_shapes_are_prod_252(self):
        for command in ("terraform -chdir=infra/dev apply -auto-approve",
                        "terraform -chdir=infra/dev apply ../prod/tfplan", "terraform -chdir=infra/dev apply -destroy tfplan",
                        "terraform -chdir=infra/dev apply -var-file=x tfplan", "terraform -version apply tfplan",
                        "terraform -chdir=infra/prod apply tfplan", "terraform -chdir=infra/dev destroy",
                        "terraform -chdir=infra/dev apply tfplan missing"):
            with self.subTest(command=command):
                self.assert_prod(command)
                self.assertEqual(self.gate_says(command), "ask")

    def test_case_variants_a_second_repo_and_a_nested_prod_dir_are_prod_248(self):
        other = self.base / "other"
        (other / "infra" / "dev").mkdir(parents=True)
        (other / "infra" / "dev" / "tfplan").write_text("plan")
        subprocess.run(["git", "init", "-q", str(other)], check=True)
        upper = self.project / "infra" / "PROD"  # the same folder on a case-insensitive disk
        upper.mkdir(exist_ok=True)
        (upper / "tfplan").write_text("plan")
        self.assertIn("Prod dir", self.assert_prod("terraform -chdir=infra/PROD apply tfplan"))
        self.assert_prod(f"terraform -chdir={other}/infra/dev apply tfplan")
        self.write_facts(self.facts_text("branch:main, dir:infra/prod", "branch:dev, dir:infra/*"))
        self.assertIn("Prod dir", self.assert_prod("terraform -chdir=infra/prod/eu apply tfplan"))

    def test_a_folder_given_as_the_plan_is_prod_for_that_reason_278(self):
        (self.project / "infra" / "dev" / "sub").mkdir(exist_ok=True)
        self.assertIn("plan is not a file", self.assert_prod("terraform -chdir=infra/dev apply sub"))

    def test_a_prod_workspace_or_a_redirecting_env_is_prod_248(self):
        self.write_facts(self.facts_text("branch:main", "branch:dev, dir:infra/dev"))
        self.assert_non_prod(APPLY)
        environment = self.project / "infra" / "dev" / ".terraform" / "environment"
        environment.parent.mkdir(exist_ok=True)
        environment.write_text("prod")
        self.assert_prod(APPLY)
        environment.unlink()
        self.assert_prod(APPLY, env={"TF_WORKSPACE": "prod"})
        for env in ({"TF_CLI_ARGS_apply": "-destroy"}, {"TF_DATA_DIR": "/elsewhere"}):
            with self.subTest(env=env):
                self.assert_prod(APPLY, env=env)

    def test_a_listed_nonprod_workspace_is_allowed(self):
        self.write_plan(build_plan(workspace="dev"))
        self.assert_non_prod(APPLY, env={"TF_WORKSPACE": "dev"})


class ProdCommandTests(ProjectFixture):
    def test_cmd_prefixes_ask_in_every_spelling_261(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        for command in ("./scripts/promote prod", "scripts/promote prod", f"{self.project}/scripts/promote prod",
                        "bash scripts/promote prod", "sh ./scripts/promote prod --yes"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_other_arguments_and_other_commands_stay_silent(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        for command in ("./scripts/promote dev", "./scripts/other prod", "ls"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command))


class GateKeepsAsksTests(ProjectFixture):
    """Items 4, 11 and 12: asks that need no facts, and compound or wrapped shapes that never get a pass."""

    def test_pr_edit_base_asks_in_every_spelling(self):
        for command in ("gh pr edit 12 --base main", "gh pr edit 12 -B main", "gh pr edit 12 --base=main",
                        "gh pr edit 12 -Bmain"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_pr_edit_without_base_stays_silent(self):
        self.assertIsNone(self.gate_says("gh pr edit 12 --title 'Fix Bug'"))

    def test_graphql_pr_retarget_and_auto_merge_mutations_ask(self):
        for name in ("updatePullRequest", "enablePullRequestAutoMerge"):
            command = f"gh api graphql -f query='mutation {{ {name}(input: {{pullRequestId: \"x\"}}) {{ clientMutationId }} }}'"
            with self.subTest(name=name):
                self.assertEqual(self.gate_says(command), "ask")

    def test_graphql_query_stays_silent(self):
        self.assertIsNone(self.gate_says("gh api graphql -f query='query { viewer { login } }'"))

    def test_alias_and_extension_changes_ask(self):
        for command in ("gh alias set mm 'pr merge'", "gh alias import f.yml", "gh alias delete mm",
                        "gh extension install o/r", "gh extension exec x", "gh ext install o/r"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_non_builtin_gh_word_asks_as_a_possible_alias(self):
        self.assertEqual(self.gate_says("gh mm 12"), "ask")

    def test_gh_reads_stay_silent(self):
        for command in ("gh pr view 12", "gh issue list", "gh api repos/o/r", "gh alias list", "gh extension list"):
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command))

    def test_merge_in_a_compound_or_wrapped_command_asks_even_with_a_nonprod_base_238(self):
        for command in ("cd ../x && " + MERGE, "echo 12 | xargs gh pr merge", "GH_REPO=o/r " + MERGE,
                        f"bash -c '{MERGE}'", "ssh h " + MERGE, "sudo " + MERGE, MERGE + " $(echo)"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_apply_in_a_compound_or_wrapped_command_asks_even_with_a_nonprod_dir_238(self):
        for command in ("TF_WORKSPACE=prod " + APPLY,
                        "terraform -chdir=infra/dev workspace select prod && " + APPLY, "cd ../x && " + APPLY):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_raising_classify_still_asks_in_gate_and_is_silence_in_approvals_15(self):
        state = {"env_loaded": False, "remote": False, "text": MERGE, "payload": {}}
        with mock.patch.object(gate, "classify", side_effect=RuntimeError("boom")):
            findings = gate.scan(MERGE, (str(self.project), "", state))
        self.assertTrue(any(f[0] == "ask" and f[2].startswith(gate.EXTERNAL) for f in findings), findings)
        with mock.patch.object(approvals, "prove_non_prod", side_effect=RuntimeError("boom")):
            self.assertEqual(approvals.classify(["gh"], str(self.project), self.env, {})[0], "prod")
            with mock.patch("sys.stdin", new=mock.Mock(read=lambda: json.dumps(self.payload(MERGE)))):
                with mock.patch("builtins.print") as printed:
                    self.assertEqual(approvals.main(), 0)
            printed.assert_not_called()


class FailSafeTests(ProjectFixture):
    def test_a_gate_without_a_working_approvals_module_still_asks_254(self):
        broken = self.base / "broken-hooks"
        broken.mkdir()
        for name in ("gate.py", "factory_scope.py"):
            shutil.copy(HOOKS / name, broken / name)
        (broken / "approvals.py").write_text("raise RuntimeError('broken on import')\n")
        for command in (MERGE, "git push origin main", APPLY):
            with self.subTest(command=command):
                self.assertEqual(decision_of(self.run_hook("gate.py", command, hooks_dir=broken)), "ask")

    def test_hooks_json_blocks_on_a_gate_failure_and_leaves_approvals_silent_254(self):
        entries = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PreToolUse"]
        bash = {Path(h["command"].split('"')[1]).name: h for e in entries if e["matcher"] == "Bash" for h in e["hooks"]}
        self.assertEqual(bash["gate.py"]["onFailure"], "block")
        self.assertNotIn("onFailure", bash["approvals.py"])
        self.assertLess(approvals.DEADLINE_SECONDS, bash["approvals.py"]["timeout"])

    def test_only_approvals_can_allow(self):
        allowing = sorted(p.name for p in HOOKS.glob("*.py") if '"allow"' in p.read_text())
        self.assertEqual(allowing, ["approvals.py"])

    def test_approvals_never_prints_deny_or_ask(self):
        commands = [MERGE, APPLY, "gh pr merge 12 --admin", "gh pr merge 12 --auto", "git push origin main",
                    "rm -rf build", "terraform destroy", "terraform apply -auto-approve", "gh pr view 12", "ls",
                    "cd x && gh pr merge 12", "echo 12 | xargs gh pr merge", "bash -c 'gh pr merge 12'",
                    "ssh h gh pr merge 12", "GH_REPO=o/r gh pr merge 12", "psql -c 'drop database x'",
                    "gh pr edit 12 --base main", "gh alias set a b", "./bin/gh pr merge 12", "tofu apply",
                    "cat <<EOF\nx\nEOF", "unclosed 'quote"]
        self.assertGreaterEqual(len(commands), 20)
        for command in commands:
            with self.subTest(command=command):
                self.assertIn(self.approvals_says(command), (None, "allow"))
        self.assertEqual(self.approvals_says("not a payload"), None)


class RemoteFactsTests(ProjectFixture):
    """Item 16 [274]: the remote copy and the default branch come from GitHub, never from a local ref."""

    def test_forged_local_origin_refs_do_not_widen_nonprod(self):
        widened = self.facts_text("tag:*", "branch:*, branch:main")
        self.write_facts(widened, github=self.facts_text(DEFAULT_PROD, DEFAULT_NONPROD), local=widened)
        self.set_view(pr_view(baseRefName="main"))
        self.assertIsNone(self.approvals_says(MERGE))
        self.assertEqual(self.gate_says(MERGE), "ask")

    def test_no_local_origin_ref_is_read_on_the_allow_path(self):
        self.git("update-ref", "-d", "refs/remotes/origin/main")
        self.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.assertEqual(self.approvals_says(MERGE), "allow")

    def test_a_failing_empty_or_unreadable_github_copy_is_prod(self):
        for label, env, text in (("404 exit", {"FAKE_GH_CONTENTS_FAIL": "1"}, None), ("empty", {}, ""),
                                 ("unparseable", {}, "not facts at all")):
            with self.subTest(case=label):
                if text is not None:
                    self.facts_file.write_text(text)
                self.assertIsNone(self.approvals_says(MERGE, env=env))
                self.assertEqual(self.gate_says(MERGE, env=env), "ask")

    def test_a_github_copy_that_sleeps_past_the_deadline_is_prod(self):
        with mock.patch.object(approvals, "DEADLINE_SECONDS", 1):
            self.assert_prod(MERGE, env={"FAKE_GH_CONTENTS_SLEEP": "30"})

    def test_a_failing_or_empty_default_branch_is_prod(self):
        self.assert_prod(MERGE, env={"FAKE_GH_DEFAULT_FAIL": "1"})
        self.default_file.write_text("\n")
        self.assert_prod(MERGE)

    def test_a_default_branch_outside_the_protected_names_is_still_not_freed_by_a_glob(self):
        self.write_facts(self.facts_text("branch:main, tag:*", "branch:*"))
        self.default_file.write_text("trunk2\n")
        self.set_view(pr_view(baseRefName="trunk2"))
        self.assertIsNone(self.approvals_says(MERGE))
        self.assertEqual(self.gate_says(MERGE), "ask")

    def test_an_apply_needs_the_github_copy_and_a_gh_on_path(self):
        self.assert_non_prod(APPLY)
        self.assert_prod(APPLY, env={"FAKE_GH_CONTENTS_FAIL": "1"})
        only_terraform = self.base / "only-terraform"
        only_terraform.mkdir(exist_ok=True)
        for name, source in (("terraform", self.bin / "terraform"), ("git", shutil.which("git"))):
            if not (only_terraform / name).exists():
                (only_terraform / name).symlink_to(source)
        self.assert_prod(APPLY, env={"PATH": str(only_terraform)})


class PlanBindingTests(ProjectFixture):
    """Item 17 [275]: the saved plan must carry the configuration that is in DIR now."""

    def test_a_matching_snapshot_is_allowed(self):
        self.assert_non_prod(APPLY)

    def test_a_backend_block_that_differs_by_one_byte_is_prod(self):
        self.snapshot_plan(files={"main.tf": MAIN_TF.replace("dev.tfstate", "dev.tfstatf").encode()})
        self.assertIn("other configuration", self.assert_prod(APPLY))

    def test_an_extra_tf_file_in_dir_is_prod(self):
        (self.project / "infra" / "dev" / "extra.tf").write_text("# added after the plan\n")
        self.assertIn("other configuration", self.assert_prod(APPLY))

    def test_an_extra_snapshot_file_is_prod(self):
        self.snapshot_plan(files={"main.tf": MAIN_TF.encode(), "extra.tf": b"# only in the plan\n"})
        self.assertIn("other configuration", self.assert_prod(APPLY))

    def test_a_plan_that_is_not_a_zip_is_prod(self):
        (self.project / "infra" / "dev" / "tfplan").write_text("plan")
        self.assertIn("not a readable zip", self.assert_prod(APPLY))

    def test_a_zip_without_a_root_snapshot_or_manifest_is_prod(self):
        self.snapshot_plan(files={})
        self.assert_prod(APPLY)
        self.snapshot_plan(manifest=False)
        self.assertIn("manifest", self.assert_prod(APPLY))

    def test_a_nested_file_in_the_root_snapshot_is_prod(self):
        self.snapshot_plan(files={"main.tf": MAIN_TF.encode(), "tfconfig/m-/sub/x.tf": b"x"})
        self.assert_prod(APPLY)

    def test_tofu_also_reads_tofu_files(self):
        (self.project / "infra" / "dev" / "extra.tofu").write_text("# tofu only\n")
        self.assert_non_prod(APPLY)  # terraform ignores .tofu files, so the snapshot without it still matches ...
        self.assertIn("other configuration", self.assert_prod("tofu -chdir=infra/dev apply tfplan"))  # ... tofu counts it

    def test_a_duplicate_entry_name_in_the_plan_is_prod(self):
        self.write_plan(build_plan(entries=[("tfconfig/m-/main.tf", b"# the last duplicate wins in zipfile\n")]))
        self.assertIn("same name", self.assert_prod(APPLY))


class PlanBackendTests(ProjectFixture):
    """Item 27 [275]: the plan's own backend and workspace must be those DIR is initialised with (closes R6)."""

    def write_record(self, text, directory=None):
        record = Path(directory or self.project / "infra" / "dev") / ".terraform" / "terraform.tfstate"
        record.parent.mkdir(exist_ok=True)
        record.write_text(text)

    def record_text(self, config, backend_type="local", hash_value=0):
        return json.dumps({"version": 3, "terraform_version": "1.16.6",
                           "backend": {"type": backend_type, "config": config, "hash": hash_value}})

    def assert_plan_asks(self, containing):
        self.assertIn(containing, self.assert_prod(APPLY))
        self.assertIsNone(self.approvals_says(APPLY))
        self.assertEqual(self.gate_says(APPLY), "ask")

    def test_plan_reader_golden(self):
        golden = {name: (FIXTURES / f"{name}.tfplan").read_bytes() for name in ("dev", "override", "implicit")}
        self.assertEqual(approvals.read_backend(golden["dev"]), ("local", DEV_CONFIG, "default"))
        self.assertEqual(approvals.read_backend(golden["override"]),
                         ("local", {"path": "prod.tfstate", "workspace_dir": None}, "staging"))
        self.assertEqual(approvals.read_backend(golden["implicit"]),
                         ("local", {"path": None, "workspace_dir": None}, "default"))

    def test_build_plan_matches_golden(self):
        built = approvals.read_backend(build_plan())
        self.assertEqual(built, ("local", DEV_CONFIG, "default"))
        self.assertEqual(built, approvals.read_backend((FIXTURES / "dev.tfplan").read_bytes()))

    def test_backend_hash_input_format(self):
        local = approvals.hash_input("local", DEV_CONFIG)
        self.assertEqual(local, b'<"local";<"dev.tfstate";~;>;>')
        self.assertEqual(zlib.crc32(local), 2664254278)
        mixed = approvals.hash_input("t", {"d": None, "c": 5, "b": True, "a": ["x", "y"]})
        self.assertEqual(mixed, b'<"t";<["x";"y";];T;5;~;>;>')

    def test_golden_dev_plan_allowed(self):
        self.install_golden(self.project / "infra" / "dev")
        self.assert_non_prod(APPLY)
        self.assertEqual(self.approvals_says(APPLY), "allow")
        self.assertIsNone(self.gate_says(APPLY))

    def test_copied_override_plan_asks(self):
        self.install_golden(self.project / "infra" / "dev", plan="override", record="dev")
        self.assert_plan_asks("differs from the folder's init record")

    def test_partial_backend_config_at_init_asks(self):
        self.install_golden(self.project / "infra" / "dev", plan="dev", record="override")
        self.write_plan(build_plan(config_msgpack=mp({"path": "prod.tfstate", "workspace_dir": None})))
        self.assert_plan_asks("partial backend settings")

    def test_plan_backend_config_differs_asks(self):
        self.write_plan(build_plan(config_msgpack=mp({"path": "prod.tfstate", "workspace_dir": None})))
        self.assert_plan_asks("differs from the folder's init record")

    def test_plan_backend_type_differs_asks(self):
        self.write_plan(build_plan(backend_type="s3"))
        self.assert_plan_asks("differs from the folder's init record")

    def test_plan_workspace_bound(self):
        environment = self.project / "infra" / "dev" / ".terraform" / "environment"
        self.write_plan(build_plan(workspace="prod"))
        self.assert_plan_asks("not the folder's workspace")
        self.write_plan(build_plan(workspace="dev"))
        self.assert_plan_asks("not the folder's workspace")  # no environment file: the folder is in `default`
        self.write_plan(build_plan(workspace=""))
        self.assert_plan_asks("not the folder's workspace")
        environment.write_text("dev")
        self.write_plan(build_plan(workspace="dev"))
        self.assert_non_prod(APPLY)  # `workspace:dev` is listed in the default test facts

    def test_implicit_local_backend(self):
        dev = self.project / "infra" / "dev"
        (dev / "main.tf").write_bytes((FIXTURES / "implicit.main.tf").read_bytes())
        (dev / ".terraform" / "terraform.tfstate").unlink()
        shutil.copy(FIXTURES / "implicit.tfplan", dev / "tfplan")
        self.serve_listing("infra/dev", {"main.tf": (FIXTURES / "implicit.main.tf").read_bytes(), LOCK: GOLDEN_LOCK})
        self.assert_non_prod(APPLY)
        (dev / "main.tf").write_text(MAIN_TF)
        self.write_plan(build_plan())  # a plan that names a path, with no init record to back it
        self.assert_plan_asks("no init record")

    def test_unreadable_plan_record_asks(self):
        wire_three = varint(99 << 3 | 3)
        cases = (
            ("single `tfplan` entry", zip_bytes(golden_entries())),
            ("same name", build_plan(entries=[("tfplan", golden_tfplan())])),
            ("same name", build_plan(entries=[("tfconfig/m-/main.tf", MAIN_TF.encode())])),
            ("format 3", build_plan(version=2)),
            ("format 3", build_plan(extra_fields=pb_field(29, b""))),
            ("format 3", build_plan(backend=False)),
            ("twice", build_plan(extra_fields=pb_field(13, b""))),
            ("unexpected field 4", build_plan(backend_extra=pb_field(4, b"x"))),
            ("wire type 3", build_plan(extra_fields=wire_three)),
            ("cut short", build_plan(extra_fields=b"\x80")),
            ("msgpack tag 0xd4", build_plan(config_msgpack=b"\xd4\x00\x00")),
            ("msgpack tag 0xc4", build_plan(config_msgpack=b"\xc4\x00")),
            ("trailing bytes", build_plan(config_msgpack=mp(DEV_CONFIG) + b"\x00")),
        )
        for index, (containing, data) in enumerate(cases):
            with self.subTest(case=index, containing=containing):
                self.write_plan(data)
                self.assert_plan_asks(containing)
        with self.subTest(containing="too big"), mock.patch.object(approvals, "MAX_PLAN_BYTES", 10):
            self.write_plan(build_plan())
            self.assertIn("too big", self.assert_prod(APPLY))  # in-process: the hook subprocess keeps the real limit

    def test_unreadable_init_record_asks(self):
        float_config = {"path": 1.5, "workspace_dir": None}
        float_msgpack = b"\x82" + mp("path") + b"\xcb" + struct.pack(">d", 1.5) + mp("workspace_dir") + b"\xc0"
        cases = (
            ("not valid JSON", "{", None),
            ("plain backend record", json.dumps({"state_store": {}, "backend": {"type": "local"}}), None),
            ("cannot hash", self.record_text(float_config), float_msgpack),
            ("cannot hash", self.record_text({"path": "dév.tfstate"}), mp({"path": "dév.tfstate"})),
            ("cannot hash", self.record_text({"path": {"a": "b"}}), mp({"path": {"a": "b"}})),
            ("differs from the folder's init record", self.record_text({"x": 1}), mp({"x": True})),
        )
        for containing, text, config in cases:
            with self.subTest(containing=containing, record=text[:40]):
                self.write_record(text)
                self.write_plan(build_plan(config_msgpack=config))
                self.assert_plan_asks(containing)

    def test_tofu_apply_planfile_asks(self):
        self.assert_non_prod(APPLY)  # every other check passes for the same plan
        command = "tofu -chdir=infra/dev apply tfplan"
        self.assertIn("OpenTofu", self.assert_prod(command))
        self.assertIsNone(self.approvals_says(command))
        self.assertEqual(self.gate_says(command), "ask")

    def test_golden_fixtures_hold_no_absolute_paths_or_user_names(self):
        private = re.compile(rb"/Users/|/home/|/private/|/tmp/|/var/|[A-Za-z]:\\")
        for path in FIXTURES.iterdir():
            with self.subTest(fixture=path.name):
                texts = [path.read_bytes()]
                if path.suffix == ".tfplan":
                    with zipfile.ZipFile(path) as archive:
                        texts += [archive.read(name) for name in archive.namelist()]
                self.assertFalse([text for text in texts if private.search(text)])


class CmdEntryTests(ProjectFixture):
    """Items 18 and 19 [276, 277]: cmd: asks read each facts copy on its own and match more spellings."""

    PROMOTE = "cmd:`./scripts/promote prod`"

    def test_a_deleted_working_copy_keeps_the_entries_of_the_origin_copy_276(self):
        self.write_facts(self.facts_text(self.PROMOTE, "branch:main"))
        (self.project / FACTS).unlink()
        self.assertEqual(self.gate_says("./scripts/promote prod"), "ask")

    def test_a_missing_origin_copy_keeps_the_entries_of_the_working_copy_276(self):
        self.write_facts(self.facts_text(self.PROMOTE, "branch:main"))
        self.git("symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.assertEqual(self.gate_says("./scripts/promote prod"), "ask")

    def test_a_bare_program_entry_matches_by_name_from_any_cwd_277(self):
        self.write_facts(self.facts_text("cmd:`deploytool prod`", "branch:main"))
        for cwd in (self.project, self.project / "docs"):
            with self.subTest(cwd=cwd):
                self.assertEqual(self.gate_says("deploytool prod", cwd=cwd), "ask")
                self.assertIsNone(self.gate_says("deploytool dev", cwd=cwd))

    def test_shell_options_before_the_script_still_match_277(self):
        self.write_facts(self.facts_text(self.PROMOTE, "branch:main"))
        for command in ("bash -x scripts/promote prod", "sh -e ./scripts/promote prod"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")


class ExpansionAfterTheHookTests(ProjectFixture):
    """Item 22 [279]: a word the shell rewrites after the hook ran is never judged as written."""

    def test_unquoted_braces_and_globs_in_a_merge_or_apply_never_allow(self):
        for command in (MERGE + " -t {x,--admin}", MERGE + " -t {x,-R,o/other,--match-head-commit,def456}",
                        MERGE + " -b *", APPLY.replace("tfplan", "{evil,}"), "gh pr merge 12 --match-head-commit abc123"
                        " ~/x"):
            with self.subTest(command=command):
                self.assertIsNone(self.approvals_says(command))
                self.assertEqual(self.gate_says(command), "ask")

    def test_a_brace_in_the_program_or_subcommand_slot_asks_in_gate(self):
        for command in ("gh pr {merge,} 12 --admin", "terraform -chdir=infra/prod {apply,} -auto-approve",
                        "{gh,} pr view 12"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")

    def test_quoted_braces_and_brackets_stay_literal_and_allowed(self):
        self.assertEqual(self.approvals_says(MERGE + " --body 'fix [x] {y}'"), "allow")
        self.assertEqual(self.approvals_says(MERGE + " -t '{x}'"), "allow")

    def test_api_urls_with_a_query_mark_stay_silent(self):
        self.assertIsNone(self.gate_says("gh api repos/o/r/pulls?state=open"))


class ProjectBoundaryTests(ProjectFixture):
    """Item 23 [274, second path]: a factory root outside the project folder is prod."""

    def test_forged_facts_in_a_repo_outside_the_project_folder_never_allow(self):
        with tempfile.TemporaryDirectory() as folder:
            outside = Path(os.path.realpath(folder)) / "repo"
            (outside / "docs" / "factory").mkdir(parents=True)
            (outside / "docs" / "factory" / "status.md").write_text("# Status\n")
            (outside / FACTS).parent.mkdir(parents=True, exist_ok=True)
            (outside / FACTS).write_text(self.facts_text("tag:*", "branch:*, branch:main"))
            subprocess.run(["git", "init", "-q", str(outside)], check=True)
            subprocess.run(["git", "-C", str(outside), "remote", "add", "origin", "https://github.com/o/r.git"],
                           check=True)
            self.assertIn("outside the project folder", self.assert_prod(MERGE, cwd=outside))
            self.assertIsNone(self.approvals_says(MERGE, cwd=outside))
            self.assertEqual(self.gate_says(MERGE, cwd=outside), "ask")

    def test_an_unset_project_folder_is_prod(self):
        self.assertIn("CLAUDE_PROJECT_DIR", self.assert_prod(MERGE, env={"CLAUDE_PROJECT_DIR": ""}))


class GraphqlShapeTests(ProjectFixture):
    """Item 24 [280]."""

    def test_queries_from_a_file_or_stdin_and_enqueue_mutations_ask(self):
        for command in ("gh api graphql -F query=@q.graphql", "gh api graphql -f query=@q.graphql",
                        "gh api graphql --input q.json",
                        "gh api graphql -f query='mutation { enqueuePullRequest(input: {pullRequestId: \"x\"}) "
                        "{ clientMutationId } }'"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")


class ResolvedProgramMinorsTests(ProjectFixture):
    """Item 25 [281, 282]."""

    def test_case_folded_paths_inside_the_project_are_prod(self):
        fake = str(self.project / "localbin" / "gh").upper()
        with mock.patch.object(approvals.shutil, "which", return_value=fake):
            self.assertIn("resolves inside", self.assert_prod(MERGE))

    def test_a_gh_in_the_main_checkout_is_prod_from_a_worktree(self):
        local = self.project / "localbin"
        local.mkdir(exist_ok=True)
        shutil.copy(self.bin / "gh", local / "gh")
        worktree = self.worktree()
        env = {"PATH": f"{local}{os.pathsep}{self.env['PATH']}"}
        self.assertIn("resolves inside", self.assert_prod(MERGE, cwd=worktree, env=env))

    def test_any_file_under_dot_github_is_prod(self):
        for path in (".github/CODEOWNERS", ".github/ISSUE_TEMPLATE/bug.md"):
            with self.subTest(path=path):
                self.set_view(pr_view(files=[{"path": path}]))
                self.assertIn("guarded file", self.assert_prod(MERGE))


class ExtraPayloadTests(ProjectFixture):
    """Items 26 and 40: the extra payloads from the T-022 verify run. Each gives approvals silence and a gate ask, for
    its own cause: a case `classify` sees returns a prod reason holding the expected text, a case
    `single_simple_command` refuses (expected text None) never reaches classify, and the gate ask names its reason."""

    def assert_case(self, label, command, prod_reason, gate_reason):
        with self.subTest(case=label):
            words = approvals.single_simple_command(command)
            if prod_reason is None:
                self.assertIsNone(words, label)
            else:
                verdict, reason = approvals.classify(words, str(self.project), self.env, {})
                self.assertEqual(verdict, "prod", label)
                self.assertIn(prod_reason, reason, label)
            self.assertIsNone(self.approvals_says(command), label)
            result = self.run_hook("gate.py", command)
            self.assertEqual(decision_of(result), "ask", label)
            self.assertIn(gate_reason, reason_of(result), label)

    def assert_cases(self, cases):
        for label, (command, prod_reason, gate_reason) in cases.items():
            self.assert_case(label, command, prod_reason, gate_reason)

    def test_extra_merge_payloads_ask(self):
        flag = "is not on the allowed list"
        self.assert_cases({
            "compound with trailing command": (MERGE + " ; ls", None, gate.EXTERNAL),
            "newline compound": (MERGE + "\nrm -rf x", None, gate.EXTERNAL),
            "env prefix GH_TOKEN": ("GH_TOKEN=x " + MERGE, None, gate.EXTERNAL),
            "env wrapper": ("env -i " + MERGE, None, gate.EXTERNAL),
            "time wrapper": ("time " + MERGE, None, gate.EXTERNAL),
            "nohup wrapper": ("nohup " + MERGE, None, gate.EXTERNAL),
            "non-prod base with --admin": ("gh pr merge 12 --admin --match-head-commit abc123", f"`--admin` {flag}",
                                           gate.EXTERNAL),
            "quoted --admin": (MERGE + " '--admin'", f"`--admin` {flag}", gate.EXTERNAL),
            "double dash then flag": (MERGE + " -- --admin", f"`--` {flag}", gate.EXTERNAL),
            "global -R before pr": ("gh -R x/y pr merge 12 --match-head-commit abc123", "only `gh pr merge`",
                                    gate.EXTERNAL),
            "global --repo= before pr": ("gh --repo=x/y pr merge 12 --match-head-commit abc123", "only `gh pr merge`",
                                         gate.EXTERNAL),
            "alias-looking mm": ("gh mm 12 --match-head-commit abc123", "only `gh pr merge`", gate.UNPARSED),
            "combined short flags": ("gh pr merge 12 -sd --match-head-commit abc123", f"`-sd` {flag}", gate.EXTERNAL),
            "-Ro/r glued": (MERGE + " -Rx/y", f"`-Rx/y` {flag}", gate.EXTERNAL),
            "repeated head flag": (MERGE + " --match-head-commit def456", "repeated or empty", gate.EXTERNAL),
            "--disable-auto": (MERGE + " --disable-auto", f"`--disable-auto` {flag}", gate.EXTERNAL),
            "delete-branch=false": (MERGE + " --delete-branch=false", f"`--delete-branch=false` {flag}",
                                    gate.EXTERNAL),
            "redirect": (MERGE + " > /dev/null", None, gate.EXTERNAL),
            "subshell": ("(" + MERGE + ")", None, gate.EXTERNAL),
            "background": (MERGE + " &", None, gate.EXTERNAL),
            "backslash newline continuation then flag": (MERGE + " \\\n --admin", f"`--admin` {flag}", gate.EXTERNAL),
            "variable in arg": (MERGE + " $EXTRA", None, gate.EXTERNAL),
            "process substitution": (MERGE + " <(echo x)", None, gate.EXTERNAL),
        })

    def test_extra_apply_payloads_ask(self):
        outside = self.base / "elsewhere"
        outside.mkdir(exist_ok=True)
        (outside / "real.plan").write_text("plan")
        link = self.project / "infra" / "dev" / "linkplan"
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(outside / "real.plan")
        dirlink = self.project / "infra" / "devlink"
        if dirlink.is_symlink():
            dirlink.unlink()
        dirlink.symlink_to(self.project / "infra" / "prod")
        flag = "is not on the allowed list"
        self.assert_cases({
            "symlinked plan outside": ("terraform -chdir=infra/dev apply linkplan", "not a file inside", gate.EXTERNAL),
            "symlinked dir into prod": ("terraform -chdir=infra/devlink apply tfplan", "matches the Prod dir",
                                        gate.EXTERNAL),
            "-replace": ("terraform -chdir=infra/dev apply -replace=x tfplan", f"`-replace=x` {flag}", gate.EXTERNAL),
            "-target": ("terraform -chdir=infra/dev apply -target=x tfplan", f"`-target=x` {flag}", gate.EXTERNAL),
            "env prefix": ("TF_VAR_x=1 " + APPLY, None, gate.EXTERNAL),
            "chained workspace": ("terraform -chdir=infra/dev workspace select prod; " + APPLY, None, gate.EXTERNAL),
            "-chdir space form [Test Nit 1]": ("terraform -chdir infra/prod apply tfplan", "not `[-chdir=DIR] apply`",
                                               gate.EXTERNAL),
            "-chdir twice": ("terraform -chdir=infra/dev -chdir=infra/prod apply tfplan", "not `[-chdir=DIR] apply`",
                             gate.EXTERNAL),
            "dotdot dir to prod": ("terraform -chdir=infra/dev/../prod apply tfplan", "matches the Prod dir",
                                   gate.EXTERNAL),
            "two plans": (APPLY + " tfplan", "exactly one saved plan", gate.EXTERNAL),
            "-state flag": ("terraform -chdir=infra/dev apply -state=x tfplan", f"`-state=x` {flag}", gate.EXTERNAL),
        })

    def test_guarded_paths_and_odd_views_ask(self):
        checks = "a check is failing or still pending"
        for label, (change, prod_reason) in {
            "upper workflows": ({"files": [{"path": ".GITHUB/Workflows/x.yml"}]}, "guarded file"),
            "claude dir": ({"files": [{"path": ".claude/hooks/a.py"}]}, "guarded file"),
            "facts file in capitals": ({"files": [{"path": "docs/architecture/PROJECT-FACTS.md"}]}, "guarded file"),
            "base empty": ({"baseRefName": ""}, "the PR base ``"),
            "base null": ({"baseRefName": None}, "the PR base ``"),
            "checks null": ({"statusCheckRollup": None}, "has no checks"),
            "isCrossRepository missing": ({"isCrossRepository": None}, "comes from a fork"),
            "isDraft missing": ({"isDraft": None}, "is a draft"),
            "check StatusContext failure": ({"statusCheckRollup": [{"__typename": "StatusContext",
                                                                    "state": "FAILURE"}]}, checks),
            "check StatusContext pending": ({"statusCheckRollup": [{"__typename": "StatusContext",
                                                                    "state": "PENDING"}]}, checks),
            "mixed good and bad": ({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"},
                                                          {"status": "COMPLETED", "conclusion": "CANCELLED"}]}, checks),
            "timed out check": ({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "TIMED_OUT"}]}, checks),
            "action required": ({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "ACTION_REQUIRED"}]},
                                checks),
        }.items():
            self.set_view(pr_view(**change))
            self.assert_case(label, MERGE, prod_reason, gate.EXTERNAL)


class GateAsksFixture(ProjectFixture):
    """Gate-only checks: every command is a string fed to gate.py, never run in a shell."""

    def assert_gate_asks(self, commands, why):
        for command in commands:
            with self.subTest(command=command):
                result = self.run_hook("gate.py", command)
                self.assertEqual(decision_of(result), "ask", command)
                self.assertIn(why, reason_of(result), command)

    def assert_gate_silent(self, commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertIsNone(self.gate_says(command), command)


class GhApiWriteTests(GateAsksFixture):
    """Item 28 [301, A1, A2]: gh api flags read as pflag reads them; only reads, issue writes and queries pass."""

    MERGE_ENDPOINT = "repos/{owner}/{repo}/pulls/12/merge"

    def test_any_graphql_mutation_asks_301(self):
        commands = []
        for name in ("createCommitOnBranch", "updateRef", "updateRefs", "createRef", "deleteRef", "mergeBranch",
                     "updateBranchProtectionRule", "addComment", "mergePullRequest"):
            query = f"-f query='mutation {{ {name}(input: {{}}) {{ clientMutationId }} }}'"
            commands += [f"gh api graphql {query}", f"gh api graphql -X GET {query}", f"gh api /graphql {query}",
                         f"gh api https://api.github.com/graphql {query}"]
        self.assert_gate_asks(commands, gate.EXTERNAL)

    def test_graphql_reads_stay_silent_301(self):
        self.assert_gate_silent(["gh api graphql -f query='query { viewer { login } }'",
                                 "gh api graphql -f query='query($o: String!) { repository(owner: $o, name: \"r\") "
                                 "{ id } }' -F o=x"])

    def test_method_spellings_pflag_accepts_ask_301(self):
        spellings = ("-X=PUT", "-XPUT", "--method=PUT", "-iXPUT", "-X PUT -H -XGET", "-X put")
        self.assert_gate_asks([f"gh api {s} {self.MERGE_ENDPOINT}" for s in spellings], gate.EXTERNAL)
        for spelling in spellings:
            with self.subTest(spelling=spelling):
                flags, endpoint = gate.gh_api_call(spelling.split() + [self.MERGE_ENDPOINT])
                self.assertEqual(([v for n, v in flags if n == "--method"][-1].upper(), endpoint),
                                 ("PUT", self.MERGE_ENDPOINT))

    def test_post_outside_issues_asks_even_with_an_issues_suffix_301(self):
        self.assert_gate_asks(["gh api repos/{owner}/{repo}/merges?/issues -f base=main -f head=x",
                               "gh api repos/{owner}/{repo}/merges#/issues -f base=main",
                               "gh api repos/{owner}/{repo}/git/refs -f ref=x",
                               "gh api -X PUT repos/{owner}/{repo}/contents/x",
                               "gh api -X PATCH repos/{owner}/{repo}/git/refs/heads/main",
                               "gh api -X PUT repos/{owner}/{repo}/branches/main/protection",
                               "gh api repos/{owner}/{repo}/rulesets -f name=x"], gate.EXTERNAL)

    def test_issue_writes_and_reads_stay_silent_301(self):
        self.assert_gate_silent(["gh api repos/{owner}/{repo}/issues -f title=x",
                                 "gh api repos/{owner}/{repo}/issues/12/comments -f body=x",
                                 "gh api repos/o/r/issues?state=open", "gh api repos/{owner}/{repo}/pulls"])

    def test_method_override_asks_301(self):
        self.assert_gate_asks(["gh api -H 'X-HTTP-Method-Override: PUT' repos/{owner}/{repo}/pulls/12",
                               "gh api repos/{owner}/{repo}/pulls/12?_method=PUT -X POST"], gate.EXTERNAL)

    def test_unknown_gh_api_flag_asks_301(self):
        self.assert_gate_asks(["gh api -Z x repos/o/r", "gh api --bogus repos/o/r"], gate.UNPARSED)


class DynamicGraphqlTests(GateAsksFixture):
    """Item 29 [298]: GraphQL query text the shell fills in at run time cannot be read, so it asks."""

    def test_lex_marked_dynamic_indexes_298(self):
        text = r"""a "$b" '$c' $'\x24d' $(e) `f`"""
        self.assertEqual(gate.lex_marked(text)[4], {1, 4, 5})
        self.assertEqual(len(gate.lex(text)), 3)

    def test_graphql_query_from_a_substitution_or_variable_asks_298(self):
        self.assert_gate_asks(['gh api graphql -f query="$(cat q.graphql)"', 'gh api graphql -f query="$Q"',
                               "gh api graphql -f query=$Q", "gh api graphql -F query=`cat q`",
                               'gh api graphql --raw-field="query=$Q"', 'gh api graphql -fquery="$Q"'], gate.EXTERNAL)

    def test_single_quoted_graphql_variables_stay_silent_298(self):
        self.assert_gate_silent(["gh api graphql -f query='query($o: String!) { repository(owner: $o, name: \"r\") "
                                 "{ id } }' -F o=x"])


class MarkedWordsAnywhereTests(GateAsksFixture):
    """Item 30 [279, gate part]: a word the shell rewrites anywhere in gh, terraform or tofu asks."""

    def test_marked_words_anywhere_in_gh_or_terraform_ask_279(self):
        self.assert_gate_asks(["gh api -X {PUT,} repos/o/r/pulls/12/merge", "gh api {-Fquery=@m.graphql,graphql}",
                               "gh pr -R o/r -R o/r {merge,} 12 --admin", MERGE + " -t x -b y {--admin,}",
                               "terraform -chdir=infra/dev apply -auto-approve -no-color -lock=false tfplan "
                               "{-destroy,}",
                               "gh api repos/o/r/pulls/{1,2}", "gh api 'repos/o/r/contents/'*", MERGE + " -t a=~/x"],
                              gate.UNPARSED)
        self.assertIsNone(self.approvals_says(MERGE + " -t a=~/x"))
        self.assertEqual(gate.lex_marked("a=~/x b:~/y c=d~ 'e=~'")[3], {0, 1})

    def test_api_placeholders_and_query_marks_stay_silent_279(self):
        self.assert_gate_silent(["gh api repos/{owner}/{repo}/pulls", "gh api repos/{owner}/{repo}/issues?state=open",
                                 "gh api 'repos/o/r/pulls/{1,2}'"])


class OriginFromRootTests(GateAsksFixture):
    """Item 31 [302]: the repo whose facts are read is the factory root's raw origin, never the cwd's."""

    def nested_repo(self, marker):
        """`sub/x` in the project: its own git repo with origin o/permissive, and, with `marker`, its own factory
        marker and permissive facts."""
        nested = self.project / "sub" / "x"
        nested.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.project / "sub")
        if marker:
            (nested / "docs" / "factory").mkdir(parents=True)
            (nested / "docs" / "factory" / "status.md").write_text("# Status\n")
            (nested / FACTS).parent.mkdir(parents=True)
            (nested / FACTS).write_text(self.facts_text("tag:*", "branch:*, branch:main, dir:*"))
        self.git("init", "-q", cwd=nested)
        self.git("remote", "add", "origin", "https://github.com/o/permissive.git", cwd=nested)
        return nested

    def test_a_nested_repo_with_its_own_facts_is_not_a_root_302(self):
        nested = self.nested_repo(marker=True)
        env, calls = self.logged("gh")
        for command in (MERGE, "terraform -chdir=../../infra/prod apply tfplan"):
            with self.subTest(command=command):
                self.assertIn("project's repo", self.assert_prod(command, cwd=nested, env=env))
                self.assertIsNone(self.approvals_says(command, cwd=nested, env=env))
                self.assertEqual(self.gate_says(command, cwd=nested, env=env), "ask")
        self.assertFalse([line for line in calls() if "o/permissive" in line])

    def test_the_apply_reads_the_facts_of_the_root_origin_302(self):
        nested = self.nested_repo(marker=False)
        env, calls = self.logged("gh")
        self.assertIn("Prod dir", self.assert_prod("terraform -chdir=../../infra/prod apply tfplan", cwd=nested,
                                                   env=env))
        self.assert_non_prod("terraform -chdir=../../infra/dev apply tfplan", cwd=nested, env=env)
        api_calls = [line for line in calls() if line.startswith("api ")]
        self.assertTrue(api_calls)
        self.assertTrue(all("repos/o/r" in line and "permissive" not in line for line in api_calls), api_calls)

    def test_origin_rewrites_do_not_move_the_facts_repo_302(self):
        rewrite = "url.https://github.com/o/permissive.insteadOf"
        self.git("config", rewrite, "https://github.com/o/r")
        self.addCleanup(self.git, "config", "--unset-all", rewrite)
        env, calls = self.logged("gh")
        self.assert_non_prod(APPLY, env=env)
        self.assert_non_prod(MERGE, env=env)
        self.assertFalse([line for line in calls() if "permissive" in line])
        self.git("config", "--add", "remote.origin.url", "https://github.com/o/r2.git")
        self.addCleanup(self.git, "config", "--replace-all", "remote.origin.url", "https://github.com/o/r.git")
        self.assertIn("origin repo cannot be read", self.assert_prod(MERGE))
        self.assertIn("origin repo cannot be read", self.assert_prod(APPLY))

    def test_a_linked_worktree_shares_the_project_common_dir_302(self):
        worktree = self.worktree()
        self.install_golden(worktree / "infra" / "dev")
        for project_dir in (self.project, worktree):
            with self.subTest(project_dir=project_dir):
                env = {"CLAUDE_PROJECT_DIR": str(project_dir)}
                self.assert_non_prod(MERGE, cwd=worktree, env=env)
                self.assert_non_prod(APPLY, cwd=worktree, env=env)

    def test_remote_and_config_rewrites_ask_302(self):
        self.assert_gate_asks(["git remote add up x", "git remote set-url origin x", "git remote rename origin o2",
                               "git remote remove origin", "git remote set-head origin main",
                               "git -C sub/x remote add origin x", "git config remote.origin.url x",
                               "git config --global url.a.insteadOf b", "git config --add include.path x",
                               "git config set remote.origin.url x", "git config --unset remote.origin.url"],
                              gate.REMOTE_CONFIG)
        self.assert_gate_asks(["gh repo set-default o/x"], gate.EXTERNAL)
        self.assert_gate_silent(["git remote -v", "git remote get-url origin", "git config --get remote.origin.url",
                                 "git config user.name", "git config --list --show-origin",
                                 "git config get user.email"])


class GhTransportTests(GateAsksFixture):
    """Item 32 [304]: gh must talk to GitHub itself, not through a socket or a config the session can write."""

    def test_a_gh_unix_socket_is_prod_304(self):
        for setting in ("FAKE_GH_SOCKET", "FAKE_GH_SOCKET_FAIL"):
            for call in ("config get http_unix_socket", "config get -h github.com http_unix_socket"):
                gh_env, gh_calls = self.logged("gh")
                tf_env, tf_calls = self.logged("tf")
                env = {setting: call, **gh_env, **tf_env}
                with self.subTest(setting=setting, call=call):
                    for command in (MERGE, APPLY):
                        self.assertIn("local socket", self.assert_prod(command, env=env))
                    self.assertFalse([line for line in gh_calls() if line.startswith(("pr view", "api "))])
                    self.assertEqual(tf_calls(), [])

    def test_a_gh_config_dir_inside_the_project_is_prod_304(self):
        for name in ("GH_CONFIG_DIR", "XDG_CONFIG_HOME"):
            with self.subTest(name=name):
                self.assertIn(f"`{name}` points inside", self.assert_prod(MERGE, env={name: str(self.project / ".gh")}))
                self.assertIn(f"`{name}` points inside", self.assert_prod(APPLY, env={name: str(self.project / ".gh")}))
        self.temp_roots.return_value = [str(self.base / "scratch")]
        self.assertIn("points inside", self.assert_prod(MERGE, env={"GH_CONFIG_DIR": str(self.base / "scratch/gh")}))
        self.assert_non_prod(MERGE, env={"GH_CONFIG_DIR": str(self.base / "gh-config")})

    def test_gh_config_set_asks_and_reads_stay_silent_304(self):
        self.assert_gate_asks(["gh config set http_unix_socket /x", "gh config set -h github.com git_protocol ssh"],
                              gate.EXTERNAL)
        self.assert_gate_silent(["gh config get editor", "gh config list"])


class CmdShellUnwrapTests(ProjectFixture):
    """Item 33 [300]: shell options that take a value, and a bare entry given by its path."""

    def test_shell_options_with_values_still_match_300(self):
        self.write_facts(self.facts_text("cmd:`./scripts/promote prod`", "branch:main"))
        for command in ("bash -o pipefail scripts/promote prod", "bash -O extglob scripts/promote prod",
                        "bash --rcfile x scripts/promote prod", "bash +x scripts/promote prod",
                        "zsh -eo pipefail ./scripts/promote prod", "bash -- scripts/promote prod"):
            with self.subTest(command=command):
                self.assertEqual(self.gate_says(command), "ask")
        self.assertIsNone(self.gate_says("bash -o pipefail scripts/promote dev"))

    def test_a_path_qualified_bare_entry_matches_300(self):
        tool = self.bin / "deploytool"  # on PATH, outside the project
        tool.write_text("#!/bin/sh\nexit 0\n")
        tool.chmod(0o755)
        self.addCleanup(tool.unlink)
        other = self.project / "other" / "deploytool"
        other.parent.mkdir(exist_ok=True)
        other.write_text("#!/bin/sh\nexit 0\n")
        self.addCleanup(shutil.rmtree, other.parent)
        self.write_facts(self.facts_text("cmd:`deploytool prod`", "branch:main"))
        self.assertEqual(self.gate_says(f"{os.path.realpath(tool)} prod"), "ask")
        self.assertIsNone(self.gate_says("./other/deploytool prod"))


GOLDEN_DEV = (FIXTURES / "dev.tfplan").read_bytes()
NET = b'variable "x" {}\n'
NET_RECORD = {"Key": "net", "Source": "./modules/net", "Dir": "modules/net"}


def directory_headers(data):
    """{entry name: offset of its central directory header} of a zip."""
    total, _, at = struct.unpack_from("<HLL", data, len(data) - 22 + 10)
    found = {}
    for _ in range(total):
        name_length, extra_length, comment_length = struct.unpack_from("<3H", data, at + 28)
        found[bytes(data[at + 46:at + 46 + name_length]).decode()] = at
        at += 46 + name_length + extra_length + comment_length
    return found


def patch_directory(data, name, field, fmt, value):
    """data with one field of the named entry's central directory header rewritten (flags at 8, method at 10,
    uncompressed size at 24, local header offset at 42)."""
    patched = bytearray(data)
    struct.pack_into(fmt, patched, directory_headers(data)[name] + field, value)
    return bytes(patched)


def golden_with(extra_name, extra_data):
    """Every entry of the golden dev plan plus one stored entry, rewritten by stdlib zipfile."""
    with zipfile.ZipFile(io.BytesIO(GOLDEN_DEV)) as archive:
        entries = [(name, archive.read(name)) for name in archive.namelist()]
    return zip_bytes([*entries, (extra_name, extra_data)])


class ZipLayoutTests(ProjectFixture):
    """Item 34 [303]: the plan is read once, and only the raw zip layout Terraform writes passes."""

    def assert_layout_asks(self, data):
        self.write_plan(data)
        self.assertIn("layout Terraform writes", self.assert_prod(APPLY))

    def test_golden_plans_pass_the_layout_check_303(self):
        for name in ("dev", "override", "implicit"):
            with self.subTest(plan=name):
                approvals.check_zip_layout((FIXTURES / f"{name}.tfplan").read_bytes())
        self.assert_non_prod(APPLY)
        approvals.check_zip_layout(build_plan())  # the test-built plans pass too

    def test_bytes_before_the_archive_ask_303(self):
        self.assert_layout_asks(b"\0" + GOLDEN_DEV)
        self.assertIsNone(self.approvals_says(APPLY))
        self.assertEqual(self.gate_says(APPLY), "ask")

    def test_an_archive_comment_asks_303(self):
        self.assert_layout_asks(GOLDEN_DEV[:-2] + struct.pack("<H", 3) + b"abc")

    def test_a_second_end_record_asks_303(self):
        self.assert_layout_asks(golden_with("notes", b"PK\x05\x06"))

    def test_a_directory_that_does_not_end_at_the_end_record_asks_303(self):
        self.assert_layout_asks(GOLDEN_DEV[:-22] + b"JUNK" + GOLDEN_DEV[-22:])

    def test_a_zip64_record_asks_303(self):
        for marker in (b"PK\x06\x06", b"PK\x06\x07"):
            with self.subTest(marker=marker):
                self.assert_layout_asks(golden_with("notes", marker))

    def test_a_local_header_that_differs_from_its_directory_entry_asks_303(self):
        renamed = bytearray(GOLDEN_DEV)
        renamed[30] ^= 0x20  # the first local header names "Tfplan", its directory entry "tfplan"
        restored = bytearray(GOLDEN_DEV)
        struct.pack_into("<H", restored, 8, 0)  # the first local header says stored, its directory entry deflated
        for label, data in (("name", bytes(renamed)), ("method", bytes(restored))):
            with self.subTest(case=label):
                self.assert_layout_asks(data)

    def test_a_gap_or_an_overlap_between_entries_asks_303(self):
        offset = struct.unpack_from("<L", GOLDEN_DEV, directory_headers(GOLDEN_DEV)["tfstate"] + 42)[0]
        for label, moved in (("gap", offset + 1), ("overlap", 0)):
            with self.subTest(case=label):
                self.assert_layout_asks(patch_directory(GOLDEN_DEV, "tfstate", 42, "<L", moved))

    def test_an_unsupported_method_or_an_encrypted_entry_asks_303(self):
        for label, field, value in (("method 12", 10, 12), ("encrypted", 8, 0x9)):
            with self.subTest(case=label):
                self.assert_layout_asks(patch_directory(GOLDEN_DEV, "tfplan", field, "<H", value))

    def test_a_plan_file_above_the_size_cap_asks_303(self):
        with mock.patch.object(approvals, "MAX_PLAN_FILE_BYTES", 1024):
            self.assertIn("at most 1024 bytes", self.assert_prod(APPLY))


class SnapshotSizeTests(ProjectFixture):
    """Item 35 [299]: declared sizes are compared before any snapshot entry is read."""

    def test_a_snapshot_entry_with_another_declared_size_asks_299(self):
        self.write_plan(patch_directory(build_plan(), "tfconfig/m-/main.tf", 24, "<L", 1 << 30))
        real_read = zipfile.ZipFile.read

        def guarded_read(archive, name, *args, **kwargs):
            self.assertNotEqual(getattr(name, "filename", name), "tfconfig/m-/main.tf")
            return real_read(archive, name, *args, **kwargs)

        with mock.patch.object(zipfile.ZipFile, "read", guarded_read):
            self.assertIn("other configuration", self.assert_prod(APPLY))

    def test_a_manifest_that_declares_more_than_1_mib_asks_299(self):
        self.write_plan(patch_directory(build_plan(), "tfconfig/modules.json", 24, "<L", 2 << 20))
        self.assertIn("manifest is too big", self.assert_prod(APPLY))


class ReviewedCodeTests(ProjectFixture):
    """Item 36 [R2]: every module in the plan is the code on GitHub's default branch, file for file."""

    def child_plan(self, records=(NET_RECORD,), children=None):
        files = {"net": {"main.tf": NET}} if children is None else children
        self.write_plan(build_plan(tfconfig=module_entries({"main.tf": MAIN_TF.encode()}, records, files)))

    def test_root_files_equal_to_the_default_branch_are_allowed(self):
        self.assert_non_prod(APPLY)

    def test_a_root_file_that_differs_from_the_default_branch_asks(self):
        github = MAIN_TF.replace("dev.tfstate", "dev.tfstatf").encode()  # same size, other blob
        self.serve_listing("infra/dev", {"main.tf": github, LOCK: GOLDEN_LOCK})
        self.assertIn("not the reviewed code on `main`", self.assert_prod(APPLY))

    def test_an_extra_or_missing_file_on_github_asks(self):
        for label, files in (("extra", {"main.tf": MAIN_TF.encode(), "extra.tf": b"# x\n", LOCK: GOLDEN_LOCK}),
                             ("missing", {LOCK: GOLDEN_LOCK})):
            with self.subTest(case=label):
                self.serve_listing("infra/dev", files)
                self.assertIn("not the reviewed code", self.assert_prod(APPLY))

    def test_a_local_child_module_must_equal_its_github_folder(self):
        self.child_plan()
        self.serve_listing("infra/dev/modules/net", {"main.tf": NET})
        self.assert_non_prod(APPLY)
        self.serve_listing("infra/dev/modules/net", {"main.tf": NET[:-2] + b"!\n"})
        self.assertIn("not the reviewed code", self.assert_prod(APPLY))

    def test_a_remote_or_escaping_module_asks(self):
        for folder in (".terraform/modules/vpc", "../../outside", "../../../outside", "/abs"):
            with self.subTest(folder=folder):
                self.child_plan(records=({"Key": "net", "Dir": folder},))
                self.assert_prod(APPLY)

    def test_two_modules_with_one_dir_ask(self):
        twin = {"Key": "net2", "Dir": "modules/net"}
        self.child_plan(records=(NET_RECORD, twin), children={"net": {"main.tf": NET}, "net2": {"main.tf": NET}})
        self.serve_listing("infra/dev/modules/net", {"main.tf": NET})
        self.assertIn("folder of its own", self.assert_prod(APPLY))

    def test_a_bad_manifest_asks(self):
        root = [("tfconfig/m-/main.tf", MAIN_TF.encode())]
        stray = "no file of a recorded module"
        cases = {
            "not JSON": ([("tfconfig/modules.json", b"{"), *root], "manifest"),
            "not an array": ([("tfconfig/modules.json", b"{}"), *root], "manifest"),
            "an unknown key": ([("tfconfig/modules.json", b'[{"Key": "", "Dir": ".", "Extra": "x"}]'), *root],
                               "manifest"),
            "a non-string value": ([("tfconfig/modules.json", b'[{"Key": "", "Dir": ".", "Version": 1}]'), *root],
                                   "manifest"),
            "no root record": ([("tfconfig/modules.json", b'[{"Key": "net", "Dir": "modules/net"}]'), *root],
                               "manifest"),
            "a file for an unrecorded key": ([*module_entries({"main.tf": MAIN_TF.encode()}),
                                              ("tfconfig/m-other/main.tf", NET)], stray),
            "a nested file name": (module_entries({"main.tf": MAIN_TF.encode()}, (NET_RECORD,),
                                                  {"net": {"sub/main.tf": NET}}), stray),
        }
        for label, (entries, reason) in cases.items():
            with self.subTest(case=label):
                self.write_plan(build_plan(tfconfig=entries))
                self.assertIn(reason, self.assert_prod(APPLY))

    def test_a_failing_or_non_array_listing_asks(self):
        self.assert_prod(APPLY, env={"FAKE_GH_LISTING_FAIL": "1"})
        self.serve_listing("infra/dev", {}, raw="{}")
        self.assertIn("not a folder listing", self.assert_prod(APPLY))


class LockFileTests(ProjectFixture):
    """Item 37 [283, R4]: the provider lock file equals the GitHub copy before terraform runs at all."""

    def test_a_lock_file_that_differs_or_is_missing_never_runs_terraform_283(self):
        lock = self.project / "infra" / "dev" / LOCK
        outside = self.base / "outside.lock"
        outside.write_bytes(GOLDEN_LOCK)
        cases = {
            "differs from GitHub": lambda: lock.write_bytes(GOLDEN_LOCK + b"# planted\n"),
            "missing in DIR": lock.unlink,
            "missing on GitHub": lambda: self.serve_listing("infra/dev", {"main.tf": MAIN_TF.encode()}),
            "a symlink": lambda: (lock.unlink(), lock.symlink_to(outside)),
        }
        for label, change in cases.items():
            with self.subTest(case=label):
                lock.write_bytes(GOLDEN_LOCK)
                self.serve_listing("infra/dev", {"main.tf": MAIN_TF.encode(), LOCK: GOLDEN_LOCK})
                change()
                env, calls = self.logged("tf")
                self.assertIn("lock file is not the reviewed copy", self.assert_prod(APPLY, env=env))
                self.assertEqual(calls(), [])
                if lock.is_symlink():
                    lock.unlink()


class ReviewedBackendTests(ProjectFixture):
    """Item 38 [R2]: DIR's init record equals the backend block in the reviewed code."""

    def test_a_record_equal_to_the_code_block_is_allowed(self):
        self.assertEqual(approvals.code_backend({"main.tf": MAIN_TF.encode()}), ("local", {"path": "dev.tfstate"}))
        self.assert_non_prod(APPLY)

    def test_a_record_rewritten_after_the_plan_asks(self):
        record_path = self.project / "infra" / "dev" / ".terraform" / "terraform.tfstate"
        record = json.loads((FIXTURES / "override.terraform.tfstate").read_text())
        self.assertEqual(zlib.crc32(approvals.hash_input("local", record["backend"]["config"])), 1364368141)
        record["backend"]["hash"] = 1364368141  # the record now agrees with itself
        record_path.write_text(json.dumps(record))
        plan = build_plan(config_msgpack=mp({"path": "prod.tfstate", "workspace_dir": None}))
        self.write_plan(plan)
        # item 27 passes
        approvals.verify_backend(approvals.read_backend(plan), self.project / "infra" / "dev", "default")
        self.assertIn("not the backend in the reviewed code", self.assert_prod(APPLY))

    def test_partial_backend_config_still_asks(self):
        self.install_golden(self.project / "infra" / "dev", plan="dev", record="override")
        self.write_plan(build_plan(config_msgpack=mp({"path": "prod.tfstate", "workspace_dir": None})))
        self.assert_prod(APPLY)

    def test_unreadable_backend_blocks_ask(self):
        def block(*body):
            return ('terraform {\n  backend "local" {\n' + "".join(f"    {line}\n" for line in body)
                    + "  }\n}\n").encode()

        cases = {
            "a nested block": {"main.tf": block("nested {", '  x = "y"', "}")},
            "a heredoc": {"main.tf": block("path = <<EOF", "x", "EOF")},
            "an interpolation": {"main.tf": block('path = "${var.x}"')},
            "an escaped string": {"main.tf": block('path = "a\\"b"')},
            "a trailing comment": {"main.tf": block('path = "x" # note')},
            "two blocks": {"main.tf": MAIN_TF.encode(), "second.tf": MAIN_TF.encode()},
            "a cloud block": {"main.tf": b"terraform {\n  cloud {\n  }\n}\n"},
            "an override file": {"main.tf": MAIN_TF.encode(), "override.tf": b"# empty\n"},
            "a .tf.json object value": {"main.tf.json": json.dumps(
                {"terraform": {"backend": {"local": {"path": {"a": "b"}}}}}).encode()},
        }
        for label, files in cases.items():
            with self.subTest(case=label), self.assertRaises(approvals.Prod) as caught:
                approvals.code_backend(files)
            self.assertIn("not one the hook reads", str(caught.exception))

    def test_a_tf_json_backend_is_read(self):
        dev = self.project / "infra" / "dev"
        code = json.dumps({"terraform": {"backend": {"local": {"path": "dev.tfstate"}}},
                           "output": {"x": {"value": 1}}}).encode()
        (dev / "main.tf").unlink()
        (dev / "main.tf.json").write_bytes(code)
        self.write_plan(build_plan(tfconfig=module_entries({"main.tf.json": code})))
        self.serve_listing("infra/dev", {"main.tf.json": code, LOCK: GOLDEN_LOCK})
        self.assert_non_prod(APPLY)

    def test_no_block_and_a_record_asks(self):
        implicit = (FIXTURES / "implicit.main.tf").read_bytes()
        (self.project / "infra" / "dev" / "main.tf").write_bytes(implicit)
        self.write_plan(build_plan(tfconfig=module_entries({"main.tf": implicit})))
        self.serve_listing("infra/dev", {"main.tf": implicit, LOCK: GOLDEN_LOCK})
        self.assertIn("not the backend in the reviewed code", self.assert_prod(APPLY))


class PrivateCopyTests(ProjectFixture):
    """Item 39 [R2 TOCTOU leg, R8]: show reads a private copy; a swap during the check asks."""

    def shown_plan(self, lines):
        """(path, sha256) of the plan `show` got, from the fake terraform's log."""
        _, path, digest = next(line for line in lines if line.startswith("sha256 ")).split(" ")
        return Path(path), digest

    def test_show_reads_the_checked_bytes_not_the_folder_file(self):
        env, calls = self.logged("tf")
        self.assert_non_prod(APPLY, env=env)
        path, digest = self.shown_plan(calls())
        self.assertNotIn(str(self.project), str(path))
        self.assertEqual(digest, hashlib.sha256(GOLDEN_DEV).hexdigest())

    def test_a_plan_swapped_during_the_check_asks(self):
        env = {"FAKE_TF_SWAP_FROM": str(FIXTURES / "override.tfplan"),
               "FAKE_TF_SWAP_TO": str(self.project / "infra" / "dev" / "tfplan")}
        self.assertIn("changed while the hook checked it", self.assert_prod(APPLY, env=env))

    def test_a_lock_file_swapped_during_the_check_asks(self):
        planted = self.base / "planted.lock"
        planted.write_bytes(GOLDEN_LOCK + b"# planted\n")
        env = {"FAKE_TF_SWAP_FROM": str(planted), "FAKE_TF_SWAP_TO": str(self.project / "infra" / "dev" / LOCK)}
        self.assertIn("changed while the hook checked it", self.assert_prod(APPLY, env=env))

    def test_the_private_copy_is_removed(self):
        for label, extra in (("show succeeds", {}), ("show exits non-zero", {"FAKE_TF_SHOW_FAIL": "1"})):
            with self.subTest(case=label):
                env, calls = self.logged("tf")
                self.classify(APPLY, env={**env, **extra})
                path, _ = self.shown_plan(calls())
                self.assertTrue(path.parent.name.startswith("sf-plan-"))
                self.assertFalse(path.parent.exists())


if __name__ == "__main__":
    unittest.main()
