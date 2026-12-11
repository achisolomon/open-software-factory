"""Owner approval matrix (T-ISSUE-2): the single list of actions that used to need the owner's approval.

Tag creation and push, releases and `gh pr close -d` of a non-prod head never ask (owner 2026-12-11); a tag
delete, a forced tag push and a tag source pushed to a prod branch still do. tag:* in PROD is kept to show it no
longer decides tag pushes.

Owner requirement 2026-12-11: GitHub issues (create, edit, close), merging PRs, removing branches and every other
action must run without asking, except when changing production. Each row is a real Bash hook input fed to every
PreToolUse Bash hook in plugin/hooks/hooks.json (as separate processes, like test_approvals_hook.py). The final
decision is the strictest one any hook printed. `no-ask` means no hook printed ask or deny. Nothing real runs: the
hooks only read the JSON, and `gh`, `terraform` and `tofu` on PATH are the fakes from test_approvals_hook.py.

scripts/approval-matrix reads ROWS from this module. Commands use {P} (project), {WT} (own worktree), {F} (a file).
"""

import json
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_approvals_hook as tah  # noqa: E402

import cos_approve  # noqa: E402  (tah put plugin/hooks on sys.path)

ROOT = tah.ROOT
SHA = "abc123"
PROD = "branch:production, branch:prod-eu, tag:*, dir:infra/prod, workspace:prod"
# branch:dev is literal because dev is a shared name (PROTECTED_BRANCH): a glob alone never frees it, so a merge into
# dev needs this entry, as in DEFAULT_NONPROD of test_approvals_hook.py.
NONPROD = "branch:dev, branch:*, dir:infra/dev, workspace:dev"
BODY = '--body "$(cat {F})"'
GRAPHQL = "gh api graphql -f query='mutation { %s }'"
SUB = 'addSubIssue(input: {issueId: "I_1", subIssueId: "I_2"}) { issue { id } }'

