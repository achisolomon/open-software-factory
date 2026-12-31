# Release notes

What changed in each release of the Software Factory plugin, newest first. Back to the [README](README.md). To update, see [Updating](README.md#updating).

## 0.16.0 (2026-12-31)

Epics run as GitHub parent issues, also from a Claude cloud session.

**What to do:** nothing is required. Epics that list their tasks as text get real sub-issues at the Project Manager's next audit.

- **Epics as issues.** Each epic is one issue with its stories and tasks as sub-issues, and "blocked by" links hold the order, so GitHub shows progress and what is next without a board. The Product Manager owns the epic, its order and its acceptance; the Project Manager owns the links and closes the epic once every sub-issue is closed and the epic is accepted.
- **Status without a board.** GitHub Projects cannot be reached from a cloud session, so the Project Manager shows the state there as one `status:` label.
- **Fewer asks.** Removing a sub-issue link, a "blocked by" link or one label from an issue through REST no longer asks, in the owner's own repos and under every approval mode. Each is put back with one call. Deleting a comment, a label itself or all labels at once is still held.

## 0.15.1 (2026-12-31)

The approvals gate works in Claude cloud sessions.

**What to do:** nothing is required. With `Approvals: all`, a missing line or unreadable facts the REST forms still ask as before.

- **REST forms of the gh commands.** GitHub refuses GraphQL in a cloud session, so `gh pr`, `gh issue` and `gh label` fail there and only `gh api repos/...` works. Under `prod-only` and `no-wait` the gate now reads the REST forms that open, edit, merge or update a PR, mark it ready or draft, resolve a review thread, create or edit a label, rerun failed jobs and dispatch a workflow, and gives each the verdict of its gh command. A merge needs the same proof as `gh pr merge`, with the head commit in `-f sha=`, and GitHub must call the PR mergeable. Resolving a thread still asks under `prod-only`, as its GraphQL form does.
- **What stays held.** `ccr/auto_merge` (it merges later, with no proof), `--input`, a target read from a file, a field given twice, another repo or host, and an encoded or placeholder path.
- **Proofs read GitHub through REST only,** also on a laptop. A failed or partial read of the PR, its files or its checks proves nothing. The guard on merge questions reads the checks the same way when `gh pr checks` fails.
- **Reads with a variable.** `gh api "repos/<owner>/<repo>/actions/runs/$ID/jobs"` goes, also in a main-session loop. The path must be in double quotes and start with literal text, and the call may hold only plain commands beside it (`echo`, `jq`, `for`, an assignment and the like); without quotes the message says to add them.
- **Hints that work.** In a cloud session a "rewrite" message names the REST form of a PR, rerun or dispatch command, and points to `gh api` for the rest.
- **One rule for agents.** Contract rule 9.18 lists the REST forms; the agent files point to it.
- **`no-wait` gaps narrowed.** A production database given through `DB_HOST=` and `./deploy.sh --skip=test` are held, and inline code that calls the GitHub API with a common HTTP library is sent back to `gh api`. Unusual variable names and libraries still pass.
- **A base branch must be a plain name.** `gh pr edit --base refs/heads/<prod>` no longer matches a `branch:*` entry under `no-wait`.

## 0.15.0 (2026-12-30)

Sessions that never wait for you, except on production.

**What to do:** nothing is required, and nothing changes for `prod-only`, `all` or a missing line. To opt in, set `Approvals: no-wait` in the project facts on the default branch, with exact `Prod targets:` and `Non-prod targets:`.

- **`Approvals: no-wait`.** The gate never asks. It lets routine and proven non-prod work go and denies the rest with what to do instead. Production commands land in the owner inbox with the exact command and link, and the session carries on.
- **Questions.** Under it only a `[prod]` question reaches you; the Team Lead decides the rest and logs it in `decisions.md`.
- **Owner inbox.** `owner-inbox list` shows the command, reason and link of a held production step, and `owner-inbox skipped` lists irreversible commands that were denied.
- **Limits.** The gate reads commands, not what a script does when it runs, so use `no-wait` only where the session cannot reach production another way ([TRUST.md](docs/TRUST.md)). Your own ask rules and auto mode can still ask or block.

## 0.14.4 (2026-12-28)

Every session writes its own KPIs, so versions can be compared.

**What to do:** nothing is required. It works only when the daily retro is on.

- **One row per session per day.** When a session starts or ends, a background script measures the factory sessions that changed and appends to `~/.software-factory/kpi/sessions.jsonl`: attention minutes, questions, approval prompts, corrections, errors, tool calls, tokens and the plugin version. Before, KPIs were written only by a retro. A session that crashed is written by the next one. The first run looks back 30 days.
- **CSV.** `plugin/scripts/session-kpis --csv` prints the rows for a chart or a sheet.

## 0.14.3 (2026-12-28)

Two common commands that change nothing in prod no longer ask.

**What to do:** nothing is required.

- **Wait loops around `gh` reads.** `gh pr`, `gh run`, `gh issue` and `gh workflow` with a literal `list`, `view`, `status`, `checks`, `diff` or `watch` pass the gate when a later word is filled in at run time (`gh run view $id`), also inside `until [ "$(...)" = done ]`. A subcommand filled in at run time still asks, and so does every `gh` command that changes something with a run-time word outside the text flags of issue work.
- **Plain inputs on a dev deploy.** `gh workflow run` on a workflow and branch you listed as non-prod now accepts `-f key=value`, when the value is plain text and names no prod target (`prod`, `prd`, `live`, `main`, `master`, `trunk`, `release`). `-F`, `--field`, `--raw-field`, `--json` and every other value still ask.

## 0.14.2 (2026-12-23)

A long Team Lead session no longer compacts over and over.

**What to do:** nothing is required.

- **A short resume card.** After a compaction the Team Lead no longer re-reads its instructions and the handoff contract whole, which refilled the context and triggered the next compaction. It gets a card under 5,000 characters with the line range of each section, and reads only what it needs.
- **Loop guard.** A session that compacts again within 30 minutes, or after 3 or fewer model replies (replies from the model, not your prompts), is told to write a handover and stop, and you are told to start a fresh session with it. This keeps one timestamp file per session under `~/.software-factory/compactions/`. Two manual `/compact` calls close together trigger it too.
- **Smaller overlay after compaction.** Only the overlay lines for all roles and for the Team Lead are shown again; other roles' lines are read when their brief is written.
- **Less polling.** The Team Lead waits on CI with one background watch per pull request, never an `until` loop around `gh` (which stays sandboxed and waits silently), and reads big files in pieces.

## 0.14.1 (2026-12-22)

Fewer permission dialogs for routine commands, and compound `gh` commands work in container mode.

**What to do:** nothing is required.

- **Container mode and compound gh commands (#759).** Container mode lets compound `gh pr`, `gh issue` and `gh run` commands through the gate.
- **New Chief of Staff classes.** The Chief of Staff now answers these on your behalf, each as a tight allowlist: `gh workflow list|view`, `gh variable list|get`, `mkdir [-p]` inside the project (even with the sandbox off, it only creates folders), `npm --prefix <dir> ci|install|test|run|run-script` and the read-only plugin script calls `retro-check check|now|trend|scrub` and `owner-rules check`. The npm and script classes need your user or managed settings to set `sandbox.enabled` to true; a project or local settings file can only turn it off, and a `sandbox.excludedCommands` entry that covers the command makes it ask.
- **A dev deploy no longer asks; prod still does.** `gh workflow run <workflow> --ref <branch> -R <origin>` is answered when `approvals.py` proves the ref is a real branch listed as non-prod, the workflow file sits in a non-prod `dir:` entry of your project facts (list your dev deploy workflow there once) and in no prod one, and the file on the branch is the same blob as on the default branch. Any input flag (`-f`, `-F`, `--field`, `--raw-field`, `--json`), a missing `--ref`, a tag (or a branch name that is also a tag), another repo, `main`, a prod branch, an unlisted workflow or a workflow changed on the branch still asks.
- **What still asks.** `gh workflow enable|disable` and every other `gh workflow run`, `gh variable set|delete`, `mkdir` with other flags or a path outside the project (links included), any other `npm` form, `npm ci` or `install` without `--ignore-scripts`, a `.npmrc` in the npm folder or above it up to the project root, `-g`, `-w`, `--registry`, config, location, workspace, install-strategy and script-shell options, npm and plugin scripts with the sandbox off or not known to be on, every other plugin script or verb (`retro-schedule`, `retro-daily`, `retro-digest`, `scratch-clean`, `retro-check apply|publish|approve|drop|retire|keep|repair`), and scripts outside the plugin's folder.

## 0.14.0 (2026-12-14)

Run the factory in containers on a spare machine, with approvals off, and steer every session from claude.ai/code, the Claude desktop app or the phone app. Fewer questions reach you, and none that a record already answers.

**What to do:** nothing is required on a laptop. To use a container host, follow [host/README.md](host/README.md), and read its "Before you turn approvals off" section first: branch protection must bind admins, and prod secrets must sit in GitHub Environments with reviewers.

- **Container host kit (`host/`).** One container per GitHub owner, one `claude remote-control` per repo. A default-deny firewall allows only the Claude, GitHub, npm and PyPI hosts, with DNS answered only for those names. `factory-host.sh` builds, sets up, starts, stops and imports your retro history. The image can add Java, PHP, Playwright or Terraform for a project's tests.
- **Container mode in the gates.** When the host sets `SOFTWARE_FACTORY_HOST=container` and a root-owned marker exists, the gate stops asking about plain commands it cannot parse. Prod promotion, prod applies, pushes, cloud CLIs, network tools, local and piped shells still ask.
- **Owner inbox.** `owner-inbox add|list|answer|clear` keeps one queue of tagged questions for all sessions, so they reach you once per wave.
- **Prior-answer check.** A question that `docs/factory/decisions.md` or the project facts already answer is sent back to the agent with the line that answers it. Questions tagged `[prod]`, `[gate]`, `[cost]` or `[delete]` always reach you.
- **Handover at 200K tokens.** A hook tells the Team Lead to write a handover (goal issue, worktrees, what is safe to clear) when the session passes 200K tokens; `SOFTWARE_FACTORY_HANDOVER_TOKENS` changes the limit.
- **No merge question over red CI.** A question about a PR is refused while any check on it is failing or pending.
- **Retro in the container.** The daily retro runs on Linux inside each container; import your laptop history once with `factory-host.sh import-state`.

## 0.13.0 (2026-12-13)

A DBA joins the team. Changes to a schema, a migration or SQL get a database review once per epic, and a change that drops or truncates a table or column gets one on that task.

**What to do:** nothing is required. To run the DBA on every task instead of once per epic, add `dba=per-task` to the `- Team:` line in your project facts; `dba=off` turns it off. A change that drops or truncates a table or column is reviewed either way.

- **New DBA agent.** It checks lock risk at real table size (MySQL online DDL, gh-ost, `CREATE INDEX CONCURRENTLY`), data loss, rollback, batched backfills, indexes, `utf8mb4` and types, SQL injection and WordPress `$wpdb->prepare()`. It can also assess an existing database (grants, a public phpMyAdmin, backups) and write the backup and restore plan with RPO and RTO. It never runs DDL or DML on a shared database. Its checklists adapt MIT-licensed community skills, each read in full first (see [provenance](docs/provenance.md)).
- **Review routing.** `review-route` adds a `dba` reviewer: migrations, `.sql` and `.prisma` files, schema and storage paths, and SQL that changes a schema or bulk data. An added DROP TABLE, DROP COLUMN or TRUNCATE makes it required whatever the roster says. Triage reports `dba=` too.

## 0.12.6 (2026-12-12)

The daily retro meeting calls run again, and the Chief of Staff can rerun CI and update your PR branch. Update soon.

**What to do:** nothing is required. If a workflow of yours deploys on `pull_request` or `merge_group` events, list it as a Prod target in the project facts as `dir:.github/workflows/<caller>.yml`, so its reruns still ask you.

- **Retro meeting role calls work.** A role call no longer fails with `cwd-planted-after` because Claude Code made its own empty `.claude/agent-memory/software-factory-<role>/` folders for the called role. Those empty folders are removed, then the planted-file check runs as before.
- **CI reruns and branch updates.** The Chief of Staff approves `gh run rerun <id> [--failed] -R <origin>` only for a run proven to be CI: a `pull_request` or `merge_group` event, in your own repo, on a non-prod head, from a workflow that is not a Prod dir. It approves `gh pr update-branch <n> -R <origin>` only for your own non-prod PR head. Anything else still asks.
- **Clearer question refusals.** When the question guard refuses a reply, the message now names the accepted owner tags.

## 0.12.5 (2026-12-12)

The approvals gate reads the project facts the way owners write them, and the Team Lead tells you your next step and when to reload. Update soon.

**What to do:** nothing is required. A facts line like `Approvals: prod-only (owner, date, note)` now works as written.

- **Facts with notes are read.** `Approvals: prod-only` may carry one note in parentheses (printable characters only). A Prod `cmd:` entry may be plain or in backticks. A `cmd:` entry under Non-prod targets is ignored. Anything else still counts as prod, so a pinned merge into a non-prod branch is allowed again instead of asking every time, and a merge into `main` still asks. The retro scan reads the facts with the same grammar.
- **Status ends with your next step.** Every Team Lead status ends with a line `For you: <the step, or "nothing"> | next milestone: <what> by ~HH:MM`. When you ask whether there are manual steps, the answer starts with yes or no.
- **Reload line.** When `installed_plugins.json` shows a newer plugin than the one loaded, the Team Lead posts one line: `Plugin <new> installed. Safe to reload: yes|no (<why>). Handover needed: yes|no.`

## 0.12.3 (2026-12-11)

The Chief of Staff answers routine permission dialogs, and the Team Lead stops asking you what it can decide. Update soon.

**What to do:** nothing is required. To switch the new dialog hook off, create `~/.software-factory/cos-approve-off`.

- **Chief of Staff answers permission dialogs.** A new PermissionRequest hook answers yes for plain `gh` and `git` commands in a factory project when every gate rule passes and no ask rule of yours matches. Production changes, other owners' repos, issue and repo deletes, and anything it cannot prove still reach you. Git that runs outside the sandbox, every `git push`, and `gh` commands that start git themselves (`pr checkout`, `issue develop -c`, `pr merge -d`, `pr close -d`) are never answered by the hook.
- **Body files are read in.** A `gh` command with `--body-file` or `--notes-file` inside the project is approved with the file's text inlined, so the approved command is exactly what runs.
- **Team Lead decides more itself.** A "decide yourself, never ask" list covers deferring non-security findings, worktree and branch cleanup, messaging other sessions, CI reruns, the recommended option and the next task. A new Stop hook sends back once any reply that ends with a question without an owner tag (`[prod]`, `[requirement]`, `[gate]`, `[cost]`, `[contact]`, `[delete]`).
- **Real prompts are counted.** Every dialog is logged by command shape only to `~/.software-factory/attention/prompts.jsonl`, and the retro counts the dialogs you actually saw.

## 0.12.2 (2026-12-11)

Far fewer approval prompts: only production changes ask. Update soon.

**What to do:** if your own `settings.json` has ask rules for `gh pr close`, `git push * --delete`, `git worktree remove --force` or non-prod `terraform apply`, remove them; `scripts/approval-matrix --settings ~/.claude/settings.json` lists every rule that still prompts on a non-prod action. Keep your force-push and destroy asks.

- **Issue work never asks.** Creating, editing, commenting, labeling, closing and reopening issues, board moves and sub-issue links pass for repos whose owner is yours. Bodies from a file or a variable pass. Issue delete, issue transfer and other owners' repos still ask.
- **PRs and branches.** PR create (with `--head`), edit, comment, ready, review and close pass. A merge into a non-prod branch passes when it pins the reviewed commit. Deleting a branch that is not main, develop or a prod target passes, including `gh pr close -d`. Worktree removal passes.
- **Tags and releases.** Creating and pushing tags to your own origin, and `gh release create` and `edit`, pass. Tag deletes, tag force-moves, a tag pushed onto a prod branch, and release or asset deletes still ask.
- **Approval matrix test.** `tests/test_owner_approval_matrix.py` runs every owner-approval action through all Bash hooks: 47 must not ask, 34 must ask.
- **Laptop guard.** With `SOFTWARE_FACTORY_REMOTE_ONLY=1` in a laptop's settings env, factory dispatches are refused there and sent to the always-on host. Off by default. (#740)

**Behavior changes:**

- Any `gh` write on a repo you don't own, by `-R`, URL, `GH_REPO` or a flag before the subcommand, asks.
- A GraphQL mutation passes only for sub-issue and board-item mutations. One with a fragment or comment asks.
- A tag push passes only to `origin`, alone on the line, when every push URL of origin is a github.com repo you own.

## 0.12.1 (2026-12-06)

A fix release for the daily retro, its meeting and its KPIs. Update soon.

**What to do:** nothing is required. To hold the retro meeting now instead of waiting for the daily run, run `retro-daily --meeting`.

- **Role names match.** The meeting and the dispatch merge strip the plugin prefix from role names, so every role's work is counted under one name. (#719)
- **A quiet day is logged.** When the daily run has nothing due, it writes one line to `retro.log` saying so. (#720)
- **The day stamp waits for real work.** The retro marks a day as done only after a run that found work, so a day that failed early runs again. (#721)
- **The launcher runs the checks.** KPIs, verdicts and the trend are computed by the launcher, not by the headless agent. (#722)
- **Meeting on demand.** `retro-daily --meeting` holds the retro meeting now. The Project Manager's and Product Manager's replies are recorded through the launcher. (#724)
- **Logs across worktrees.** The scan reads the mistakes and flow logs from every worktree of a project, counts each line once, and lists reviews that never reached the main branch. Worktree data only feeds numbers, never names. (#725)
- **Heard list from real replies.** The meeting's heard list comes from validated reply files only. (#726)
- **A KPI row every run.** Each run appends one KPI row per project, plus one weekly row, in a single store. (#727)
- **Fixed hook-block reasons.** Hook blocks are mapped to a fixed table of reasons when the scan runs. (#728)
- **Every active role is invited.** The meeting invites every active roster role, up to a cap of 12. Roles over the cap are listed in the minutes. A day with no dispatches holds no meeting. (#729)
- **The meeting is written once.** Running the meeting's last step again no longer adds duplicate rows. (#731)
- **Tokens per PR excludes cache reads.** It drops by definition, so compare it only with rows from this release on. (#732)
- **The digest reads the right KPI row.** The daily digest scorecard no longer shows empty KPIs when the weekly row exists. (#735)
- **Security.** Headless retro calls now start in a fresh private folder, and the unscoped due check verifies project roots and ignores repo git settings.

**Behavior changes:**

- A project root must have its own `.git` folder, or be a verified linked worktree. A subfolder of a monorepo with no `.git` of its own no longer counts as a project.
- On macOS, headless calls start under your user temp folder, not the session's `TMPDIR`. They are refused when that folder is the retro state folder or inside it, or when a configured headless folder is not an absolute folder of yours.
- Run `retro-daily --meeting` inside the sandbox only. On Linux the headless calls still start under `TMPDIR`.
- The retro on/off switch still sits where a sandboxed agent can write. It moves in a later release. (#733)

**First like-for-like week:** the first weekly row lands on the first run after you install, so the first week-over-week comparison comes 7 days later.

**Not in this release:** #723 is a machine setup change, and #730 moves to a later minor. No behavior eval was run for this release.

## 0.12.0 (2026-12-06)

A new SRE Engineer agent that makes alerts actionable. It never applies infrastructure, and it asks nothing new until you use it.

**Update note:** `gcloud` monitoring, logging and Pub/Sub changes now ask for approval. (#353)

**What to do:** nothing is required. To use it, ask the Team Lead for the SRE on a feature that adds alerts, copy `config.example.json` from the `actionable-alerts` skill and set it for your project, and let DevOps add `alert-lint` to your CI the way `owner-rules` is added.

- **SRE Engineer agent.** Designs the alert table, reviews alert changes in a diff, consolidates the three-role alert review, fire-tests alerts on dev, runs the weekly alert review and writes root-cause records. It reads the cloud only through a read-only identity and never writes Terraform. The Team Lead calls it when a feature adds a failure mode, when a change touches alerts, and for the weekly review. (#364, #359, #354, #349)
- **`actionable-alerts` skill.** The alert standard with levels and bands, a text template (subject with a priority prefix, five headings, numbered Do now steps), the three-role alert review, a fire test, a weekly review and a root-cause record, plus GCP pitfalls and a config example. (#346, #355, #363)
- **`alert-lint`.** A script that checks the alert policies in your Terraform against the standard, including levels per alert family (for example P3, P2, P1) with a band each, so only the highest open, and budget alerts. A project allowlist can only shrink: an entry that no longer matches must be removed. With `--base-ref`, which CI uses, the config and extra checks come from the main branch, not from the branch under review, and a missing base ref fails the check. (#347, #356, #357, #358, #360, #361, #362)
- **P3 issue filer.** A template and a workflow example that file one GitHub issue per low-priority alert and budget alert, never close it by themselves, and comment on it when a higher level of the same alert opens. (#348)
- **Reviews.** A change to alerts or to the alerts config marks the SRE review as required. A change to the alerts config, the lint allowlist or a vendored `alert-lint` also needs a Security review. DevOps adds `alert-lint` to CI with a job that checks against the main branch copy, and the apply gate asks the SRE to review plans that touch alert policies, log metrics or budgets. (#350, #359)
- **Weekly alert review hook.** At session start, in a project with `docs/operations/alerts/config.json`, a hook tells you when the weekly alert review is due. (#351)
- **SRE input to the retro.** The weekly review writes `docs/factory/retro-inputs/sre-engineer-<date>.json`, and the retro reads it only when it passes its checks. (#352)
- **Three new behavior evals.** The SRE builds the alert table for a feature, keeps an audit in line with past decisions, and rewrites a noisy alert. (#365)

For contributors: `scripts/private-check` in the repository checks a branch or a text file for private words, home paths, email addresses, personal identities and em dashes before you publish. It is not part of the installed plugin.

## 0.11.3 (2026-12-06)

A safety release for the scratch and worktree cleanup. Update soon.

- **Cleanup never follows a link.** The session scratch cleanup opens every folder without following links and checks that it is the folder it planned to clean. A scratch folder that was replaced by a link, or swapped while it is being cleaned, is kept and named, and nothing outside it is removed. (#649, #651)
- **Uncommitted work is always kept.** Worktree removal, `scratch-clean`, and the session start and end cleanup all keep any git folder with uncommitted changes, and any folder they cannot fully check, and print one line that names it. This covers a dirty worktree, a dirty clone, another repository's worktree, a session folder that is itself a git folder, and a broken `.git` pointer. If `git` cannot list the worktrees, nothing is removed. (#82, #650, #651)
- **Removal runs no repository code.** Removing a worktree no longer runs filter drivers or other repository-configured commands. (#650)
- **Cleanup stays inside the hook time limit.** The start sweep and the end cleanup each have a deadline. When time runs out, the rest is kept, not removed, and the context line still prints. Names in the printed lines are escaped. (#651)
- **Open-source setup.** CI, a security policy, issue and pull request templates, and a contributor guide. (#44)

## 0.11.2 (2026-12-05)

- **The retro covers all your projects, with lessons and action items.** It looks at the sessions of the last week in every project, not just factory ones. A project that does not use the factory gets a report only, and nothing is changed in it. Lessons and action items are listed and applied. The headless retro runs exact, quoted command lines, so its allow list holds.
- **Approval memory (off until you turn it on, needs one `denyWrite` line).** Agents ask the Team Lead for approval, never you. The Team Lead first checks whether you already approved the same kind of request and reuses that answer; only a real doubt reaches you, with full context. Once you say yes, the same request is allowed with no expiry, and one command revokes it. It stays inert until your user settings deny sandbox writes to the approvals folder. Pushes, settings, credentials, anything on the never list and anything your own ask rules cover always ask. `approvals-ledger` lists, revokes and logs approvals.
- **Prod-only approvals are the default.** Merging to main and applying to a non-prod target need no yes. Promoting to prod still asks. A project that sets no `Approvals` line asks, so set `Approvals: prod-only` explicitly. A prod change goes only through Terraform in CI. Claude holds no secrets, and a cloud CLI sign-in with prod rights counts as a prod credential. The README and TRUST.md state this as a precondition. A non-prod apply is allowed only for a folder tree with no symlink, and anything the hook cannot prove non-prod asks.
- **Daily KPI email through your Gmail connector, no password.** The daily retro sends its digest through the connector, with no app password or secret kept. The KPI line comes first: your attention, quality, cost and speed. The digest has 30-day charts, shows a preview before the first send, and blocks on paths, secrets and private words. At most 3 recipients, set in a file the sandbox cannot write.
- **A daily retro meeting with all agents.** Before the email, the retro agent holds a meeting with every active agent, reads the KPIs and asks how to improve. The digest shows what was discussed, the issues found, and how each agent will improve for the next iteration.
- **A KPI history store.** KPI numbers are saved as files on disk through one module, so the backend can change later. The digest reads the current and the last period from it. KPI groups: Attention, Quality, Cost (tokens per merged PR) and Speed (time to done, from brainstorm to merged and in production). Merged PRs are counted from local git when GitHub fails.
- **A KPI goal for every agent.** The contract and every agent file now say the goal: excel on attention, quality, cost and speed, and improve week over week.
- **`mistakes.md` and `flow.md` in every project.** Init creates them, and a one-off `factory-backfill` adds them to existing projects.
- **Project Manager runs on Sonnet.** It uses the GitHub tools first and falls back to single `gh -R` calls. `GitHub access` defaults to `auto`.
- **Briefs and hooks.** Every brief carries the shell-form line and a budget of about 60 tool calls with a checkpoint. A third checkpoint counts as stalled, and the Architect splits the rest. A new hook prints the corrected command when a subagent chains `cd` or builds a command a rule cannot match.

## 0.11.1 (2026-11-29)

- **The owner-rules check reads Python tests properly.** For Python test files, `owner-rules` now parses the file with `ast`. A test name that only appears in a comment, a string or a call no longer counts as a test, and a `File::Class::test` ref must match the real nesting. Other languages keep the word search. (#247, #328)
- **Deploy and smoke rules tightened.** The entry HTML must be served with `no-cache` or a `max-age` of 300 seconds or less. A smoke check for a feature the app does not have is `n/a` with a one-line reason, but checks 1 to 3 (page, assets, cache) are never `n/a`. A deploy that ran a migration that is not backward compatible is not rolled back by redeploying old code: the owner's yes names the down migration or restore step, the restore point is taken first, and data lost after it counts as data deletion. (#325, #326, #330 to #334)
- **Clearer steps to vendor `owner-rules` into a project.** Copy the script from the plugin, write the plain semver version with the Edit tool, run it in a read-only CI job with no kept credentials, and follow the rule for skipping the check when the base branch has no copy yet. (#330 to #334)
- **A test guards the two version files.** The root `.claude-plugin/plugin.json` version must match `plugin/.claude-plugin/plugin.json`. (#327)
- **The repo now runs its offline tests on every pull request and push to `main`.** A `ci` workflow runs the suite on Python 3.9 and 3.13 with a read-only token and commit-pinned actions, and fails if any test is skipped. (#21)

## 0.11.0 (2026-11-29)

- **Fewer approval prompts for non-prod work (`Approvals: prod-only`, opt-in).** Setup now recommends `Approvals: all`; `prod-only` is a choice you make on purpose, and the README lists the known limits you accept with it. A new hook allows only a `gh pr merge` that it proves targets a non-prod branch: the target must match `Non-prod targets` and no `Prod targets` entry in the project facts, read from the default branch on GitHub, and the merge must be pinned to the reviewed commit. A terraform or tofu apply always asks in this version. Anything the hook cannot prove, and every other gated action, still asks. It needs the session to be started in the repo or one of its worktrees. If your own ask rules still prompt on that merge, remove `Bash(gh pr merge *)` from `permissions.ask` in your `settings.json`; the plugin never edits your settings.
- **The gate asks on more.** It now also asks before a pull request gets a new base, a `gh` alias or extension change, an unknown `gh` subcommand, a `gh api` write outside an issue endpoint, a GraphQL mutation (also when the query is held in a file, stdin, a substitution or a variable), and any change to where git or gh sends requests (`git remote`, `git config` writes, `gh config set`, `gh repo set-default`).
- **An owner-rule ledger.** A new `owner-rules` script checks the ledger of rules the owner has stated: every row must name an existing file and test, and a rule cannot be deleted, narrowed or retired without the owner's dated yes. It also lists the rules whose files a change touches, so the Test Engineer runs their tests.
- **Retro reports and checks.** `retro-check` names reports from `retro now` apart from the daily ones, prints one fix line when the sandbox blocks the state folder, has a `writable` check, and a `trend` view of each scorecard number over the last weeks with a plateau flag.
- **Retro scorecards.** `retro-scan` now reports how often you were asked to act, how many of those questions were avoidable, how often the same question came back, your attention time, run lengths, tokens per merged pull request, defects and repeat mistakes, time to done, and errors by effort level. Scheduled and system prompts no longer count as your corrections. Business checks run only from scripts committed on the default branch, only after you approve them, and never in a headless retro.
- **Team Lead rules.** Under `Approvals: prod-only` the Team Lead lists what it does without asking and what still asks. It decides small reversible choices itself and logs them in `decisions.md`, appends your corrections to `mistakes.md`, sets an effort level for each delegation (never below default for the Developer and Test), writes its own checkpoint at about 30% context, checks mobile builds on both platforms, and posts the status table when a row changes or at a gate instead of on a timer (`Status cadence` in the project facts sets an interval or turns it off).
- **Playbook, contract, init and health.** Init asks once for the prod targets ("`main` is prod" recommended) and checks that the retro state folder is writable. The deploy phase gains a post-deploy smoke check on the public hostname, with a rollback and a block on promote when it fails, and one prod bundle per release. Contract rule 9.7 states the prod-only exception, which covers no infrastructure apply. The health check warns about ask rules that still prompt on a non-prod merge (it tells you to keep your terraform and tofu apply ask rules) and about a Prod branch without protection.
- **Role rules.** The Test Engineer runs the owner-rule checks on every task. The Developer adds a ledger row and a test on the first fix of an owner-reported bug, and no hotfix skips the local checks. DevOps adds the smoke check and a rollback to the pipeline, and runs the ledger check in CI. Retro reads and clusters your corrections, shows a scorecard table, and never edits `mistakes.md`.
- **Two new guards.** A question to you with a recommended option and no tag (such as `[requirement]` or `[prod]`) is refused with a reminder to decide it yourself, unless it names an owner decision such as a gate, a delete or a cost. A delegation to the Developer or Test Engineer with `effort` set to `low` or `minimal` is refused.
- **Fixes.** The review router now treats files under `plugin/` (agents, reference, hooks, skills) as policy files for a deep review, as it did before the plugin moved into that folder. The README now shows the state folder fix and the prod-only note.

## 0.10.3 (2026-11-23)

- **Retros see sessions started in a parent folder.** A session opened in a folder that holds several projects (for example `~/code/acme` with `acme/web` inside) scanned as 0 sessions, because the scan only walked up from the session's folder. It now also looks up to 3 folders down for factory projects and counts the session for the one that holds more than half of its tool calls (at least 3): the folders a call ran in and the paths it named. A path that only shows up in a tool's output or a pasted message does not vote. Work in another git repo below the folder counts against every project; work in a deleted folder, or in a leftover folder with no git checkout (a removed worktree), votes for no one. The home folder and anything above it are never searched.
- **A worktree outside `.claude/worktrees` counts for its main checkout.** A live worktree kept next to the repo (for example `acme/worktrees/fix-1`) that carries its own tracked `docs/factory/status.md` was counted as a separate project. The scan now follows its `.git` file to the main checkout.
- **The daily retro starts at session start, with no Full Disk Access.** The 09:00 launchd job ran with no access to `~/Documents` on macOS, so it found nothing due and never ran a retro. macOS cannot grant access to one project folder only, so the timed job is gone: the first session of the day in a folder starts, in the background, the retro of that folder's own project (or the projects up to 3 folders below it, never the home folder). It runs with the folder access that session already has, checks git only for those projects, and the headless agent still reads only its one project. Run `retro-schedule install` once after the update: it turns this on and removes the old job (the next session start reminds you). `retro-schedule uninstall` turns it off.
- **The daily retro logs every run.** A run with nothing due left no line in `retro.log`, so a run that never started looked the same as one with nothing to do. Every run now logs, with the scan's skip lines, and a scan that macOS privacy blocks leaves `macos-privacy-blocked` in `retro-failed`, which the next session start shows.
- The README's Team tip now gives the 0.10.1 default (Security, UX and DevOps once per epic, FinOps off).

## 0.10.2 (2026-11-23)

- **The project has a website: [opensoftwarefactory.ai](https://opensoftwarefactory.ai/).** The plugin's `homepage` now points there and the README links to it. The plugin shows as "Open Software Factory"; the plugin and marketplace names (`software-factory@software-factory-marketplace`) are unchanged.
- The old `docs/index.html` redirect page is removed. `docs/TRUST.md`, `docs/provenance.md` and `docs/improvement-backlog.md` stay.

## 0.10.1 (2026-11-22)

- **Fewer questions.** A week of traces showed 217 questions asked of the user, and 56% were answered with the recommended first option. The Team Lead now decides a reversible, inside-the-repo choice itself (naming, wording, equivalent implementations, layout, test data, ordering), says so in one line, and asks only at approval gates, for irreversible or outward-facing steps, when the user's words conflict, or when options differ in scope or cost.
- **No approval prompts for scratch cleanup.** 31 of 32 ask-rule prompts in a week were `rm -r` on scratch folders and `git worktree remove --force` on mutation worktrees. A new `scripts/scratch-clean` deletes files, folders and throwaway worktrees, and refuses anything not strictly inside `$FACTORY_TMP` or `$TMPDIR` (symlink escapes and the root included). Agents use it instead of `rm -r`.
- **Leaner default team.** Review roles used about 1.6 times the Developer's tokens in a week, and no project had set a roster. With no `- Team:` line, UX and DevOps now review once per epic instead of on every task, and FinOps is off. Security stays per epic. Hard security triggers still run Security on the task, every reviewer still runs at release, and a project can put any role back to `per-task` with a `- Team:` line.

## 0.10.0 (2026-11-14)

- **The plugin moved to `plugin/`.** What you install is now only the agents, skills, hooks, the handoff contract, the review-route script and the Retro Engine scripts. Docs, evals, tests and images stay in the repository but are no longer shipped. Same install command, same plugin name; run the usual update once. The root `.claude-plugin/plugin.json` stays as a version pointer so older installs still see this update.
- `scripts/behavior-check` runs the evals from a temporary copy of the plugin plus `evals/`, because the eval runner only reads cases inside the plugin folder.
- The gate hook no longer reads `DATABASE_URL` from your session's environment. None of the database clients it checks reads that variable, and it holds a password. A command that sets it inline or passes `"$DATABASE_URL"` still gets asked.

## 0.9.0 (2026-11-14)

- **The factory learns from its own sessions, in every project on your machine.** A new Retro agent runs once a day, only for factory projects whose main moved. A script counts errors, hook blocks, approval prompts, time and tool calls per task, your corrections, PR review comments and CI times, with no model tokens. One Sonnet run then names the top frictions and picks at most 2 changes per project, each with an owner and the metric that proves it worked. The next retro checks that metric. A change that did not help is listed for you to drop; nothing is dropped without your yes. A published report holds no links or images.
- **Your lessons live in your own overlay, not in the plugin.** Fixes go to `~/.software-factory/overlay/` (set `SOFTWARE_FACTORY_HOME` to move it), which plugin updates never overwrite. An entry can add or tighten a rule, never loosen one; anything that touches security, or lowers a review through a setting, waits for your yes. After a plugin update, an entry the plugin now covers is retired and one whose rule changed is marked stale until you decide.
- **Every fix waits for your yes.** Session setup asks once whether to run the retro daily. Run `/software-factory:retro` for a retro now (it also covers a branch that never reached main) and `/software-factory:retro review` to answer what waits.
- **The daily run is headless and fenced.** It has its own permission set: no web, no MCP, reads only the run folder, overlay, upstream, the plugin and the project, writes only to its work folder and upstream. `retro-check publish` refuses a report that copies 8 or more words of raw messages.
- **Lessons seen in 3 or more projects become a draft change to the plugin**, scrubbed of project names, paths and quotes by a script check. Nothing is pushed or opened without your yes. Raw messages stay in `~/.software-factory/`.

## 0.8.4 (2026-11-14)

- **Repeat commands stop asking for approval every time.** A week of traces showed about 3,000 sandbox-off Bash calls, most of them build-and-test runs sent as inline chains (`eval "$(...)"; ...; for s in ...; do ...; done`) or as scripts in a scratch folder. Neither can match an allow rule, and a scratch path changes every session, so the user approved the same run again and again. Contract rule 9.15 now says: a command you run more than once becomes a script in the project's `scripts/` folder, committed with the task and run as one plain command by absolute path. The agent hands the Team Lead `allowlist: Bash(<absolute path> *)`; the Team Lead asks the user once and adds it to the project settings (`session-setup` step 2).
- **Subagents may write to Claude Code's own session scratchpad.** The project-bounds hook blocked `/private/tmp/claude-<uid>/<project>/<session>/scratchpad`, which Claude Code itself tells subagents to use (96+ wasted turns in a week). Loose files elsewhere in the temp folder are still blocked.
- **Shell form, in three lines.** Rule 9.15 now spells out one command per call, literal absolute paths in directory flags (never `git -C "$W"`), and scripts for tools without a directory flag. These blocks cost about 700 turns in a week.
- **Sandbox off only after a sandbox error.** Agents run every command in the sandbox first and never turn it off up front, never for `gh` or `git push`.
- **No more calls to tools that are not there.** Agents check their tool list and search with `grep`/`rg` through Bash when Grep or Glob is missing; no subagent role has Monitor.
- **Background processes are stopped by ID.** Agents record the shell ID or PID of every server or emulator they start and stop it with TaskStop or `kill <pid>`, never `pkill -f`, which the auto-mode classifier denies.
- **Smaller tasks.** Developer tasks averaged about 225 tool calls against a target of 80. The Architect now splits any task over about 5 production files, 2 acceptance criteria, or one that spans UI and backend; the Team Lead sends the rest of a story back for splitting when a Developer dispatch passes about 120 calls.
- **Flaky tests are quarantined at once.** A test that passes on an unchanged rerun is quarantined with an issue in the same turn, with no debugging rounds, and the user is told which test and what it failed on.
- **Mock parity.** In Review mode the UX Designer screenshots the local build and compares it with the mock the user approved; a visible difference is at least Major.
- **Pushing a task branch no longer asks.** The gate hook flags a push only when it goes to a shared branch (`main`, `master`, `dev`, `develop`, `staging`, `prod`, `production`, `gh-pages`, `release/*`), or when it is a bare or `HEAD` push, a plain force push, a delete, or a push of tags, `--all` or `--mirror`. `git push -u origin feature/x` and `--force-with-lease` to a task branch pass. Merges stay gated. The hook still never answers "allow", so your own permission settings decide whether you are prompted.
- **Repeat bugs get a regression test.** When the user says a bug came back, the Developer finds why the earlier fix did not hold and adds a test that fails without the fix.

## 0.8.3 (2026-11-11)

- **New repo name: `achisolomon/open-software-factory`.** The install line, links, homepage and the version check now use the new name. GitHub redirects the old URL, so existing installs keep working. The plugin and marketplace names (`software-factory@software-factory-marketplace`) are unchanged.

## 0.8.2 (2026-11-08)

- **Fewer wasted turns in subagents.** Contract rule 9.15 lists the tool failures that repeated most in real traces (missing Grep and Monitor tools, bad `--jq` quoting, missing labels) with the working form for each, and points to 9.12 for shell file writes and scratch.
- **No chained commands.** Rule 9.15 now tells agents to run each command on its own (no `cd X && cmd` or `cd X; cmd`) and to use absolute paths and directory flags (`git -C`, `npm --prefix`, `terraform -chdir`, `gh -R`), because permission hooks can block chains. A tool with no directory flag gets absolute paths or a short script under `$FACTORY_TMP`.
- **Cloud reads stay at project scope.** Rule 9.15 also tells agents that org- or billing-level reads (billing budgets, org IAM, org policies) are usually denied; a denied read is reported as a gap, not retried or routed around.
- **Subagents end the run on the reply block.** With a handback tool (for example `SubagentHandback`) the whole block goes in that call; otherwise it is the final text message. A run that ended on any other tool call was recorded as a failed subagent.

## 0.8.1 (2026-11-07)

Faster runs, fewer tokens, and you choose who is on the team. Measured on two real runs of 41 and 48 hours: the Developer averaged 65 minutes and 249 tool calls per task, Security reviewed almost every task, four foreground CI watches held Developers for 9 hours, and the Team Lead's context sat at a median of 187K tokens per turn.

- **Choose who is on the team.** A new `- Team:` line in `project-facts.md` sets Security, UX, FinOps and DevOps each to `per-task`, `per-epic` or `off`. Init asks once; say "skip UX for this epic" any time. With no line, Security runs per epic and the rest per task.
- **Security per epic by default, per task only on hard triggers.** `review-route` now splits security triggers in two. Hard (auth code, security rules files, secrets, new or changed dependencies, payments, migrations, agent instruction files, a deleted guard, a deep route) always run Security on the task, whatever the roster says. Soft (the words auth, token or session in new code, HTTP calls, models and storage folders) follow the roster, by default one Security review of the whole epic's diff at epic end. Tests, docs and generated code-graph output (`graphify-out/`) no longer trigger Security or UX. Reviewers the route marks `epic-end` are queued in `status.md` and run once when the epic's last task is done.
- **No more waiting in the foreground.** A new hook, `hooks/no_wait.py`, refuses `gh pr checks --watch`, `gh run watch`, polling loops with `sleep` and sleeps over 30 seconds in factory subagents. The agent returns `in-progress` with the CI run in `Job:` instead. The Team Lead watches CI with one background command rather than polling.
- **Smaller tasks, fewer fix rounds.** The Architect sizes tasks at about 80 Developer tool calls and splits bigger ones. A Developer past about 120 calls stops and proposes a split. Before handing back, it checks its diff against the new `reference/review-checklist.md` and the brain's recurring findings. A fix round must change what the reviewer objected to.
- **A lighter Team Lead.** Init, Discovery, Architecture, design reviews, Release readiness, Deploy, the infrastructure gate, the templates and lesson promotion moved to `reference/team-lead-phases.md`, read only at that step: `agents/team-lead.md` went from 54 KB to 42 KB, though this release also adds rules to it. The Team Lead batches its `status.md` edits per wave, sends long command output to a file, and leaves issue work to the Project Manager.
- **Cheaper reading.** Every agent reads code with Read, Grep and Glob instead of `cat`, `sed -n` and `grep` in Bash. When a project has a code graph (`graphify-out/graph.json`), agents ask it first and read only the lines it points to.
- **Per-agent effort.** The Developer, Test Automation Engineer, UX/UI Designer and FinOps Engineer run at `effort: medium`. The Architect, Security and the Team Lead keep their default effort.
- **Upgrade note.** Projects without a `- Team:` line now get Security per epic instead of on most tasks. Add `- Team: security=per-task` under Preferences in `project-facts.md` to keep the old behavior.

## 0.8.0 (2026-11-03)

- **New agent: the Exploratory QA Engineer.** A black-box bug hunter that uses the running app like a user, at the end of an epic and whenever you ask. It works only in local or disposable environments, never shared or production ones. Before it reads any code it writes a failing repro test for each bug, and it marks that test with a quarantine marker so the suite stays green until the bug is fixed. Method adapted, in our own words, from tester-army/e2e (see [provenance](docs/provenance.md)); the tool is neither bundled nor pinned.
- **Team Lead and Test Engineer wiring.** The Team Lead calls the explorer at epic end and on request. The Test Automation Engineer owns the repro tests from un-quarantine on and allows the explorer to quarantine its own.
- **The gate hook asks before more risky commands.** It now asks first for remote database clients, docker volume removal, firebase deletes and `gh` writes to other repositories.
- **Four new evals** cover the explorer's rules, for 29 in total. The README now also carries the real agent, eval and test counts, and `tests/test_release_files.py` keeps them honest.
- **Upgrade note.** Add `.software-factory-withheld/` to your project's `.gitignore`. Without it, the explorer stops with `needs-input` when it finds a security issue in a public repository, because it will not write the details where they could be committed.

## 0.7.6 (2026-11-03)

- **A Project Manager keeps GitHub current, and the Product Manager files its own story issues.** Before, the Product Manager had no shell, so it could only draft story issues and the Team Lead had to file them by hand. Now the Product Manager opens and updates one issue per story (`S-NNN`) as it writes the backlog. A new Project Manager agent (Haiku) sets up the board, opens any missing story, task or finding issue, and moves each issue's status and posts its comments as the Team Lead reports events. It also audits the board against the files before each gate, at each epic end and on resume. The gate hook lets both agents run only `gh` from the shell.
- **Choose how they reach GitHub: `gh` or the GitHub MCP server.** Init now asks (`GitHub access` in `project-facts.md`), with pros and cons. `gh` is recommended: it uses your existing login, and every agent can file its own findings. With `mcp`, the Product Manager and Project Manager use the GitHub MCP tools and no shell. You add the server once with a personal access token, the board is created once in the GitHub web UI, and the Project Manager files the other agents' findings at its next audit.

## 0.7.5 (2026-11-02)

- **No folders in your project unless an agent needs scratch space.** 0.7.3 and 0.7.4 created `.software-factory-tmp/` (with a `.gitignore`) in every project at every session start. Now the session start only sets `$FACTORY_TMP`; the folder appears only when an agent creates it for scratch work, and is deleted when the session ends. Git ignores it through one line in `.git/info/exclude` (never shown or committed), not a file in your project. The first session after updating also removes the empty `.software-factory-tmp/` that 0.7.3 and 0.7.4 left behind.

## 0.7.4 (2026-11-02)

- **Factory agents can no longer leave files outside the project.** A new hook, `hooks/project_bounds.py`, refuses a factory subagent's Write, Edit or NotebookEdit outside the project folder and points it at `$FACTORY_TMP`. The reply check (`hooks/check_reply.py`) now also sends a subagent back when new files or folders appeared beside the project while it ran (for example from a script), and lists them so it deletes them before it finishes. `tests/test_scratch_leaks.py` replays both leaks seen on 2026-11-02.

## 0.7.3 (2026-11-02)

- **Scratch files stay inside the project and are cleaned up.** Agents had left dozens of test copies and fake home folders next to the project, outside it, and never deleted them. Each session now gets its own git-ignored scratch folder, `<project>/.software-factory-tmp/<session id>/` (`$FACTORY_TMP` in Bash). A new hook, `hooks/scratch.py`, creates it when the session starts and deletes it when the session ends. At each start it also deletes `.software-factory-tmp/` folders left by crashed sessions (untouched for 24 hours). Contract rule 9.12 and the Developer, Test and Performance agents now require every scratch file to go there, and to be removed before the agent replies.

## 0.7.2 (2026-11-02)

- **Plugin icon and links.** A square plugin icon, and `homepage` and `repository` in `plugin.json`, ready for the claude.ai plugin directory.

## 0.7.1 (2026-11-02)

- **New setup option: Expensive + max models (not recommended).** `Model policy: max` runs the Team Lead and the Architect's design and reviews on Fable, and every Sonnet row on Opus. Very expensive: it can burn through your Claude limits very fast. The Team Lead confirms the choice once, shows it at the top of each status, and drops to Opus if you hit a usage limit. Say "use default models" to leave it.

## 0.7.0 (2026-11-01)

- **Claude Code only.** Codex support was never tested end to end, so it is removed: the Codex plugin and marketplace manifests, the portable `plugin.json`, the Codex installers and role runner, the Codex model routing, the `factory-protocol` role playbook, their tests, and every "in Codex" line in the agents, skills, contract and docs. Agent instruction files under `.codex/` in a project diff still route to Security.
- **Open source.** AGPL-3.0 license, `CONTRIBUTING.md`, starter issues, and a new README (hero image, demo video, bring-your-own-spec, three-step setup).
- **Bring your own spec.** A spec from Superpowers, BMAD, OpenSpec, Spec Kit or similar is the PRD; the Product Manager reviews it for gaps and never rewrites it.

## 0.6.4 (2026-11-01)

- **Links before approval.** At Gate 1 the Team Lead makes sure the Product Manager names each file it wrote, sends it back if not, and links the vision, PRD, backlog and flows before asking you to approve. At every gate, each document you are asked to approve is linked, and the links are repeated in the question itself. New eval `gate-1-links-first`.

## 0.6.3 (2026-11-01)

- **One-line terminal install.** The README installs with one `claude plugin` line in a terminal, with first-run checks and fixes for common install errors. The `/plugin` chat command is not available in the VS Code extension.
- The Team Lead gives the terminal update command (not `/plugin marketplace update`) when it tells you how a plugin change reaches a project.
- Release notes moved from the README to this page.

## 0.6.2 (2026-10-31)

- **Pace: speed.** Say "I want speed" (or set the speed preference) and the Team Lead runs a lighter loop: the skeptic pass only for Security findings and for auth, payments or data deletion; only the required reviewers plus Test and Architect; the Architect's fast check in parallel with tests; independent tasks in parallel, up to three Developers. Gates, approvals, Security and a deep review route are unchanged.
- **Long jobs go to the background.** Any wait over about three minutes runs in the background and hands back `in-progress`. No sleep or polling loops.
- **Status table by default.** A status every 15 minutes is on by default; `Status cadence: off` turns it off. New `/software-factory:status` command shows the team table on demand.
- **Opus again for the Team Lead and Architect.** The model hook blocks Fable in a factory project unless the prompt says `Fable requested by user: ...`.

## 0.6.1 (2026-10-31)

- **Load ceiling with any shared load target.** When the Team Lead asks to run load against a shared environment such as staging, it asks for the environment and the load ceiling together, in both Claude Code and Codex.
- **Explore lookups run on Haiku.** The model hook blocks an Explore dispatch that is not on Haiku in a factory project, unless the prompt says `Why not haiku: <reason>`.
- Eval fixes: fixtures use the run's date, and the triage eval accepts inline triage.

## 0.6.0 (2026-10-31)

- **Performance Engineer (new agent, Opus).** Finds what breaks under load (missing indexes, N+1 queries, locks, pool limits, unbounded work), sizes the system against the NFRs, plans and runs load tests, and reports each bottleneck with its cause and fix. Runs at release readiness and on request, never per task, and never against production.
- **Test Engineer as devil's advocate.** Hunts for where the code breaks. Test-first is the preferred practice (test-after is a Nit, a missing test is a finding). Anything not testable by automation is a Major for the Architect and Developer. The Definition of Done gains an API-first item.
- Team Lead and Architect tried Fable first with an Opus fallback (reverted in 0.6.2).

## 0.5.9 (2026-10-30)

- The team table survives compaction, and Workflow agents are read from the run folder.
- Hooks find the factory project inside a multi-repo workspace folder. Session start flags a missing auto-compact threshold (default 30).
- `evals/`: 20 behavior cases plus offline suite checks.

## 0.5.8 (2026-10-29)

- `health` skill: a read-only health check of a factory project.
- Changes to agent instruction files are routed to Security review.
- Prompt drift test, and the GitHub Project works as the dashboard.

## 0.5.7 (2026-10-29)

- Machine-wide local CI lock template, so parallel worktrees don't run CI over each other.

## 0.5.6 (2026-10-28)

- The team table keeps the IDs of finished agents. The Issue column is always a link or none.

## 0.5.5 (2026-10-27)

- One-line update command for the VS Code terminal, or ask Claude to update the factory.

## 0.5.4 (2026-10-27)

- One team table with running, blocked, done and to do rows.

## 0.5.3 (2026-10-27)

- Session start shows the running version and offers an update when a newer one is published.

## 0.5.2 (2026-10-27)

- The team table and In flight table show each agent's own ID and the task's issue link.

## 0.5.1 (2026-10-27)

- Version bump so installed 0.5.0 copies update.

## 0.5.0 (2026-10-27)

- **Say "team lead".** Typing "team lead, <request>" (or "team leader") hands the session to the Team Lead. No slash command needed.
- **Code-enforced gates (Claude Code).** Hooks ask before pushes, merges, deploys, infrastructure changes, publishes and recursive force deletes, refuse shell-written file edits from subagents, check that every subagent reply has the required fields, and remind the Team Lead to resume after compaction. See [docs/TRUST.md](docs/TRUST.md) for what is enforced and what is still a prompt.
- **Briefs with claims.** Every delegation says what "done" means (named claims, each with the check that decides it) and what the sender is least sure of. Replies answer each claim.
- **Skeptic pass.** A Blocker or Major finding gets one read-only agent whose only job is to refute it with evidence. Nothing is dropped silently.
- **Review routing.** `scripts/review-route` reads the diff (paths, added lines and removed lines) and says which reviewers are required and whether the review is standard or deep. It can add reviewers, never drop one.
- **One runner per worktree, mutation checks, zero errors in logs.** Only one agent runs tests or builds in a shared worktree. Critical tests are proven by a one-line mutation in a disposable worktree. Logs must be clean, and noisy logs are fixed, not muted.
- **Long jobs, local tracking, restart safety.** Agents hand back `in-progress` with a job to check. `Tracking: local` keeps work out of GitHub. A `## In flight` table plus the `resume` skill and a compaction hook make restarts safe.
- **Session settings.** `session-setup` writes auto-compact and exact-command permissions to the project's `.claude/settings.json`, after you approve the diff.
- **Links, not numbers.** Every issue, PR, commit, CI run or work item (GitHub, Jira, any tracker) the factory mentions is a clickable link, so you never have to look one up (contract rule 9.14).
- **Team table.** Every status while work is running starts with one table: what is running, what finished since the last status, and the next steps to do (status, agent ID, model, worktree, issue link, task, last update) and a separate table of background processes. Inherited models and coordinators that run no model are labelled as such.
- **GitHub Actions budget.** FinOps forecasts CI minutes and storage, reads actual Actions usage (read-only), flags waste in workflows, and reviews every CI workflow change.
- **Retro asset and plan drift batching.** Each epic ends with a retro that must name the asset it produced. Plan-text fixes are batched into one Architect pass.

## 0.4.0 (2026-10-21)

- Codex support: the factory runs as a Codex plugin, published to a Codex marketplace.
- Economical QA: the Test Engineer uses the bundled `frontend-testing` skill for web UI work, with no extra QA agent.

## 0.3.0 (2026-10-19)

- Triage, a factory brain per repo, by-reference handoffs, model routing and bounded fix loops.

## 0.2.0 (2026-10-16)

- First published version.
