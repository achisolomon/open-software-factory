# Software Factory plugin

A team of AI agents for Claude Code that builds software end to end: a Team Lead orchestrates a Triage Classifier, Product Manager, Project Manager, Software Architect, Developer, Test Automation, Exploratory QA, DevOps, FinOps, Security, UX/UI Designer, Performance Engineer and SRE Engineer, with a shared handoff contract and approval gates.

Install:

```bash
claude plugin marketplace add achisolomon/open-software-factory && claude plugin install software-factory@software-factory-marketplace --scope user
```

This folder is the plugin itself: `agents/`, `skills/`, `hooks/`, `reference/` and `scripts/review-route`. Docs, evals and tests live in the repository root.

- Website: https://opensoftwarefactory.ai/
- Setup, usage and the full team: https://github.com/achisolomon/open-software-factory#readme
- What each hook does and why: https://github.com/achisolomon/open-software-factory/blob/main/docs/TRUST.md
- Release notes: https://github.com/achisolomon/open-software-factory/blob/main/CHANGELOG.md

## Setup notes

- **If the sandbox blocks the retro state folder**, add the state folder (`~/.software-factory`) to `sandbox.filesystem.allowWrite` in `~/.claude/settings.json`, then run it again. The plugin never edits your settings.
- **Fewer prompts with `Approvals: prod-only` (the default; `Approvals: all` is the opt-out).** Promotion to prod, prod applies and prod deploys still ask. It allows a `gh pr merge` that the hook proves targets a non-prod branch, and a `terraform` or `tofu` apply that it proves sits in a non-prod `dir:` folder. A workspace, `destroy`, `-target`, a symlinked folder and anything the hook cannot prove still ask. If your own ask rule still prompts on that merge or apply, remove `Bash(gh pr merge *)` and the `terraform` and `tofu` apply entries from `permissions.ask` in your `settings.json`; keep your ask rules for `terraform destroy`, `gh release`, `git push --force*` and your prod promote command. The plugin never edits your settings. By using it you accept these known limits: a pull request's base branch can be changed in the second between the hook's check and the merge, unless the Prod branches require an approving review; the hook cannot see shell aliases, or edits to `.git/config` made through file edits; the plugin's state folder (including its overlay) stays writable by the session; and an agent that edits both local copies of the project facts can remove the facts' `cmd:` asks. Some unusual command shapes (for example xargs chained with another wrapper) may still get no ask from the gate; they are tracked as known gaps.

## Container host

When a session runs inside the factory's Docker container, the hooks switch to container mode. Two things must both be true: the environment variable `SOFTWARE_FACTORY_HOST` is `container`, and the file `/.dockerenv` exists, so setting the variable on a laptop changes nothing. In container mode the gate stops asking about commands it cannot parse, shells fed from a pipe, and local destructive actions, because the container's own volume is recoverable. It still asks for production commands, irreversible or external actions and changes to where git or gh send requests, and every deny stays a deny. The shell-shape hook, which only exists to keep commands matchable by permission rules, stays silent there.

License: AGPL-3.0-only (see `LICENSE`).
