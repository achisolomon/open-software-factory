# Factory host in containers

Run Software Factory sessions on an always-on machine, in containers with approvals off, and steer them from claude.ai/code in a browser, the Claude desktop app or the Claude phone app.

- One container per GitHub owner, because a fine-grained token covers one owner.
- One `claude remote-control` per repo inside it. Each repo shows up as the environment `factory <repo>`, and each new session gets its own worktree.
- A firewall lets out only Anthropic, GitHub, npm and PyPI (plus `EXTRA_DOMAINS`). Claude runs as `node` with no capabilities.
- No cloud or production credentials go into a container. Production changes stay in CI.
- The plugin sees `SOFTWARE_FACTORY_HOST=container` and stops asking for non-production actions. Production actions still ask, and that prompt reaches your phone.

## Files

| File | What it does |
|---|---|
| `Dockerfile` | Image with git, gh, Python and Claude Code. `TOOLS` build arg adds `java`, `php`, `playwright`, `terraform`. |
| `entrypoint.sh` | Sets the firewall, then starts one Remote Control per folder in `/home/node/repos`. |
| `init-firewall.sh` | Outbound allowlist; refreshes addresses every 5 minutes. Fails closed. |
| `factory-host.sh` | `build`, `setup`, `up`, `down`, `logs`, `status`, `import-state`. |
| `install-colima.sh` | Headless Docker for a Mac with no Docker Desktop and no sudo. |

## Quick start

```
./factory-host.sh build myorg "java playwright"
./factory-host.sh setup myorg        # sign in to gh and Claude, clone repos into ~/repos, install the plugin
MEMORY=3g CPUS=3 CAPACITY=1 ./factory-host.sh up myorg
```

Make the token fine-grained: only the repos the factory works on, with Contents, Issues and Pull requests set to read and write, Actions and Commit statuses set to read, and nothing else. Protect `main` (and `dev`) with "Require a pull request", so the token cannot push to them directly.

## Sizing

Each busy session needs about 1 to 1.5 GB with builds and browser tests. An 8 GB machine runs about 3 busy sessions well.

## Laptop

On the laptop you steer from, set `SOFTWARE_FACTORY_REMOTE_ONLY=1` in the `env` block of `~/.claude/settings.json`. The laptop then refuses factory work and points you to the host. Status, health and retro still run there.