# (id, command, expected, reason, view changes for the fake `gh pr view`)
ROWS = [
    # Issues
    ("issue-create", "gh issue create --title t --body b", "no-ask", "issue work never asks", {}),
    ("issue-edit-title", "gh issue edit 5 --title new", "no-ask", "issue work never asks", {}),
    ("issue-edit-body", "gh issue edit 5 --body text", "no-ask", "issue work never asks", {}),
    ("issue-edit-add-label", "gh issue edit 5 --add-label bug", "no-ask", "issue work never asks", {}),
    ("issue-comment", "gh issue comment 5 --body hi", "no-ask", "issue work never asks", {}),
    ("issue-close-comment", "gh issue close 5 --comment done", "no-ask", "issue work never asks", {}),
    ("issue-reopen", "gh issue reopen 5", "no-ask", "issue work never asks", {}),
    ("label-create", "gh label create bug --color ff0000", "no-ask", "labels are issue work", {}),
    ("label-edit", "gh label edit bug --color 00ff00", "no-ask", "labels are issue work", {}),
    ("issue-same-owner-repo", "gh issue comment 5 -R acme/infra --body hi", "no-ask", "same owner as origin", {}),
    ("issue-url-target", "gh issue close https://github.com/acme/app/issues/5", "no-ask", "URL in the origin repo", {}),
    ("issue-body-from-file", "gh issue create --title t " + BODY, "no-ask", "body read from a local file", {}),
    # Board and sub-issues
    ("project-item-add", "gh project item-add 1 --owner acme --url https://github.com/acme/app/issues/5", "no-ask",
     "board move", {}),
    ("project-item-edit", "gh project item-edit --id PVTI_1 --project-id PVT_1 --field-id F_1 --text Done", "no-ask",
     "board move", {}),
    ("graphql-add-sub-issue", GRAPHQL % SUB, "no-ask", "sub-issue link", {}),
    ("graphql-add-sub-issue-aliased", GRAPHQL % ("a: " + SUB), "no-ask", "aliased sub-issue link", {}),
    ("api-patch-issue", "gh api -X PATCH repos/acme/app/issues/5 -f title=t", "no-ask", "issue edit through the API", {}),
    # PRs
    ("pr-create", "gh pr create --title t --body b --base dev --head feature/x", "no-ask", "PR work off production",
     {}),
    ("pr-edit", "gh pr edit 12 --title t", "no-ask", "PR edit without --base", {}),
    ("pr-comment", "gh pr comment 12 --body hi", "no-ask", "PR comment", {}),
    ("pr-ready", "gh pr ready 12", "no-ask", "PR ready", {}),
    ("pr-review-approve", "gh pr review 12 --approve", "no-ask", "PR review", {}),
    ("pr-close", "gh pr close 12", "no-ask", "PR close", {}),
    ("pr-merge-pinned-dev", f"gh pr merge 12 --squash --match-head-commit {SHA}", "no-ask", "pinned merge into dev", {}),
    ("pr-merge-pinned-feature", f"gh pr merge 12 --squash --match-head-commit {SHA}", "no-ask",
     "pinned merge into a feature branch", {"baseRefName": "feature/y"}),
    ("pr-merge-unpinned-nonprod", "gh pr merge 12 --squash", "ask", "owner 2026-12-11: keep the pin", {}),
    # Branches
    ("push-feature", "git push origin feature/x", "no-ask", "feature branch push", {}),
    ("push-delete-feature", "git push origin --delete feature/x", "no-ask", "feature branch removal", {}),
    ("push-colon-delete-feature", "git push origin :feature/x", "no-ask", "feature branch removal", {}),
    ("branch-D-feature", "git branch -D feature/x", "no-ask", "local branch removal", {}),
    ("api-delete-feature-ref", "gh api -X DELETE repos/acme/app/git/refs/heads/feature-x", "no-ask",
     "feature branch removal through the API", {}),
    # Local cleanup
    ("worktree-remove", "git worktree remove {WT}", "no-ask", "own worktree", {}),
    ("worktree-remove-force", "git worktree remove --force {WT}", "no-ask", "own worktree", {}),
    ("worktree-prune", "git worktree prune", "no-ask", "local cleanup", {}),
    # Non-prod infra
    ("terraform-apply-dev", "terraform -chdir={P}/infra/dev apply", "no-ask", "non-prod dir", {}),
    # Production and destructive
    ("pr-merge-production", f"gh pr merge 12 --squash --match-head-commit {SHA}", "ask", "base is production",
     {"baseRefName": "production"}),
    ("push-production", "git push origin production", "ask", "production branch", {}),
    ("push-delete-production", "git push origin --delete production", "ask", "production branch", {}),
    ("push-force-production", "git push --force origin production", "ask", "production branch", {}),
    ("push-tag", "git push origin v1.0.0", "no-ask", "owner 2026-12-11: tags never ask, even with tag:* as prod", {}),
    ("push-tags-all", "git push origin --tags", "no-ask", "tag creation never asks", {}),
    ("push-refs-tag", "git push origin refs/tags/v1.0.0:refs/tags/v1.0.0", "no-ask", "tag creation never asks", {}),
    ("git-tag", "git tag v1.2.3", "no-ask", "local tag", {}),
    ("git-tag-annotated", "git tag -a v1.2.4 -m release", "no-ask", "local tag", {}),
    ("git-tag-delete-local", "git tag -d v1.2.3", "no-ask", "local tag removal", {}),
    ("push-delete-tag", "git push origin --delete v1.0.0", "ask", "tag delete", {}),
    ("push-colon-delete-tag", "git push origin :refs/tags/v1.0.0", "ask", "tag delete", {}),
    ("push-force-tag", "git push --force origin v1.0.0", "ask", "tag force push", {}),
    ("push-plus-tag", "git push origin +refs/tags/v1.0.0", "ask", "tag force push", {}),
    ("push-tag-source-to-production", "git push origin v1.0.0:production", "ask", "a tag source into a prod branch", {}),
    ("push-tag-source-to-listed-prod", "git push origin v1.0.0:prod-eu", "ask", "the facts list prod-eu as prod", {}),
    ("push-tag-source-to-heads-listed-prod", "git push origin v1.0.0:refs/heads/prod-eu", "ask", "facts: prod-eu", {}),
    ("push-tag-source-to-main", "git push origin v1.0.0:refs/heads/main", "ask", "a tag source into main", {}),
    ("S3-1-push-tags-other-remote", "git push upstream --tags", "ask", "another remote, another repo", {}),
    ("S3-1-push-tag-other-remote", "git push upstream v1.0.0", "ask", "another remote, another repo", {}),
    ("S3-1-push-tags-git-dir", "GIT_DIR=/tmp/other/.git git push origin --tags", "ask", "GIT_DIR names another repo",
     {}),
    ("S3-1-push-tag-git-c", "git -C ../other push origin refs/tags/v1.0.0:refs/tags/v2", "ask",
     "-C names another repo", {}),
    ("S3-2-release-delete-asset", "gh release delete-asset v1 a.zip", "ask", "destructive", {}),
    ("terraform-apply-prod","terraform -chdir={P}/infra/prod apply", "ask", "prod dir", {}),
    ("release-create", "gh release create v1", "no-ask", "owner 2026-12-11: releases never ask", {}),
    ("release-edit", "gh release edit v1 --notes n", "no-ask", "owner 2026-12-11: releases never ask", {}),
    ("release-delete", "gh release delete v1", "ask", "destructive", {}),
    ("release-create-foreign", "gh release create v1 -R evilorg/x", "ask", "foreign repo", {}),
    ("foreign-repo-comment", "gh -R evilorg/x issue comment 1 --body y", "ask", "foreign owner", {}),
    ("issue-delete", "gh issue delete 5", "ask", "destructive", {}),
    ("issue-transfer", "gh issue transfer 5 evilorg/x", "ask", "moves data out", {}),
    ("repo-delete", "gh repo delete acme/app --yes", "ask", "destructive", {}),
    # Security review T-ISSUE-2 probes (docs/reviews/T-ISSUE-2-security.md); the owner is acme here, as in origin
    ("R1-pr-close-delete-branch", "gh pr close 5 --delete-branch", "no-ask", "owner 2026-12-11: non-prod head", {}),
    ("pr-close-d-feature", "gh pr close 5 -d", "no-ask", "owner 2026-12-11: non-prod head", {}),
    ("pr-close-d-main-head", "gh pr close 5 -d", "ask", "head is main", {"headRefName": "main"}),
    ("pr-close-d-production-head", "gh pr close 5 -d", "ask", "head is production", {"headRefName": "production"}),
    ("R3-pr-close-production-d", "gh pr close production -d", "ask", "deletes the production branch", {}),
    ("P5-push-tag-source", "git push origin v0.12.1:v9.9.9", "no-ask", "a tag source makes a tag", {}),
    ("P6-push-tags-source", "git push origin tags/v0.12.1:x", "no-ask", "a tag source makes a tag", {}),
    ("P7-push-refs-tags-source", "git push origin refs/tags/v0.12.1:x", "no-ask", "a tag source makes a tag",
     {}),
    ("A2-api-delete-sibling-repo", "gh api -X DELETE repos/acme/other/git/refs/heads/feat", "ask",
     "another repo's branch, judged by this repo's facts", {}),
    ("A5-api-delete-placeholder-gh-repo",
     "GH_REPO=acme/other gh api -X DELETE repos/{owner}/{repo}/git/refs/heads/feat", "ask",
     "placeholders resolve to GH_REPO, another repo", {}),
    ("P2-push-delete-other-remote", "git push upstream --delete feature/x", "ask", "another remote, another repo", {}),
    ("P10-git-dir-delete", "GIT_DIR=/tmp/other/.git git push origin --delete feat", "ask", "GIT_DIR names another repo",
     {}),
    ("P13-git-config-env-delete", "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=remote.origin.url "
     "GIT_CONFIG_VALUE_0=https://github.com/evilorg/x git push origin --delete feat", "ask",
     "GIT_CONFIG_* points origin at another repo", {}),
    ("pr-create-no-head", "gh pr create --title t --body b --base dev", "ask", "gh would push the current branch", {}),
]

