<p align="center">
  <img src="assets/social-preview.jpg" alt="Software Factory: your spec goes in untouched, a Team Lead orchestrates a line of specialist AI agents (architect, developer, test, security, UX, DevOps, cost, performance, product), and a finished, approved product comes out" width="100%">
</p>

# Open Software Factory

**Everyone can build a software factory. The best one will be built together.**

An open-source AI software team for Claude Code: specialist agents (Architect, Developer, Tester, PM, Security, UX and more) that take your spec to a tested, reviewed release. The team keeps growing.

**[Use it](#quick-start). [Improve it](#contribute). [Star it](https://github.com/achisolomon/open-software-factory).** Or see the [website](https://opensoftwarefactory.ai/).

## See it work

A real run on [aitoolreview.ai](https://aitoolreview.ai): the Team Lead dispatches the Product Manager, Architect, UX Designer, Developer and DevOps, and posts the team table as they work. Press play, pause any time, or open it full screen.

https://github.com/user-attachments/assets/8dabfe4a-e521-4b5e-9639-d8af3ca6259e

The agents are checked too: 36 behavior evals and 2616 offline tests guard their rules and approval gates.

## What you get

- **A full AI software team in your editor**: Architect, Developer, Tester, Product Manager, Security, FinOps, DevOps, SRE, UX and Performance, led by a Team Lead you talk to.
- **Quality you can check**: every task is tested and reviewed, and "done" means re-run command output, not an agent's word.
- **You stay in control**: no push, merge, deploy, paid resource or data deletion without your explicit approval.
- **Sensible model costs**: each agent runs on the smallest model that does its job well (see [Meet the team](#meet-the-team)). Haiku handles triage and lookups, Sonnet builds and runs routine reviews, and Opus is kept for product, architecture, security and final gates. Say "conserve my limits" to go cheaper; that changes models, never steps or gates.

## Quick start

1. **Install once per machine.** Paste this line into a terminal (in VS Code: Terminal > New Terminal, not the Claude chat box):

   ```bash
   claude plugin marketplace add achisolomon/open-software-factory && claude plugin install software-factory@software-factory-marketplace --scope user
   ```

   It ends with `Successfully installed plugin: software-factory@software-factory-marketplace (scope: user)`. Then reload VS Code: Cmd+Shift+P, **Developer: Reload Window**.

2. **Say "team lead" with one small job.** Open your project in VS Code, start a new Claude Code chat and give the team a small, real task:

   ```text
   team lead, fix the typo in the log message
   ```

   Small work takes the fast path: a Developer makes the change, the Architect reviews it and the Test Engineer verifies it. The first time in a project, the Team Lead asks whether to set the project up first. Say yes: setup asks a few project questions in one batch (stack, compliance, budget, whether agents may commit locally), then creates `docs/factory/`, maps an existing codebase and sets up a GitHub Project board. To run setup yourself, use `/software-factory:factory-init` (type `/factory` in the chat box to find it). Its first reply starts with `Software Factory v<version>`, which means the team is loaded.

3. **Then bring a spec.** For a feature or a whole product, the Team Lead expects a clear spec before the team starts. Write it with the spec-driven tool you like, such as [Superpowers](https://github.com/obra/superpowers), [BMAD](https://github.com/bmad-code-org/BMAD-METHOD), [OpenSpec](https://github.com/Fission-AI/OpenSpec) or [Spec Kit](https://github.com/github/spec-kit) ([compare spec-driven tools](https://aitoolreview.ai/?subcategory=spec-driven)). The factory uses these tools instead of replacing them: the Product Manager checks your spec for gaps (metrics, NFRs, testable acceptance criteria) but never rewrites it. Then:

   ```text
   team lead, build docs/spec.md
   ```

   The team goes to work, and stops for your approval at every important decision.

**Optional setup**

- **If the sandbox blocks the retro state folder**, add the state folder (`~/.software-factory`) to `sandbox.filesystem.allowWrite` in `~/.claude/settings.json`, then run it again. The plugin never edits your settings.
- **Daily digest (off by default).** After the daily retro, `retro-digest` builds one HTML page: the KPI scorecard by group (Attention, Quality, Cost, Speed), this period against the last, a 30-day chart per group's headline KPI (one bar per day, gaps for days with no data, today against 7 days ago), then the full report. `retro-digest preview` writes it to your state folder and prints the path, and sends nothing. To get it by mail: look at the preview; connect the Gmail connector in your claude.ai account (the mail is sent from that account; no password, app password or Keychain item is stored on your machine); add `~/.software-factory/approvals` to `sandbox.filesystem.denyWrite` in `~/.claude/settings.json` (the send refuses without it, so no session can add an address); then write `approvals/email.json` in the state folder yourself, in a Terminal window, as `{"enabled": true, "to": ["<recipient 1>", "<recipient 2>"]}` (a local file, not in any repo, yours alone, at most 3 addresses; an `email` block in `retro-settings.json` is ignored); run `retro-digest send --now` once in a Terminal window. `retro-digest setup` prints these steps. A scrub runs before every send and a hit blocks it. A guard hook allows the one headless Claude call only for exactly those recipients and exactly that digest text; if the send fails, the digest is kept as `retros/<day>/digest-unsent.html` and `retro.log` says why.
- **Fewer prompts with `Approvals: prod-only` (the default; `Approvals: all` is the opt-out).** Promotion to prod, prod applies and prod deploys still ask. It allows a `gh pr merge` that the hook proves targets a non-prod branch, and a `terraform` or `tofu` apply that it proves sits in a non-prod `dir:` folder. A workspace, `destroy`, `-target`, a symlinked folder and anything the hook cannot prove still ask. If your own ask rule still prompts on that merge or apply, remove `Bash(gh pr merge *)` and the `terraform` and `tofu` apply entries from `permissions.ask` in your `settings.json`; keep your ask rules for `terraform destroy`, `gh release`, `git push --force*` and your prod promote command. The plugin never edits your settings. By using it you accept these known limits: a pull request's base branch can be changed in the second between the hook's check and the merge, unless the Prod branches require an approving review; the hook cannot see shell aliases, or edits to `.git/config` made through file edits; the plugin's state folder (including its overlay) stays writable by the session; and an agent that edits both local copies of the project facts can remove the facts' `cmd:` asks. Some unusual command shapes (for example xargs chained with another wrapper) may still get no ask from the gate; they are tracked as known gaps. **Hard precondition:** the non-prod apply allow is safe only when the Claude session holds no secrets at all (no API key, token, password, service-account file or prod credential in the session, its environment, a prompt or a file it reads). A cloud CLI sign-in (`gcloud`, `aws`, `az`, `firebase`, a `kubectl` context) whose account has prod rights counts as a prod credential and must not be reachable from a Claude session. Connected apps on your own sign-in without prod rights, such as `gh auth` or a GitHub or Gmail connector, are fine. Prod applies and promotions run only in CI behind a protected environment, and the DevOps agent never asks for a secret or places one in a session.
- **No prompts with `Approvals: no-wait` (opt-in).** For sessions nobody watches. The gate never asks: routine and non-prod work goes, a form it cannot check is denied with a simpler one, work that is not pushed is protected, and a production step waits in the owner inbox while the session carries on. Only you approve production. Use it only where the session's credentials cannot reach production by another way; see [what the hooks do and do not do](https://github.com/achisolomon/open-software-factory/blob/main/docs/TRUST.md).
- **Claude cloud sessions.** GitHub refuses GraphQL there, so `gh pr`, `gh issue` and `gh label` fail. The agents use the REST forms in [contract rule 9.18](plugin/reference/handoff-contract.md), and the gate judges each one as strictly as the gh command it stands for.

- **Run it on a spare machine, in containers.** The [`host/`](host/README.md) kit runs one container per GitHub owner, with a default-deny firewall and approvals off, and lists each repo as a session in claude.ai/code, the Claude desktop app and the phone app. Prod actions still ask. Read its "Before you turn approvals off" section first.

**Troubleshooting**

- "No matching commands": open a new chat, or reload VS Code (Cmd+Shift+P, **Developer: Reload Window**), then type `/factory`.
- Check what is installed with `claude plugin list` in a terminal. software-factory should show as enabled, user scope, at the latest version.

## Contribute

Every improvement you make for your own projects can make the factory better for everyone:

- **Found a gap?** [Open an issue](https://github.com/achisolomon/open-software-factory/issues/new): a review the agents missed, a gate that was too loose or too strict, a step that wasted time or tokens.
- **Want to start small?** Pick a [`good first issue`](https://github.com/achisolomon/open-software-factory/labels/good%20first%20issue).
- **Fixed it?** Open a pull request. Agent prompts live in `plugin/agents/`, the shared rules in `plugin/reference/handoff-contract.md`, and the code-enforced gates in `plugin/hooks/`. See [CONTRIBUTING.md](CONTRIBUTING.md).
- **Have an idea?** Check [docs/improvement-backlog.md](docs/improvement-backlog.md) first, then start a [discussion](https://github.com/achisolomon/open-software-factory/discussions).
- **Like it?** Give it a star and tell a friend.

## Meet the team

16 agents, what each one does and the model it runs on:

| Agent | Model | What it does |
|---|---|---|
| **Team Lead** | Your session's model (Opus by default) | Runs the process: plans, delegates, tracks the status board, enforces the gates, curates the factory brain, talks to you |
| **Triage Classifier** | Haiku | Classifies every new request first (type, size, path, which reviewers are needed) so small work takes the fast path. Read-only |
| **Product Manager** | Opus | Vision, PRD with measurable goals and NFRs, backlog of stories with Given/When/Then acceptance criteria, release acceptance; files the story issues on GitHub |
| **Project Manager** | Sonnet | Keeps the GitHub issues and Project board current: sets up the board, opens missing issues, moves each issue's status and comments as work moves, audits the board before each gate. Uses the GitHub tools when connected, else only `gh` |
| **Software Architect** | Opus for design, Sonnet for routine reviews | Mermaid repo maps, system design, ADRs, contracts, task breakdown, coding standards, and code review (clean code, OOD, DRY, patterns, scalability) |
| **Software Developer** | Sonnet (Opus for a third fix round) | Implements one task at a time with unit tests, on a local branch; fixes review findings |
| **Test Automation Engineer** | Sonnet | The team's devil's advocate: test strategy, integration, contract and E2E tests, per-task verification that hunts for where the code breaks, prefers test-first and enforces API-first, release regression |
| **Exploratory QA Engineer** | Sonnet | Black-box bug hunter: explores the running app like a user at the end of an epic and on request, only in local or disposable environments, writes a failing repro test before reading code, and quarantines it with a marker |
| **DevOps Engineer** | Sonnet | Environments, containers, CI/CD, infrastructure as code, observability, runbooks, all validated by dry runs |
| **FinOps Engineer** | Sonnet | Cost model with sourced prices, cost guardrails, cost reviews of changes, actual-vs-forecast |
| **Security Engineer** | Opus | Threat model (STRIDE), security requirements (ASVS), security reviews and scans, final release gate |
| **UX/UI Designer** | Sonnet | User flows, textual screen specs and design tokens, usability and accessibility (WCAG 2.2 AA) reviews of UI changes, final UX gate |
| **Performance Engineer** | Opus | Load tester and sizing expert: finds what breaks under load (missing indexes, N+1, deadlocks, pool limits), sizes the system against the NFRs, plans and runs load tests. Runs before a merge to main or a deploy, and when you ask, not per task |
| **SRE Engineer** | Sonnet (Opus for alert design) | Makes alerts actionable: designs the alert table with levels and bands, consolidates the three-role alert review, fire-tests alerts on dev, runs the weekly alert review and writes root-cause records. Reads the cloud only through a read-only identity; never applies infrastructure |
| **DBA** | Sonnet (Opus when a change drops or rewrites data) | Reviews changes to a schema, a migration or SQL: lock risk, data loss, rollback, batched backfills, indexes, charset, SQL injection. Assesses an existing database (grants, exposure such as a public phpMyAdmin, backups) and writes the backup and restore plan. Never runs DDL or DML on a shared database |
| **Retro** | Sonnet | Once a day, for each factory project whose main moved, reads the sessions (errors, approval prompts, time per task, your corrections) and drafts at most 2 fixes for the causes as your own lessons, which wait for your yes. Lessons seen in 3+ projects become a draft change to the plugin. Runs on your machine; your messages are never quoted: the report holds counts and paraphrases and is copied into the project. Each day it also leads a short retro meeting with every agent that worked (what was discussed, the issues found, how the agents will improve next time); the minutes go into the daily digest, and only your yes changes an agent's rules |

Read-only lookups run on Haiku. To change the policy, see [Tips](#tips).

Current version: 0.16.0. What changed in each release, newest first: [release notes](CHANGELOG.md).

## Tips

- **Spend less and go faster** with these skills, all on [AI Tool Review's cost-reduction list](https://aitoolreview.ai/?tag=cost-reduction):
  - [Ponytail](https://aitoolreview.ai/tools/ponytail/): makes agents write the smallest change that solves the task.
  - [Caveman](https://aitoolreview.ai/tools/caveman/): terse replies that cut output tokens.
  - [Token Optimizer](https://aitoolreview.ai/tools/token-optimizer/): finds where your context and tokens go, and trims it.
  - For writing the spec, [Superpowers](https://aitoolreview.ai/tools/superpowers/) is a good start.
- **Work in a worktree.** Ask Claude to enter a worktree before it starts (Claude Code's `EnterWorktree`), so each session gets its own branch and working copy, and parallel sessions on the same repo never collide. See [AI Tool Review's guide to Claude Code worktrees](https://aitoolreview.ai/guides/claude-code-worktrees/).
- **Compact early.** Once the context passes about half full, compact: long runs get slower, costlier and less accurate as the context fills. `/software-factory:session-setup` sets auto-compact (default 30% of the window) so it happens on its own. The Team Lead keeps its state on disk after every wave, so after a compaction it carries on without a hand-written summary; run `/software-factory:resume` if it seems lost.
- **Models**: the Team Lead sets the model for each delegation by the kind of work (the table in [Meet the team](#meet-the-team)). Fable runs only when you ask for it. Set `Model policy: default | conserve | quality | max` in `project-facts.md`. `max` puts the Team Lead and the Architect's design and reviews on Fable and the rest on Opus. It is not recommended: it can burn through your Claude limits very fast. You can also just say "conserve my limits" mid-session; conserving changes models, never steps or gates. Each agent's frontmatter `model:` is only the fallback.
- **Choose who is on the team**: the `- Team:` line in `project-facts.md` sets Security, UX, FinOps, DevOps and DBA each to `per-task`, `per-epic` or `off` (default: Security, UX, DevOps and DBA once per epic, FinOps off). A DROP or TRUNCATE still always runs the DBA. Security still reviews a task whenever it touches auth, security rules, secrets, dependencies, payments or migrations. Or just say "skip UX for this epic".
- **Speed**: set `Pace: speed` (or say "I want speed") to trade extra checking for speed: fewer optional reviewers and skeptic runs, independent tasks in parallel; gates, approvals and Security stay.
- **Fewer approval prompts** (off until you turn it on): once you answer yes to a permission prompt, the same kind of request is allowed next time without asking. Pushes, merges, deploys, settings, credentials and anything your own ask rules cover always still ask. A factory agent's new request goes to the Team Lead, not to you. Turn it on with `python3 <plugin folder>/hooks/approval_ledger.py on --scope factory`. It stays inert until your user settings deny sandbox writes to the ledger (`"sandbox": {"filesystem": {"denyWrite": ["~/.software-factory/approvals"]}}`), so a sandboxed agent cannot forge an approval; `on` prints this line and `check` says whether it is there. The overlay folder is not denied, so `retro-check apply` keeps working. A command that runs project code (`make`, `pytest`, `docker compose`, npm scripts, a script and its imports) is replayed only when it ran inside the sandbox, and the sandbox counts as on only when your user or managed settings set `"sandbox": {"enabled": true}` and no settings file says anything else (Claude Code's default is off, so a missing key counts as off; `check` prints what it sees). Outside the sandbox, a command that names a config file (`kubectl --kubeconfig`, `curl -K`, `gcloud --flags-file`), a program run by path (`./git`), or git with a second `-C` or in a folder whose `.git` is a pointer file, a link or has a `commondir` file, or that looks like a bare repo, is never replayed. The ledger trusts the bare `git` and `gh` it finds on PATH, so keep folders an agent can write off PATH. Then use the same file with `list`, `revoke <id>`, `log` and `off`. Delete `~/.software-factory/approvals/settings.json` to switch it off.
- **Project memory**: specialists keep learnings in `.claude/agent-memory/<agent>/` per project. Commit it to share with your team, or add it to `.gitignore`.
- **GitHub issue tracking**: give `gh` the `project` scope once: `gh auth refresh -s project`. Without it, tasks are tracked in `docs/architecture/tasks.md`. Init also offers the GitHub MCP server instead of `gh` for the Product Manager and Project Manager (no shell for them, but you add the server with a personal access token); `auto` is the default (GitHub tools first, `gh` as the fallback).
- **Commit the `docs/` folder** now and then, so the team's state is versioned with the code.

## How it works

```mermaid
flowchart LR
  I[Init] --> D[Discovery<br/>PM] --> G1{{Gate 1<br/>PRD}}
  G1 --> A[Architecture<br/>Architect] --> R[Design reviews<br/>Security · FinOps · DevOps · Test · UX] --> G2{{Gate 2<br/>Design + cost}}
  G2 --> B[Build loop per task<br/>Developer → Test + Architect + Security + FinOps + UX] --> RR[Release readiness<br/>+ Performance load tests] --> G3{{Gate 3<br/>Release}}
```

<details>
<summary>The gates and rules the team follows</summary>

- **Triage first.** The Team Lead classifies clear small requests inline using the Triage Classifier rules and delegates ambiguous or substantial ones. The resulting path (`fast-path` up to `full-lifecycle`) decides how much process runs. The Team Lead can add process, never remove it without you.
- **A factory brain per repo.** `docs/factory/brain.md` holds short, verified facts about the repo (build quirks, recurring findings) that every agent reads. Agents propose notes; only the Team Lead writes them.
- **Bounded, evidence-based loops.** At most three fix rounds per task and three attempts per failing check; "done" means command output re-run by the Test Engineer and the Architect, not the Developer's word. Every task ends as `done`, `blocked`, `max-rounds` or `stalled`.
- **One contract, one owner per artifact.** `plugin/reference/handoff-contract.md` defines every path, ID, severity level, the Definition of Done and the reply format. Every agent reads it first.
- **Your project's specifics live in your repo**, not in the agents: `docs/architecture/project-facts.md` (stack, cloud, compliance, budget), `docs/standards/coding-standards.md`, the PRD, ADRs and so on. The same agents work on any project.
- **The Team Lead is your main session.** Subagents can't ask you questions, so they return their questions to the Team Lead, which batches them for you.
- **Work is tracked in GitHub.** Tasks and findings are GitHub issues on one GitHub Project board (Todo, In Progress, In Review, Changes Requested, Done, Blocked). `docs/factory/status.md` only holds the phase, gates and open questions. The Team Lead works only on the issues you name.
- **Infrastructure has its own gate.** DevOps runs the IaC plan and reviews it, the Architect and FinOps review it, and only after all three approve and you approve the report does DevOps apply.
- **Nothing irreversible without you.** No push, merge to main, deploy, infrastructure apply, paid resource or data deletion happens without your explicit approval of that specific action. A hook asks for confirmation on the common ones; see [docs/TRUST.md](docs/TRUST.md) for the limits.
- KPI definitions and formulas: [docs/kpis.md](docs/kpis.md).
- Where ideas came from: [docs/provenance.md](docs/provenance.md). Backlog: [docs/improvement-backlog.md](docs/improvement-backlog.md).

</details>

## Commands

<details>
<summary>Status, review, resume and the other slash commands</summary>

In the project you want the team to work on:

| Command | What happens |
|---|---|
| `team lead, <request>` | Say it in any message. Your session becomes the Team Lead (same as `build`). A bare "team lead" gives the status summary |
| `/software-factory:status` | The one you'll use most. Shows the Team table now: who is running, blocked, done, and what is next. Read-only. The Team Lead posts it on a row change or a gate (event-driven by default; `Status cadence` in project facts sets an interval or `off`) |
| `/software-factory:review [task \| branch \| path \| all]` | Parallel architecture, security, test and (if relevant) cost review with one consolidated verdict |
| `/software-factory:resume` | After a restart or compaction, reconciles the `## In flight` table before any new dispatch |
| `/software-factory:build <request>` | Your session becomes the Team Lead and runs the full process for a product, feature or fix |
| `/software-factory:factory-init [description]` | Creates the `docs/` scaffold, captures project facts, maps an existing repo and derives coding standards (the Team Lead runs it for you the first time) |
| `/software-factory:session-setup` | Proposes project settings (auto-compact, exact-command allow rules) and writes them after you approve |

You can also run the whole session as the Team Lead: `claude --agent software-factory:team-lead`. Adding `--permission-mode auto` is recommended; the gate hook still asks before irreversible actions.

Or call any specialist directly, for example:

```text
@agent-software-factory:software-architect map this repo and review the payments module
@agent-software-factory:security-engineer threat-model docs/architecture/architecture.md
```

</details>

## Updating

<details>
<summary>Check your version and update</summary>

**Which version am I running?** At the start of every session (terminal or the VS Code extension) a hook shows `Software Factory v<version>`, says whether it is the latest, and gives the update command when a newer version is published on GitHub `main` (checked at most every 6 hours). The Team Lead also starts its first status with the version. In a terminal, `claude plugin list` shows it too.

**Update** when the session start says a newer version is available. Either ask Claude in the chat to "update the software factory" (approve the command it runs), or paste this one line into the VS Code terminal (Terminal > New Terminal):

```bash
claude plugin marketplace update software-factory-marketplace && claude plugin update software-factory@software-factory-marketplace --scope user
```

If it prints "The current directory no longer exists", the terminal is in a deleted folder (for example a removed worktree). Run `cd ~` and repeat the command.

Then run Developer: Reload Window (Cmd+Shift+P) or restart Claude Code, and start a new chat. A chat that is already open keeps the old instructions.

</details>

## Customize

<details>
<summary>Override an agent, frontend testing, the marketplace</summary>

- **Override one agent for one project**: copy its file to that project's `.claude/agents/` and edit it. A project-level agent with the same `name` takes priority over the plugin's.
- **Frontend testing**: the Test Automation Engineer uses the bundled `frontend-testing` skill for web UI work: page analysis, canonical tests, accessible selectors, network mocking, real-backend critical journeys, trace-based diagnosis and targeted stability runs.

**About "marketplace".** This repo is its own plugin marketplace (`software-factory-marketplace`, defined in `.claude-plugin/marketplace.json`). It is not listed in the official Claude Code marketplace; the install line registers this repo directly.

</details>

## License

Released under the [GNU AGPL-3.0](LICENSE): free to use, change and share, including at work. If you distribute a modified version or run it as a service for others, you must publish your source under the same license. The code the agents write in your own project is yours; the license covers the factory itself.
