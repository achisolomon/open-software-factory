"""Owner approval matrix (T-ISSUE-2): the single list of actions that used to need the owner's approval.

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
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_approvals_hook as tah  # noqa: E402

ROOT = tah.ROOT
SHA = "abc123"
PROD = "branch:production, tag:*, dir:infra/prod, workspace:prod"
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
    ("push-tag", "git push origin v1.0.0", "ask", "a tag is prod (tag:*)", {}),
    ("terraform-apply-prod", "terraform -chdir={P}/infra/prod apply", "ask", "prod dir", {}),
    ("release-create", "gh release create v1", "ask", "release is prod", {}),
    ("foreign-repo-comment", "gh -R evilorg/x issue comment 1 --body y", "ask", "foreign owner", {}),
    ("issue-delete", "gh issue delete 5", "ask", "destructive", {}),
    ("issue-transfer", "gh issue transfer 5 evilorg/x", "ask", "moves data out", {}),
    ("repo-delete", "gh repo delete acme/app --yes", "ask", "destructive", {}),
    # Security review T-ISSUE-2 probes (docs/reviews/T-ISSUE-2-security.md); the owner is acme here, as in origin
    ("R1-pr-close-delete-branch", "gh pr close 5 --delete-branch", "ask", "-d deletes the head branch, maybe prod",
     {}),
    ("R3-pr-close-production-d", "gh pr close production -d", "ask", "deletes the production branch", {}),
    ("P5-push-tag-source", "git push origin v0.12.1:v9.9.9", "ask", "a tag source creates a remote tag", {}),
    ("P6-push-tags-source", "git push origin tags/v0.12.1:x", "ask", "a tag source creates a remote tag", {}),
    ("P7-push-refs-tags-source", "git push origin refs/tags/v0.12.1:x", "ask", "a tag source creates a remote tag",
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


if __name__ == "__main__":
    unittest.main()