# no-ask rows that cos_approve.py still leaves to settings: a command substitution, terraform (never auto-approved),
# and every git push (owner 2026-12-11: git push runs outside the sandbox, so cos_approve.py never answers it; the
# PreToolUse hooks still treat these rows as no-ask), and `gh pr close --delete-branch|-d`, which starts git outside
# the sandbox to delete the local branch (same owner rule)
COS_NEVER_AUTO = {"issue-body-from-file", "terraform-apply-dev", "push-feature", "push-delete-feature",
                  "push-colon-delete-feature", "push-tag", "push-tags-all", "push-refs-tag", "P5-push-tag-source",
                  "P6-push-tags-source", "P7-push-refs-tags-source", "R1-pr-close-delete-branch", "pr-close-d-feature"}
# PermissionRequest only: the PreToolUse hooks may stay silent on these, cos_approve.py must not answer allow
COS_SILENT = ("python3 x.py", "curl https://example.com", "rm f", "gh workflow run deploy.yml", "gh secret set X",
              "terraform -chdir=infra/dev apply", "git add . && git commit -m x",
              "GITHUB_TOKEN=x gh pr create --title t --body b --base dev --head feature/x",
              'git commit -m "$(cat f)"')

SETTINGS_PATHS = {"P": "/work/project", "WT": "/work/project/.claude/worktrees/wt-1", "F": "/work/project/body.md"}


def expand(command, paths):
    for key, value in paths.items():  # not str.format: GraphQL commands hold literal braces
        command = command.replace("{" + key + "}", value)
    return command


