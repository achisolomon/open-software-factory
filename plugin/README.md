# Software Factory plugin

A team of AI agents for Claude Code that builds software end to end: a Team Lead orchestrates a Triage Classifier, Product Manager, Project Manager, Software Architect, Developer, Test Automation, Exploratory QA, DevOps, FinOps, Security, UX/UI Designer and Performance Engineer, with a shared handoff contract and approval gates.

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
- **Fewer prompts with `Approvals: prod-only`.** It allows only a `gh pr merge` that the hook proves targets a non-prod branch. A terraform or tofu apply always asks, and so does anything the hook cannot prove. If your own ask rule still prompts on that merge, remove `Bash(gh pr merge *)` and any other ask rule that matches `gh pr merge` from `permissions.ask` in your `settings.json`. Keep your ask rules for terraform and tofu apply. The plugin never edits your settings.

License: AGPL-3.0-only (see `LICENSE`).
