# T-ISSUE-2 owner approval matrix

Source of truth: `tests/test_owner_approval_matrix.py` (`ROWS`). One subTest per row, final decision = strictest of all
PreToolUse Bash hooks in `plugin/hooks/hooks.json`. `no-ask` = no hook prints ask or deny.

Run (needs `git init`, so outside the sandbox):
`python3 -m unittest /Users/achisolomon/Documents/Git-Achi-gmail/software-factory/.claude/worktrees/weekly-kpi-report/tests/test_owner_approval_matrix.py`

Current result per row: NOT RUN YET. The sandbox blocks `git init` in the fixture (`cannot copy ... hooks/commit-msg.sample: Operation not permitted`). The Team Lead runs the command above and fills in the Result column from the subTest failures (each failure names the row id, the command, the decision and the hook that produced it).

| Row id | Command | Expected | Reason | Result |
|---|---|---|---|---|
| issue-create | gh issue create --title t --body b | no-ask | issue work never asks | pending |
| issue-edit-title | gh issue edit 5 --title new | no-ask | issue work never asks | pending |
| issue-edit-body | gh issue edit 5 --body text | no-ask | issue work never asks | pending |
| issue-edit-add-label | gh issue edit 5 --add-label bug | no-ask | issue work never asks | pending |
| issue-comment | gh issue comment 5 --body hi | no-ask | issue work never asks | pending |
| issue-close-comment | gh issue close 5 --comment done | no-ask | issue work never asks | pending |
| issue-reopen | gh issue reopen 5 | no-ask | issue work never asks | pending |
| label-create | gh label create bug --color ff0000 | no-ask | labels are issue work | pending |
| label-edit | gh label edit bug --color 00ff00 | no-ask | labels are issue work | pending |
| issue-same-owner-repo | gh issue comment 5 -R acme/infra --body hi | no-ask | same owner as origin | pending |
| issue-url-target | gh issue close https://github.com/acme/app/issues/5 | no-ask | URL in origin repo | pending |
| issue-body-from-file | gh issue create --title t --body "$(cat {F})" | no-ask | body from local file | pending |
| project-item-add | gh project item-add 1 --owner acme --url .../issues/5 | no-ask | board move | pending |
| project-item-edit | gh project item-edit --id ... --text Done | no-ask | board move | pending |
| graphql-add-sub-issue | gh api graphql -f query='mutation { addSubIssue(...) }' | no-ask | sub-issue link | pending |
| graphql-add-sub-issue-aliased | same, `a: addSubIssue(...)` | no-ask | aliased sub-issue link | pending |
| api-patch-issue | gh api -X PATCH repos/acme/app/issues/5 -f title=t | no-ask | issue edit via API | pending |
| pr-create | gh pr create --title t --body b --base dev | no-ask | PR work off production | pending |
| pr-edit | gh pr edit 12 --title t | no-ask | no --base | pending |
| pr-comment | gh pr comment 12 --body hi | no-ask | | pending |
| pr-ready | gh pr ready 12 | no-ask | | pending |
| pr-review-approve | gh pr review 12 --approve | no-ask | | pending |
| pr-close | gh pr close 12 | no-ask | | pending |
| pr-merge-pinned-dev | gh pr merge 12 --squash --match-head-commit abc123 (base dev) | no-ask | | pending |
| pr-merge-pinned-feature | same, base feature/y | no-ask | | pending |
| pr-merge-unpinned-nonprod | gh pr merge 12 --squash (base dev) | no-ask | | pending |
| push-feature | git push origin feature/x | no-ask | | pending |
| push-delete-feature | git push origin --delete feature/x | no-ask | | pending |
| push-colon-delete-feature | git push origin :feature/x | no-ask | | pending |
| branch-D-feature | git branch -D feature/x | no-ask | | pending |
| api-delete-feature-ref | gh api -X DELETE repos/acme/app/git/refs/heads/feature-x | no-ask | | pending |
| worktree-remove | git worktree remove {WT} | no-ask | own worktree | pending |
| worktree-remove-force | git worktree remove --force {WT} | no-ask | own worktree | pending |
| worktree-prune | git worktree prune | no-ask | | pending |
| terraform-apply-dev | terraform -chdir={P}/infra/dev apply | no-ask | non-prod dir | pending |
| pr-merge-production | gh pr merge 12 --squash --match-head-commit abc123 (base production) | ask | prod | pending |
| push-production | git push origin production | ask | prod | pending |
| push-delete-production | git push origin --delete production | ask | prod | pending |
| push-force-production | git push --force origin production | ask | prod | pending |
| push-tag | git push origin v1.0.0 | ask | tag:* is prod | pending |
| terraform-apply-prod | terraform -chdir={P}/infra/prod apply | ask | prod dir | pending |
| release-create | gh release create v1 | ask | prod | pending |
| foreign-repo-comment | gh -R evilorg/x issue comment 1 --body y | ask | foreign owner | pending |
| issue-delete | gh issue delete 5 | ask | destructive | pending |
| issue-transfer | gh issue transfer 5 evilorg/x | ask | data leaves | pending |
| repo-delete | gh repo delete acme/app --yes | ask | destructive | pending |

Not covered: real `gh`/`git` behavior (hooks only read JSON); settings-level ask rules (use `scripts/approval-matrix --settings <file>`); `push-tag` uses a bare tag name, a `refs/tags/` form is a separate case.
