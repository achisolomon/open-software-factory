# Factory host in containers

Run Software Factory sessions on an always-on machine, in containers with approvals off, and steer them from claude.ai/code in a browser, the Claude desktop app or the Claude phone app.

- One container per GitHub owner, because a fine-grained token covers one owner.
- One `claude remote-control` per repo inside it. Each repo shows up as the environment `factory <repo>`, and each new session gets its own worktree.
- A firewall lets out only Anthropic, GitHub, npm and PyPI (plus `EXTRA_DOMAINS`), during setup too. Claude runs as `node` with no capabilities.
- No cloud or production credentials go into a container. Production changes stay in CI.
- The plugin sees `SOFTWARE_FACTORY_HOST=container` and stops asking for non-production actions. Production actions still ask, and that prompt reaches your phone.

## Files

| File | What it does |
|---|---|
| `Dockerfile` | Image with git, gh, Python and Claude Code. `TOOLS` build arg adds `java`, `php`, `playwright`, `terraform`. |
| `entrypoint.sh` | Sets the firewall, then starts one Remote Control per folder in `/home/node/repos`. |
| `init-firewall.sh` | Outbound allowlist and allowlist-only DNS; rebuilds addresses every 5 minutes. Fails closed. |
| `factory-host.sh` | `build`, `setup`, `up`, `down`, `logs`, `status`, `import-state`. |
| `install-colima.sh` | Headless Docker for a Mac with no Docker Desktop and no sudo. |

## Quick start

```
./factory-host.sh build myorg "java playwright"
./factory-host.sh setup myorg        # sign in to gh and Claude, clone repos into ~/repos, install the plugin
MEMORY=3g CPUS=3 CAPACITY=1 ./factory-host.sh up myorg
```

Make the token fine-grained: only the repos the factory works on, with Contents, Issues and Pull requests set to read and write, Actions and Commit statuses set to read, and nothing else. Protect `main` (and `dev`) with "Require a pull request", so the token cannot push to them directly.

## Before you turn approvals off

- **Branch protection must bind you too.** The token acts as you, and a repo admin skips branch protection unless it is enforced for admins. On `main` (and `dev`), tick "Do not allow bypassing the above settings", or use a ruleset with no bypass actors.
- **Keep prod secrets in Environments** with required reviewers. A workflow that deploys on a tag or a branch push runs whatever an agent pushed, with that workflow's secrets. Add a tag ruleset when a tag triggers a deploy.
- **Trust only your own repos** in the setup step. Accepting the trust prompt lets the repo's own `.claude/settings.json` hooks run.

## What stays protected, and what does not

- Still asks inside the container: prod targets from the project facts, irreversible or external actions, changes to git or gh remotes, local destructive commands (`rm -rf`, `git reset --hard`, `git clean`), piped shells, and unparsed commands that name a risky tool. A compound `gh` command for pull request, issue or run work no longer asks, since `gh` there uses a token scoped to the factory repos. The prompt reaches your phone.
- Container mode is on only when `SOFTWARE_FACTORY_HOST=container` is set and the root-owned marker `/run/factory-host-container` exists. The entrypoint creates it, and a repo setting cannot.
- DNS goes through a local dnsmasq that answers only allowlisted names. Only dnsmasq can reach the upstream resolver, if the kernel supports the owner match. The log says when it does not.
- Residual risk: the allowlisted names sit on shared CDN addresses, so another site on the same address is reachable by name in the TLS handshake. GitHub itself can carry data out to another account. A hostname-checking proxy would close the first gap. Nothing closes the second except keeping secrets out of the container.

## Sizing

Each busy session needs about 1 to 1.5 GB with builds and browser tests. An 8 GB machine runs about 3 busy sessions well. All Remote Controls in one container share its `MEMORY`. When one gets killed for memory, the whole container restarts, so keep `CAPACITY` x repos within `MEMORY` / 1.5 GB.

## Laptop

The same kit runs on a laptop (Apple silicon or Intel). Run it there exactly as on a spare machine, with `SESSION_PREFIX` set so the two machines' sessions have different names, for example `SESSION_PREFIX=laptop ./factory-host.sh up personal`. The sessions then show as `laptop <repo>`. Only sessions started inside a container lose the asks; a Claude session you start in a laptop terminal or editor still asks as before.

On the laptop you steer from, set `SOFTWARE_FACTORY_REMOTE_ONLY=1` in the `env` block of `~/.claude/settings.json`. The laptop then refuses factory work and points you to the host. Status, health and retro still run there.
