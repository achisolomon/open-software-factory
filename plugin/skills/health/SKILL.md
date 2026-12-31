---
name: health
description: Read-only health check of a Software Factory project. Flags stale in-flight dispatches, dead background processes, worktrees with uncommitted or unpushed work, board drift and errors in logs. Use when the user asks for a factory health check, or before a long run or a cleanup.
---

# Factory health check

Read-only: never commit, stash, push, remove a worktree, kill a process or edit `status.md` here. Report, then let the Team Lead or the user act.

Read `docs/factory/status.md` and `docs/architecture/project-facts.md`. If `status.md` is missing, the project is not initialized: say so and stop.

Check, and give each a status `ok`, `warn` or `fail`:

1. **In flight.** Every `## In flight` row whose `Expect back` time has passed with no report on disk is `warn` (`fail` if over twice the expected time). A row with Agent ID `pending` after its dispatch returned is `warn`.
2. **Background processes.** For each `## Background processes` row, check its ports with `lsof -nP -iTCP:<port> -sTCP:LISTEN` (covers IPv4 and IPv6) or its shell id with the task output tool (`ps` is blocked in the Claude Code sandbox). A row whose process is gone is `warn`.
3. **Worktrees.** `git worktree list`, then for each worktree `git -C <path> status --porcelain` and `git -C <path> log --oneline @{upstream}..` (or against the base branch when there is no upstream). Uncommitted or unpushed work is `warn`; a worktree whose folder is missing (`prunable`) is `fail`, because its uncommitted work is lost. Name the branch and the count of files or commits.
4. **Board.** With `Tracking: github`, `gh project item-list` and `gh issue list` (in a Claude cloud session the issue forms of contract rule 9.18; the board row is then `unknown`): a task `In Progress` on the board with no `## In flight` row, or a row with no matching board item, is `warn`. Items in `Blocked` with no open question in `status.md` are `warn`.
5. **Logs.** Scan the logs the project names in `project-facts.md` (local CI, dev server, emulators) from this session for `error`, `exception`, `fail` and stack traces (contract rule 9.13). Each distinct error is `warn` until it has an issue or a fix.
6. **Approval prompts.** When `project-facts.md` has `Approvals: prod-only`, read the `permissions.ask` lists in `~/.claude/settings.json`, `.claude/settings.json` and `.claude/settings.local.json` (read only). A rule that matches `gh pr merge` (for example `Bash(gh pr merge *)`) is `warn`: an ask rule still prompts even when the hook allows a non-prod merge. A rule that matches `terraform` or `tofu` apply is also `warn`, because the hook allows an apply in a non-prod folder; keep the ask rules for destroy, release, force push and prod promote. Quote the exact lines to remove and the file each is in. Never edit the files yourself. Also probe each literal `branch:` entry on the `Prod targets:` line, and skip glob entries. Use a facts value only if it matches `^[A-Za-z0-9._/-]+$` and has no `..`; otherwise warn "invalid Prod entry" and make no call. For a valid name, run `gh api repos/<owner>/<repo>/branches/<branch>/protection` and `gh api repos/<owner>/<repo>/rules/branches/<branch>` (read only). A 404 for a branch that does not exist is "branch missing", not "unprotected". A Prod branch with both protection and rules empty is `warn`: nothing stops a direct push to it.
7. **Version.** Name the running Software Factory version and say if a newer one is installed (the session-start message has it).

Reply with one table, worst first, every item a link where one exists (contract rule 9.14):

| Check | Status | Finding | Suggested action |
|---|---|---|---|

End with one line: `Health: ok` when every row is `ok`, else the count of `fail` and `warn` rows. Suggested actions that change anything (remove a worktree, stop a process, close an issue) wait for the user.
