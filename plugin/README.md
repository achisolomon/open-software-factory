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
- **No prompts with `Approvals: no-wait` (opt-in).** For sessions nobody watches. The gate never asks: routine and non-prod work goes, a form it cannot check is denied with a simpler one, work that is not pushed is protected, and a production step waits in the owner inbox while the session carries on. Only you approve production. Use it only where the session's credentials cannot reach production by another way; see [what the hooks do and do not do](https://github.com/achisolomon/open-software-factory/blob/main/docs/TRUST.md).

## Container host

When a session runs inside the factory's Docker container, the hooks switch to container mode. Two things must both be true: the environment variable `SOFTWARE_FACTORY_HOST` is `container`, and the marker file `/run/factory-host-container` is a regular file (not a symlink) owned by root that group and others cannot write. The container entrypoint creates it with mode 0444. A repository's `.claude/settings.json` can set the variable, but it cannot create that file, so setting the variable on a laptop or in a repo changes nothing.

In container mode the gate stops asking only about a command it cannot fully parse, and only when the raw text holds none of the risky words (`push`, `reset`, `clean`, `delete`, `deploy`, `apply`, `destroy`, `publish`, `merge`, `rm`, `terraform`, `gcloud`, `kubectl`, `firebase`, `aws`, `az`, `curl`, `wget`, `ssh`, `scp`, `eval`). `gh` is not on that list, because in the container it runs on a token scoped to the factory repos, so a compound command such as a status poll around `gh run view` no longer asks. An unparsed `gh` command still asks when it holds a write method (`post`, `put`, `patch`, `delete`), a method or subcommand built at run time, or a subcommand beyond pull request and issue work (`secret`, `auth`, `repo`, `release`, `ruleset`, `ssh-key`, `gpg-key`, `extension`, `alias`, `config`, `codespace`, `attestation`, `cache delete`, `variable set` or `delete`, `workflow enable` or `disable`). It still asks for:

- production targets
- external or irreversible actions
- changes to where git or gh send requests (remote config)
- local destructive actions (`rm -rf`, `git reset --hard`, `git clean`, `git stash drop`), because the container volume holds the only copy of sign-ins and unpushed work
- shells fed from a pipe
- unparsed commands that contain a risky word

Every deny stays a deny. The shell-shape hook, which only exists to keep commands matchable by permission rules, stays silent there.

Residual risks in container mode:

- The firewall allows IP addresses that shared CDNs also serve, and DNS to the allowed resolver only. Another site on the same CDN is reachable.
- GitHub can be an exfiltration channel with the scoped token. Keep the token's scope and lifetime small.
- Branch protection must be enforced for administrators too (leave "Do not allow bypassing the above settings" on), or the token can push to protected branches.
- Keep production secrets in GitHub Environments with required reviewers, never in the container.

License: AGPL-3.0-only (see `LICENSE`).
