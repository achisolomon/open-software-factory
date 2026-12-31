"""The REST (`gh api`) forms of the gh commands the gate knows, for sessions where GraphQL is refused (Claude's cloud).

Every row runs under both `Approvals: prod-only` and `no-wait`. A REST form may never be easier than its gh command.
Nothing real runs: the fake `gh` of test_approvals_hook.py serves only REST, like a cloud session."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_approvals_hook as tah  # noqa: E402
from test_owner_approval_matrix import NONPROD, NW_NONPROD, NW_PROD, PROD, SHA  # noqa: E402
from test_owner_policy import NoWaitFixture  # noqa: E402

import approvals  # noqa: E402
import gate  # noqa: E402
import gh_rest  # noqa: E402
import owner_policy  # noqa: E402
import pr_green_guard  # noqa: E402

R = "repos/acme/app"
CREATE = f"gh api -X POST {R}/pulls -f title=t -f head=feature-x -f base=dev -f body=b"
MERGE = f"gh api -X PUT {R}/pulls/12/merge -f sha={SHA} -f merge_method=squash"
DISPATCH = f"gh api -X POST {R}/actions/workflows/dev-deploy.yml/dispatches -f ref=dev"
RERUN = f"gh api -X POST {R}/actions/runs/55/rerun-failed-jobs"
UPDATE = f"gh api -X PUT {R}/pulls/12/update-branch"
HELD = ("never", "rewrite", "irreversible", "production")
CLOUD = {"CLAUDE_CODE_REMOTE": "true"}

# (command, prod-only, no-wait); "held" is an ask under prod-only and any deny under no-wait
ROWS = [
    # open a PR
    (CREATE, "go", "go"),
    (f"gh api {R}/pulls -f title=t -f head=feature-x -f base=dev -F draft=true", "go", "go"),
    (f"gh api --method=POST /{R}/pulls -f title=t -f head=f/x -f base=main -F body=@body.md --jq .html_url", "go", "go"),
    (f"gh api -X POST {R}/pulls -f title='a \"b\" c $5' -f head=feature-x -f base=dev", "go", "go"),
    (f"cd docs && {CREATE}", "go", "go"),
    # edit a PR
    (f"gh api -X PATCH {R}/pulls/12 -f body=b", "go", "go"),
    (f"gh api -X PATCH {R}/pulls/12 -f title=t -F body=@body.md", "go", "go"),
    (f"gh api -X PATCH {R}/pulls/12 -f state=closed", "go", "go"),
    (f"gh api -X PATCH {R}/pulls/12 -f base=dev", "held", "go"),
    # merge
    (MERGE, "go", "go"),
    (f"gh api -X PUT {R}/pulls/12/merge -f sha={SHA} -f commit_title=t -F commit_message=@m.txt", "go", "go"),
    # state of a PR, review threads
    (f"gh api -X POST {R}/pulls/12/ccr/ready_for_review", "go", "go"),
    (f"gh api -X POST {R}/pulls/12/ccr/convert_to_draft", "go", "go"),
    (f"gh api -X POST {R}/pulls/12/ccr/comments/99/resolve", "held", "go"),  # as the resolveReviewThread mutation
    (f"gh api -X POST {R}/pulls/12/ccr/comments/99/unresolve", "held", "go"),
    # labels, same owner as `gh label`
    (f"gh api -X POST {R}/labels -f name=bug -f color=ff0000", "go", "go"),
    (f"gh api -X PATCH {R}/labels/type:bug -f color=00ff00", "go", "go"),
    (f"gh api -X PATCH {R}/labels/good%20first%20issue -f new_name='starter issue'", "go", "go"),
    ("gh api -X POST repos/acme/infra/labels -f name=bug", "go", "go"),
    # runs and workflows
    (RERUN, "go", "go"),
    (f"gh api -X POST {R}/actions/runs/55/rerun", "go", "go"),
    (UPDATE, "go", "go"),
    # reads with a run-time value
    (f'gh api "{R}/actions/runs/$R/jobs"', "go", "go"),
    (f'gh api "{R}/actions/runs/${{R}}/jobs" --jq ".jobs[$i].name"', "go", "go"),
    ('for r in a b; do gh api "repos/acme/$r/labels?per_page=100" --jq ".[].name"; done', "go", "go"),
    (f'gh api "{R}/commits/$(git rev-parse HEAD)/check-runs"', "go", "go"),
    (f'gh api -X GET search/issues -f q="$Q"', "go", "go"),
    (f'gh api {R}/pulls --jq "$FILTER"', "go", "go"),
    (f'N=$(gh api "{R}/pulls/$P" --jq .number); if [ "$N" = 1 ]; then echo "$N"; fi', "go", "go"),
    (f'while IFS= read -r n; do gh api "{R}/pulls/$n" | sed -n 1,20p; done < list.txt', "go", "go"),
    (f'for i in $(seq 1 5); do gh api "{R}/pulls?page=$i" | tee out.json; done', "go", "go"),
    (f'while read -r n; do gh api "{R}/pulls/$n" | jq .state 2>/dev/null; done < list.txt', "go", "go"),
]

HELD_ROWS = [
    # open: not literal, not the own repo, a file or a second value for what decides
    f"gh api -X POST {R}/pulls -f title=t -f head=$B -f base=dev", f'gh api -X POST {R}/pulls -f title=t -f head="$B" -f base=dev',
    f"gh api -X POST {R}/pulls -f title=t -f base=dev", f"gh api -X POST {R}/pulls -f title=t -f head=x:y -f base=dev",
    f"gh api -X POST {R}/pulls -f title=t -f head=x -F base=@base.txt", f"gh api -X POST {R}/pulls -f head=x -f base=dev -F title=t -f base=main",
    f"gh api -X POST {R}/pulls -f title=t -f head=x -f base=dev -f head_repo=evilorg/x", f"gh api -X POST {R}/pulls --input pr.json",
    f"{CREATE} --input pr.json", "gh api -X POST repos/evilorg/x/pulls -f title=t -f head=x -f base=dev",
    "gh api -X POST repos/acme/infra/pulls -f title=t -f head=x -f base=dev", f"{CREATE} --hostname ghe.example",
    f"GH_HOST=ghe.example {CREATE}", f"GH_REPO=evilorg/x {CREATE}", f"export GH_HOST=ghe.example; {CREATE}",
    "gh api -X POST repos/{owner}/{repo}/pulls -f title=t -f head=x -f base=dev", f"{CREATE} -H 'X-HTTP-Method-Override: PUT'",
    f"{CREATE} -H 'X-Other: 1'", f"gh api -X POST '{R}/pulls?_method=DELETE' -f title=t -f head=x -f base=dev",
    f"gh api -X POST '{R}/pulls?a=b' -f title=t -f head=x -f base=dev", "gh api -X POST repos/acme/app/../infra/pulls -f title=t -f head=x -f base=dev",
    "gh api -X POST repos/acme/app%2Fpulls -f title=t -f head=x -f base=dev", f"gh api -X POST {R}//pulls -f title=t -f head=x -f base=dev",
    f"gh api -X POST {R}/pulls {R}/labels -f title=t -f head=x -f base=dev", f"{CREATE} $EXTRA", f'{CREATE} "$EXTRA"',
    f"gh api -X POST {R}/pulls -f 'title[]=t' -f head=x -f base=dev", f"echo -f base=main | xargs {CREATE}",
    f"gh api -X POST {R}/pulls -f title=t -f head=refs/heads/x -f base=dev", f"gh -R acme/app api -X POST {R}/pulls -f head=x",
    f"gh api -X POST {R}/pulls -F title=\"$T\" -f head=x -f base=dev", f"{CREATE} -f body=\"$GITHUB_TOKEN\"",
    f'{CREATE} -f body="$(cat body.md)"', f'gh api {R}/issues/5/comments -f body="$B"',
    # edit
    f"gh api -X PATCH {R}/pulls/12 -f base=production", f"gh api -X PATCH {R}/pulls/12 -f title=t -f base=production",
    f"gh api -X PATCH {R}/pulls/12 -F base=@b.txt", f"gh api -X PATCH {R}/pulls/12 -f base=refs/heads/dev",
    f"gh api -X PATCH {R}/pulls/12 -f base=dev -f base=production", f"gh api -X PATCH {R}/pulls/12 --input b.json",
    f"gh api -X PATCH {R}/pulls/12 -f state=merged", "gh api -X PATCH repos/acme/infra/pulls/12 -f body=b",
    f"gh api -X PATCH {R}/pulls/$N -f body=b", f'gh api -X PATCH "{R}/pulls/$N" -f body=b', f"gh api -X PATCH {R}/pulls/12",
    f"gh api -X POST {R}/pulls/12 -f title=t",
    # merge
    f"gh api -X PUT {R}/pulls/12/merge", f"gh api -X PUT {R}/pulls/12/merge -f merge_method=squash", f"{MERGE} -f sha=def456",
    f"gh api -X PUT {R}/pulls/12/merge -f sha=def456", f"gh api -X PUT {R}/pulls/12/merge -F sha=@sha.txt", f"{MERGE} --input m.json",
    f"gh api -X PUT {R}/pulls/12/merge -f sha=\"$S\"", f"cd docs && {MERGE}", f"GH_REPO=acme/app {MERGE}", f"env A=1 {MERGE}",
    f"GH_CONFIG_DIR=/x {MERGE}", f"{MERGE} && ls", f"{MERGE} --hostname github.com", f"{MERGE} -f commit=x", f"{MERGE} -X POST",
    f"gh api -X PUT {R}/pulls/0/merge -f sha={SHA} {R}/pulls/12/merge", f"gh api -X PUT repos/acme/infra/pulls/12/merge -f sha={SHA}",
    f"gh api -X PUT https://api.github.com/{R}/pulls/12/merge -f sha={SHA}", f"gh api -X PUT {R}/pulls/12/merge/ -f sha={SHA}",
    f"gh api -X PUT {R}/pulls/12%2Fmerge -f sha={SHA}", f"for n in 12; do gh api -X PUT {R}/pulls/$n/merge -f sha={SHA}; done",
    f"gh api {R}/merges -f base=dev -f head=x",
    # auto-merge merges later, with no proof
    f"gh api -X PUT {R}/pulls/12/ccr/auto_merge -f merge_method=squash", f"gh api -X PUT {R}/pulls/12/ccr/auto_merge",
    f"gh api -X POST {R}/pulls/12/ccr/auto_merge", f"gh api -X PUT {R}/pulls/12/ccr/auto_merge -f sha={SHA}",
    f"gh api -X PUT {R}/pulls/12/ccr/auto_merge/ -f merge_method=squash",
    # others
    "gh api -X POST repos/evilorg/x/pulls/12/ccr/ready_for_review", f"gh api -X POST {R}/pulls/12/ccr/ready_for_review -f x=y",
    f"gh api -X POST {R}/pulls/12/ccr/other", "gh api -X POST repos/evilorg/x/labels -f name=bug", f"gh api -X DELETE {R}/labels/bug",
    f"gh api -X PATCH {R}/labels/..%2F..%2Fpulls -f name=x", f"gh api -X PATCH {R}/labels/a%2Fb -f color=ffffff",
    f"gh api -X POST {R}/labels -F name=@.git/config", "gh api -X POST repos/evilorg/x/pulls/12/ccr/comments/9/resolve",
    f"{RERUN} -F enable_debug_logging=true", f"gh api -X POST {R}/actions/jobs/55/rerun", "gh api -X POST repos/acme/infra/actions/runs/55/rerun",
    f"cd docs && {RERUN}", f"{DISPATCH} -f ref=main", f"gh api -X POST {R}/actions/workflows/prod.yml/dispatches -f ref=main",
    f"{DISPATCH} -f 'inputs[env]=production'", f"{DISPATCH} -F 'inputs[env]=@x'", f"{DISPATCH} --input x.json",
    f"gh api -X POST {R}/actions/workflows/dev-deploy.yml/dispatches -f ref=refs/heads/dev", f"cd docs && {DISPATCH}",
    f"gh api -X POST {R}/dispatches -f event_type=deploy", f"gh api -X PUT {R}/environments/production",
    # reads a run-time value could turn into something else
    f"gh api {R}/actions/runs/$R/jobs", f'gh api $X "{R}/pulls"', f'gh api "$X"', 'gh api "$X/pulls"', f'gh api "{R}/pulls" "$X"',
    f'gh api "{R}/pulls" $X', f'gh api "{R}/$@"', f'gh api "{R}/${{A[@]}}"', f'gh api "{R}/$A[@]"', f'gh api "{R}/${{@:1}}"', f'gh api "{R}/$*"',
    f'gh api -X "$M" "{R}/pulls/12"', f'gh api --method="$M" {R}/pulls/12', f'gh api --hostname "$H" {R}/pulls', f'gh api -H "$H" {R}/pulls',
    f'gh api {R}/issues -F "$F" -X GET', f'gh api -X GET {R}/issues --input "$F"', f'gh api -q"$X" --jq -XDELETE {R}/labels/bug',
    f'gh api -X DELETE "{R}/labels/$L"', f'gh api "{R}/pulls/$N/merge" -X PUT', f'gh api "{R}/pulls/$N" -f state=closed',
    f'gh api "{R}/labels/$L" -XDELETE', f'IFS=/ ; gh api {R}/$X', f'gh api "{R}/pulls/$N"/$M', f'gh api "{R}/$N"?per_page=1',
    f'gh api "{R}/`x`$@"', f'gh api "{R}/$(echo "(")$@)"', f"echo '-X DELETE' | xargs gh api \"{R}/labels/$L\"",
    f'gh $V "{R}/pulls"', f'gh api "graphql$X" -f query="$Q"', f'gh api graphql -f query="$Q"', f'gh "$A" "{R}/pulls"',
    f'gh -R "$X" api "{R}/pulls"', f'gh api "https://$H/{R}/pulls"', f'gh api "//$H/x"',
    f'gh api "{R}/$AB[@]"', f'gh api {R}/pulls --jq "$1" -F "$F"', f'gh api {R}/pulls --cache "$C"', f'gh api "{R}/pulls/$N" --jq=. -iXPATCH',
    # a name reference makes "$A" several words
    f"declare -n A='B[@]'; gh api \"{R}/$A\"", f"de'c'lare -n A='B[@]'; gh api \"{R}/$A\"", f'eval "$X"; gh api "{R}/$A"',
    f"dec\\\nlare -n A='B[@]'; B=(bug -X DELETE); gh api \"{R}/labels/$A\"", f'Z=1 . ./x.sh; gh api "{R}/$A"',
    f'command -p . ./x.sh; gh api "{R}/$A"', f'2>/dev/null . ./x.sh; gh api "{R}/$A"', f'trap "$Q" DEBUG; gh api "{R}/$A"',
    f'mapfile -c 1 -C "$Q" L < f; gh api "{R}/$A"', f'alias z="$Q"\nz; gh api "{R}/$A"', f'enable -f ./x.so foo; gh api "{R}/$A"',
    f'gh() {{ command gh -X DELETE "$1"; }}; gh api "{R}/$A"', f'PATH=.:$PATH; gh api "{R}/$A"', f'GH_HOST=x.example gh api "{R}/$A"',
    f'Aé=(bug -X DELETE); gh api "{R}/labels/$Aé[@]"', f'gh api --hostname x.example "{R}/$A"',
    # special variables, and forms the strict rule does not read
    f'[[ $x ]] && gh api "{R}/$A"', f'gh api "{R}/${{A:-x}}"', f'echo a # note\ngh api "{R}/$A"', f'F=-v; printf "$F" PATH .; gh api "{R}/$A"',
    f'for PATH in .; do gh api "{R}/$A"; done', f'printf -v PATH .; gh api "{R}/$A"', f'read -r PATH < f; gh api "{R}/$A"',
    f"printf -v 'BASH_ALIASES[gh]' x\ngh api \"{R}/$A\"", f': "${{BASH_ALIASES[gh]:=x}}"\ngh api "{R}/$A"', f"read -r 'BASH_ALIASES[gh]' < f; gh api \"{R}/$A\"",
    f'HTTPS_PROXY=http://x.example; gh api "{R}/$A"', f'path=.; gh api "{R}/$A"', f"test -v 'a[$(x)]'; gh api \"{R}/$A\"",
    # text a shell reads twice
    f'bash <<EOF\ngh api "{R}/$A"\nEOF', f'cat <<EOF | sh\ngh api "{R}/$A"\nEOF', f'npx -c "gh api \\"{R}/$A\\""',
    f'watch gh api "{R}/labels/$A"', f'env -S "gh api \\"{R}/labels/$A\\""', f'ssh h "gh api \\"{R}/labels/$A\\""',
    f'bash -c "gh api \\"{R}/$A\\""', f"x=`gh api \"{R}/$A\"`", f'gh api "{R}/$A" #' + "x" * 4000,
    f'. ./x.sh; gh api "{R}/$A"', f'source x.sh && gh api "{R}/$A"', f'$D -n A=B; gh api "{R}/$A"', f'for i in 1 2; do gh api "{R}/$A"; typeset -n A=B; done',
]


class RestFixture(NoWaitFixture):
    def setUp(self):
        super().setUp()
        self.set_run()

    def set_run(self, **changes):
        info = tah.run_info(head_repository={"full_name": "acme/app"}, path=".github/workflows/dev-deploy.yml")
        (self.base / "run.json").write_text(json.dumps({**info, **changes}))

    def prod_only(self):
        self.write_facts(self.facts_text(PROD + ", dir:.github/workflows/prod.yml", NONPROD + ", dir:.github/workflows/dev-deploy.yml"))

    def set_pr(self, **changes):
        self.set_view(tah.pr_view(url="https://github.com/acme/app/pull/12", **changes))

    def assert_all(self, commands, expected, **kwargs):
        """expected: a verdict, a tuple of verdicts, or "held" for any ask (prod-only) or deny (no-wait)."""
        with ThreadPoolExecutor(os.cpu_count() or 2) as pool:
            answers = list(pool.map(lambda c: self.gate(c, **kwargs), commands))
        for command, (found, reason) in zip(commands, answers):
            with self.subTest(command=command):
                self.assertIn(found, expected if isinstance(expected, tuple) else (expected,), f"{command}: {reason}")


# (command, verdict): the same under every approval mode, because issue work never asks
ISSUE_ROWS = [
    # issue links and labels: each is put back with one call, and `gh issue edit --remove-label` already goes
    (f"gh api -X POST {R}/issues/12/sub_issues -F sub_issue_id=99", "go"),
    (f"gh api -X DELETE {R}/issues/12/sub_issue -F sub_issue_id=99", "go"),
    ("gh api -X DELETE repos/acme/infra/issues/12/sub_issue -F sub_issue_id=99", "go"),
    (f"gh api -X POST {R}/issues/12/dependencies/blocked_by -F issue_id=99", "go"),
    (f"gh api -X DELETE {R}/issues/12/dependencies/blocked_by/99", "go"),
    (f"gh api -X DELETE {R}/issues/12/labels/status:in-progress", "go"),
    (f"gh api -X DELETE {R}/issues/12/labels", "held"),  # every label at once
    (f"gh api -X DELETE {R}/issues/12/labels/", "held"),
    (f"gh api -X DELETE {R}/labels/status:in-progress", "held"),  # the label itself, off every issue
    (f"gh api -X DELETE {R}/issues/comments/12", "held"),
    (f"gh api -X DELETE {R}/issues/12/lock", "held"),
    (f"gh api -X DELETE {R}/issues/12/labels/../../comments/12", "held"),
    (f"gh api -X DELETE {R}/issues/12/sub_issue/../../../git/refs/heads/dev", "held"),
    ("gh api -X DELETE repos/evil/app/issues/12/sub_issue -F sub_issue_id=99", "held"),
    ("gh api -X DELETE repos/evil/app/issues/12/dependencies/blocked_by/99", "held"),
    ("gh api -X DELETE repos/evil/app/issues/12/labels/x", "held"),
]


class VerdictTests(RestFixture):
    def test_rows_under_no_wait(self):
        for expected in ("go", "held"):
            self.assert_all([c for c, _, e in ROWS if e == expected], expected if expected == "go" else HELD)

    def test_rows_under_prod_only(self):
        self.prod_only()
        for expected in ("go", "held"):
            self.assert_all([c for c, e, _ in ROWS if e == expected], expected if expected == "go" else "ask")

    def test_attack_forms_are_held_under_no_wait(self):
        self.assert_all(HELD_ROWS, HELD)

    def test_attack_forms_ask_under_prod_only(self):
        self.prod_only()
        self.assert_all(HELD_ROWS, "ask")

    def test_all_a_missing_line_and_unreadable_facts_ask_as_before(self):
        commands = [c for c, _, _ in ROWS]
        for facts in (self.facts_text("branch:main", "branch:dev", "all"), "# no approvals line\n",
                      self.facts_text("main is prod", "branch:dev"), self.facts_text("main is prod", "branch:dev", "no-wait")):
            self.write_facts(facts)
            self.assert_all([c for c in commands if not c.startswith("while")], "ask")

    def test_issue_links_and_labels_go_under_every_mode(self):
        for mode in ("no-wait", "prod-only", "all"):
            self.write_facts(self.facts_text(NW_PROD, NW_NONPROD, mode) if mode == "no-wait" else
                             self.facts_text("branch:main", "branch:dev", mode))
            for expected in ("go", "held"):
                self.assert_all([c for c, e in ISSUE_ROWS if e == expected],
                                "go" if expected == "go" else HELD if mode == "no-wait" else "ask")

    def test_a_long_command_is_judged_in_time(self):
        self.prod_only()
        start = time.monotonic()
        self.assert_gate("\n" * 60000 + f'gh api "{R}/labels/$A"; gh pr merge 12 --admin', "ask")
        self.assertLess(time.monotonic() - start, 5)

    def test_a_working_copy_alone_frees_no_proof(self):
        self.write_facts(self.facts_text(NW_PROD, NW_NONPROD, "no-wait"), github=self.facts_text("branch:main, branch:dev", "branch:x"))
        self.assert_all([MERGE, DISPATCH, f"gh api -X PATCH {R}/pulls/12 -f base=dev", f"gh api -X POST {R}/pulls/12/ccr/comments/9/resolve"],
                        HELD)


class MergeTests(RestFixture):
    """A REST merge needs the proof of `gh pr merge`, and what gh itself checks before it merges."""

    BLOCKERS = {
        "production base": ({"baseRefName": "production"}, "production"), "main base": ({"baseRefName": "main"}, "production"),
        "red": ({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "FAILURE"}]}, "rewrite"),
        "pending": ({"statusCheckRollup": [{"status": "IN_PROGRESS"}]}, "rewrite"),
        "red status": ({"statusCheckRollup": [{"state": "FAILURE"}, {"status": "COMPLETED", "conclusion": "SUCCESS"}]}, "rewrite"),
        "no checks": ({"statusCheckRollup": []}, "rewrite"), "draft": ({"isDraft": True}, "rewrite"),
        "another head": ({"headRefOid": "def456"}, "rewrite"), "fork": ({"isCrossRepository": True}, "production"),
        "unknown fork": ({"isCrossRepository": None}, "production"), "closed": ({"state": "closed"}, "rewrite"),
        "facts change": ({"files": [{"path": tah.FACTS}]}, "production"),
        "renamed away": ({"files": [{"path": "a.yml", "previous_filename": ".github/workflows/prod.yml"}]}, "production"),
        "partial files": ({"changedFiles": 2}, "production"), "partial runs": ({"run_count": 2}, "rewrite"),
        "partial statuses": ({"status_count": 3}, "rewrite"),
        **{f"state {s}": ({"mergeable_state": s}, "rewrite") for s in ("blocked", "behind", "dirty", "draft", "unknown", None, "odd")},
    }

    def test_each_blocker_holds_the_merge(self):
        for case, (change, expected) in self.BLOCKERS.items():
            with self.subTest(case=case):
                self.set_pr(**change)
                reason = self.assert_gate(MERGE, expected)
                if expected == "rewrite":
                    self.assertIn(f"gh api -X PUT {R}/pulls/<number>/merge -f sha=<head sha>", reason)

    def test_each_blocker_asks_under_prod_only(self):
        self.prod_only()
        for case, (change, _) in self.BLOCKERS.items():
            with self.subTest(case=case):
                self.set_pr(**change)
                self.assert_gate(MERGE, "ask")
                self.assertIsNone(self.approvals_says(MERGE))

    def test_a_pr_that_changes_during_the_proof_is_held(self):
        for change in ({"baseRefName": "production"}, {"isDraft": True}, {"isCrossRepository": True}, {"headRefOid": "def456"}):
            views = [dict(baseRefName="dev", url="https://github.com/acme/app/pull/12", isDraft=False, isCrossRepository=False,
                          headRefName="x", headRefOid=SHA, state="open", mergeState="clean", changedFiles=1)]
            views.append({**views[0], **change})
            before = {**views[0], "files": [], "statusCheckRollup": []}
            with self.subTest(change=change), mock.patch.object(approvals, "read_pull", return_value=views[1]), \
                    self.assertRaises(approvals.Fixable):
                approvals.check_mergeable(before, "acme/app", "12", "gh", ".", {}, None)
        with mock.patch.object(approvals, "read_pull", return_value=views[0]):
            approvals.check_mergeable(before, "acme/app", "12", "gh", ".", {}, None)

    def test_a_state_the_gh_command_leaves_to_gh_does_not_hold_it(self):
        self.set_pr(mergeable_state="unknown")
        self.assert_gate(f"gh pr merge 12 --squash --match-head-commit {SHA}", "go")

    def test_a_failed_read_holds_both_forms(self):
        for name in ("FAKE_GH_NO_CHECKS", "FAKE_GH_NO_STATUS", "FAKE_GH_NO_FILES", "FAKE_GH_DEFAULT_FAIL", "FAKE_GH_CONTENTS_FAIL", "FAKE_GH_FAIL"):
            for command in (MERGE, f"gh pr merge 12 --squash --match-head-commit {SHA}"):
                with self.subTest(name=name, command=command):
                    self.assertIn(self.gate(command, env={name: "1"})[0], HELD)

    def test_the_proof_runs_no_graphql(self):
        env, calls = self.logged("gh")
        for command in (MERGE, f"gh pr merge 12 --squash --match-head-commit {SHA} -d", "gh pr close 12 -d", "gh pr update-branch 12 -R acme/app"):
            self.assert_gate(command, "go", env=env)
        self.assertEqual([c for c in calls() if not c.startswith(("api repos/", "api -H Accept", "config get"))], [])

    def test_approvals_allows_a_proven_merge_only_for_the_main_session(self):
        self.assertEqual(self.approvals_says(MERGE), "allow")
        self.assertIsNone(self.approvals_says(MERGE, agent_id="a1"))
        self.assertIsNone(self.approvals_says(CREATE))
        agent = {"agent_id": "a1", "agent_type": "software-factory:software-developer"}
        self.assert_gate(MERGE, "rewrite", **agent)
        self.assert_gate(DISPATCH, "rewrite", **agent)
        self.assert_gate(CREATE, "go", **agent)

    def test_more_than_one_page_of_checks_is_read(self):
        runs = [{"status": "completed", "conclusion": "success"}] * 100
        pages = {1: runs, 2: [{"status": "completed", "conclusion": "failure"}]}

        def api(tool, args, *rest):
            page = int(args[0].rpartition("=")[2])
            return json.dumps({"total_count": 101, "check_runs": pages[page]} if "check-runs" in args[0]
                              else {"total_count": 0, "statuses": []})
        with mock.patch.object(approvals, "github_api", side_effect=api):
            rollup = approvals.read_checks("acme/app", SHA, "gh", ".", {}, approvals.Deadline(5))
        self.assertEqual(len(rollup), 101)
        self.assertEqual(rollup[-1]["conclusion"], "FAILURE")


class RunTests(RestFixture):
    def test_a_dispatch_follows_the_gh_workflow_run_proof(self):
        self.set_run()
        for mode in (self.opt_in, self.prod_only):
            mode()
            for command, gh in ((DISPATCH, "gh workflow run dev-deploy.yml --ref dev -R acme/app"),
                                (f"{DISPATCH} -f 'inputs[version]=3'", "gh workflow run dev-deploy.yml --ref dev -R acme/app -f version=3")):
                with self.subTest(command=command):
                    self.assert_gate(command, "go")
                    self.assert_gate(gh, "go")
            with self.subTest(case="another file"):
                self.assertNotEqual(self.gate(DISPATCH, env={"FAKE_GH_SHA_REF": "bbb"})[0], "go")
                self.assertNotEqual(self.gate(DISPATCH, env={"FAKE_GH_TAG": "1"})[0], "go")

    def test_a_rerun_of_a_deploy_run_is_held(self):
        for change in ({"event": "workflow_dispatch"}, {"event": "push"}, {"head_branch": "production"},
                       {"head_repository": {"full_name": "evilorg/app"}}):
            with self.subTest(change=change):
                self.set_run(**change)
                self.opt_in()
                self.assert_gate(RERUN, "production")
                self.prod_only()
                self.assert_gate(RERUN, "ask")

    def test_a_retarget_and_an_update_need_a_non_prod_branch(self):
        self.set_pr(headRefName="production")
        self.assert_gate(UPDATE, "production")
        self.assert_gate(f"gh api -X PATCH {R}/pulls/12 -f base=production", "production")
        self.assert_gate(f"cd docs && gh api -X PATCH {R}/pulls/12 -f base=dev", "rewrite")


class HintTests(RestFixture):
    REFUSED = r"`gh (?:pr|issue|label|project|repo) "

    def test_a_cloud_session_is_never_sent_to_a_refused_command(self):
        self.set_pr(isDraft=True)
        cases = {
            "gh pr create --title t --body b": f"gh api -X POST {R}/pulls", "gh pr merge 12 --squash": f"gh api -X PUT {R}/pulls/<number>/merge",
            MERGE: f"gh api -X PUT {R}/pulls/<number>/merge", f"gh api -X PUT {R}/pulls/12/ccr/auto_merge": f"gh api -X PUT {R}/pulls/<number>/merge",
            "gh pr update-branch 12": f"gh api -X PUT {R}/pulls/<number>/update-branch", "gh pr close feature-x -d": "-f state=closed",
            "gh run rerun 5": "/rerun-failed-jobs", "gh workflow run x.yml": "/dispatches -f ref=<branch>",
            f"gh api -X POST {R}/pulls -f title=t": "-f head=<branch>", f"gh api {R}/merges -f base=dev": f"{R}/pulls/<number>/merge",
            "gh api graphql -f query='mutation { mergePullRequest(input: {}) { x } }'": "GraphQL is refused",
            "curl -X POST https://api.github.com/repos/acme/app/pulls -d x": "gh api", "gh pr edit 12 -t $T": "gh api",
            "for n in 1 2; do gh issue close $n; done": "gh api", "cd x && gh pr merge 12": f"gh api -X PUT {R}/pulls/<number>/merge", "gh -t x pr merge 12": "gh api",
            f"gh api -X PATCH {R}/pulls/12 --input x.json": f"gh api -X PATCH {R}/pulls/<number>",
        }
        for command, form in cases.items():
            with self.subTest(command=command):
                reason = self.assert_gate(command, "rewrite", env=CLOUD)
                self.assertIn(form, self.gate(command, env=CLOUD)[1])
                self.assertNotRegex(reason.split("[rewrite]")[1].split(": ", 1)[1].partition(" In this cloud session")[0], self.REFUSED)

    def test_a_laptop_keeps_the_gh_forms(self):
        self.assertIn("gh pr merge <number> --squash", self.assert_gate("gh pr merge 12 --squash", "rewrite"))
        self.assertIn("gh pr create --head", self.assert_gate("gh pr create --title t", "rewrite"))

    def test_an_unquoted_variable_is_told_to_quote_the_path(self):
        command = f"gh api {R}/actions/runs/$R/jobs"
        for command in (command, f"for r in 1 2; do {command.replace('$R', '$r')}; done"):
            self.assertIn("double quotes", self.assert_gate(command, "rewrite"))
        self.prod_only()
        self.assertIn("double quotes", self.assert_gate(command, "ask"))

    def test_a_held_production_merge_links_its_pull_request(self):
        self.set_pr(baseRefName="production")
        self.assert_gate(MERGE, "production")
        self.assertIn("https://github.com/acme/app/pull/12", self.inbox("list", "--all"))


class NoWaitGapTests(RestFixture):
    """The gaps named when 0.15.0 was released."""

    def test_the_gaps_are_closed(self):
        self.assert_all(["DB_HOST=prod.example.com npm run migrate", "DB_HOST=prod.example.com python manage.py migrate",
                         "export DB_HOST=prod.example.com && node scripts/migrate.js", "PGHOST=prod.example.com npx knex migrate:latest",
                         "npm run migrate -- DATABASE_HOST=prod.example.com", "MYSQL_HOST=production php artisan migrate",
                         "./deploy.sh --skip=test", "./deploy.sh --without=staging", "make deploy SKIP=test"], "production")
        self.assert_all(["python3 -c \"import urllib.request as u; u.urlopen(u.Request('https://api.github.com/repos/acme/app/merges', data=b'x'))\"",
                         "python3 <<'X'\nimport requests\nrequests.put('https://api.github.com/repos/acme/app/pulls/12/merge')\nX",
                         "node -e \"fetch('https://api.github.com/repos/acme/app/merges', {method: 'POST'})\""], "rewrite")
        self.assert_all(["DB_HOST=localhost npm run migrate", "DB_HOST=db npm test", "DB_HOST=127.0.0.1 python manage.py migrate",
                         "./deploy.sh --env=dev --skip=lint", "python3 -c \"print('https://api.github.com')\"",
                         "echo DB_HOST=prod.example.com",
                         "DB_HOST=host.docker.internal npm test", "DB_HOST=dev.example.com npm test", "DB_HOST=DB npm test"], "go")
        self.assert_all(["DB_HOST=${DB_HOST:-localhost} npm test"], "rewrite")
        for base in ("refs/heads/production", "heads/production"):
            self.assert_gate(f"gh pr edit 12 --base {base}", "production")


class GreenGuardTests(unittest.TestCase):
    """`gh pr checks` needs GraphQL, so the guard reads the checks through REST when it fails."""

    def not_green(self, runs, statuses=(), checks=None, env=None):
        def run(argv, **kwargs):
            line = " ".join(argv)
            if "pr checks" in line:
                return subprocess.CompletedProcess(argv, 1 if checks is None else 0, json.dumps(checks) if checks is not None else "", "HTTP 403")
            answer = ({"total_count": len(runs), "check_runs": runs} if "check-runs" in line
                      else {"total_count": len(statuses), "statuses": list(statuses)} if "/status" in line else {"head": {"sha": SHA}})
            return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")
        with mock.patch.object(subprocess, "run", side_effect=run) as called, mock.patch.dict(os.environ, env or {"CLAUDE_CODE_REMOTE": ""}):
            return pr_green_guard.not_green("acme/app", "12", "."), [" ".join(c[0][0]) for c in called.call_args_list]

    def test_rest_says_which_checks_are_not_green(self):
        runs = [{"name": "unit", "status": "completed", "conclusion": "failure"}, {"name": "e2e", "status": "queued", "conclusion": None},
                {"name": "lint", "status": "completed", "conclusion": "skipped"}]
        names, _ = self.not_green(runs, [{"context": "deploy", "state": "pending"}, {"context": "ok", "state": "success"}])
        self.assertEqual(names, ["unit", "e2e", "deploy"])

    def test_gh_pr_checks_still_answers_where_it_works_and_is_skipped_in_the_cloud(self):
        self.assertEqual(self.not_green([], checks=[{"name": "unit", "bucket": "fail"}])[0], ["unit"])
        names, calls = self.not_green([{"name": "unit", "status": "completed", "conclusion": "failure"}], env=CLOUD)
        self.assertEqual(names, ["unit"])
        self.assertFalse([c for c in calls if "pr checks" in c])

    def test_the_hook_denies_from_rest(self):
        with mock.patch.object(pr_green_guard, "rest_not_green", return_value=["unit"]), mock.patch.dict(os.environ, CLOUD):
            self.assertEqual(pr_green_guard.not_green(None, "12", "."), ["unit"])


class ReaderTests(unittest.TestCase):
    def test_every_operation_has_both_forms(self):
        for op in gh_rest.OPS:
            with self.subTest(op=op.name):
                self.assertIn("gh api", gh_rest.form(op.name, "acme/app", rest=True))
                self.assertTrue(gh_rest.form(op.name, "acme/app", rest=False))

    def test_the_policy_module_is_loaded(self):
        self.assertIsNotNone(gate.owner_policy)
        self.assertIs(gate.owner_policy, owner_policy)


if __name__ == "__main__":
    unittest.main()