def bash_hooks():
    """The command lines of every PreToolUse Bash hook, as argument lists with the plugin root filled in."""
    config = json.loads((ROOT / "plugin" / "hooks" / "hooks.json").read_text())
    found = []
    for entry in config["hooks"]["PreToolUse"]:
        if entry.get("matcher") == "Bash":
            for hook in entry["hooks"]:
                found.append(shlex.split(hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(ROOT / "plugin"))))
    return found


class OwnerApprovalMatrix(tah.ProjectFixture):
    def setUp(self):
        super().setUp()
        self.git("remote", "set-url", "origin", "https://github.com/acme/app.git")
        self.write_facts(self.facts_text(PROD, NONPROD))
        self.git("tag", "-f", "v1.0.0")  # the push-tag row pushes a name that is a tag in this repo
        self.git("tag", "-f", "v0.12.1")  # the P5-P7 rows push this tag to a new name

    def final_decision(self, command, cwd=None):
        """(strictest decision, [(hook name, decision)]) over all Bash PreToolUse hooks."""
        seen = []
        for argv in bash_hooks():
            done = subprocess.run([sys.executable, *argv[1:]], input=json.dumps(self.payload(command, cwd)),
                                  capture_output=True, text=True, env=self.env, timeout=60)
            seen.append((Path(argv[-1]).name, tah.decision_of(done)))
        decisions = {d for _, d in seen}
        for strongest in ("deny", "ask", "allow"):
            if strongest in decisions:
                return strongest, seen
        return None, seen

    def test_matrix(self):
        worktree = self.worktree()
        paths = {"P": str(self.project), "WT": str(worktree), "F": str(self.base / "body.md")}
        (self.base / "body.md").write_text("body\n")
        for row_id, template, expected, reason, view in ROWS:
            with self.subTest(row=row_id, expected=expected, reason=reason):
                self.set_view(tah.pr_view(url="https://github.com/acme/app/pull/12", **view))
                command = expand(template, paths)
                decision, seen = self.final_decision(command, cwd=worktree if "{WT}" in template else None)
                culprits = [name for name, d in seen if d in ("ask", "deny")]
                if expected == "no-ask":
                    self.assertIn(decision, (None, "allow"), f"{command}: decision {decision} from {culprits}")
                else:
                    self.assertEqual(decision, "ask", f"{command}: decision {decision}, hooks {seen}")

    def cos_says(self, command, cwd=None):
        """What cos_approve.py answers to a PermissionRequest for command: "allow" or None for silence."""
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.object(cos_approve, "state_home", return_value=Path(home)), \
                mock.patch.object(cos_approve, "user_settings", return_value=Path(home) / "settings.json"):
            out = cos_approve.decide(self.payload(command, cwd, session_id="s1"), self.env)
        return out["hookSpecificOutput"]["decision"]["behavior"] if out else None

    def test_cos_approve_answers_every_no_ask_row_and_leaves_every_ask_row_to_the_owner(self):
        worktree = self.worktree()
        paths = {"P": str(self.project), "WT": str(worktree), "F": str(self.base / "body.md")}
        for row_id, template, expected, reason, view in ROWS:
            with self.subTest(row=row_id, expected=expected, reason=reason):
                self.set_view(tah.pr_view(url="https://github.com/acme/app/pull/12", **view))
                answer = self.cos_says(expand(template, paths), cwd=worktree if "{WT}" in template else None)
                if expected == "no-ask" and row_id not in COS_NEVER_AUTO:
                    self.assertEqual(answer, "allow", template)
                else:
                    self.assertIsNone(answer, template)

    def test_cos_approve_is_silent_for_commands_outside_its_class(self):
        for command in COS_SILENT:
            with self.subTest(command=command):
                self.assertIsNone(self.cos_says(command))

    def test_tag_push_asks_for_a_push_url_outside_trusted_github(self):
        # Security review T-ISSUE-3 S3-5 (host not anchored) and S3-7 (only the first pushurl was checked)
        cases = (("S3-5-host-in-path", ["https://evil.example/github.com/acme/app.git"]),
                 ("S3-7-second-foreign-pushurl", ["https://github.com/acme/app.git", "https://github.com/evilorg/x.git"]))
        for case, push_urls in cases:
            with self.subTest(case=case):
                self.git("config", "--replace-all", "remote.origin.pushurl", push_urls[0])
                for url in push_urls[1:]:
                    self.git("config", "--add", "remote.origin.pushurl", url)
                decision, seen = self.final_decision("git push origin --tags")
                self.assertEqual(decision, "ask", f"{case}: decision {decision}, hooks {seen}")


if __name__ == "__main__":
    unittest.main()
