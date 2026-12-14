#!/bin/bash
# Runs as root: sets the firewall and the host marker, then starts one `claude remote-control` per repo as `node`,
# with no capabilities.
# `shell`: setup shell for sign-ins and clones, firewall on, no host mode (so the plugin gate still asks there).
# Repos are the folders under /home/node/repos; REPOS (space-separated folder names) limits the set.
# If any Remote Control exits, the container exits, and Docker's restart policy starts it again.
set -euo pipefail
NODE_ENV=(HOME=/home/node USER=node PATH="$PATH")
for v in PLAYWRIGHT_BROWSERS_PATH LANG TERM DISABLE_AUTOUPDATER DISABLE_TELEMETRY DISABLE_ERROR_REPORTING; do
  if [ -n "${!v:-}" ]; then NODE_ENV+=("$v=${!v}"); fi
done
AS_NODE=(setpriv --reuid=node --regid=node --init-groups --inh-caps=-all --bounding-set=-all env -i "${NODE_ENV[@]}")

if [ "${FIREWALL:-on}" != "off" ]; then /usr/local/bin/init-firewall.sh; fi
if [ "${1:-}" = "shell" ]; then cd /home/node; exec "${AS_NODE[@]}" bash; fi

if [ "${FIREWALL:-on}" != "off" ]; then
  ( while sleep 300; do /usr/local/bin/init-firewall.sh refresh || echo "firewall: refresh failed" >&2; done ) &
fi
# The plugin's container mode needs this root-owned, read-only marker as well as the env var (host_mode.py).
install -o root -g root -m 0444 /dev/null /run/factory-host-container

repos="${REPOS:-}"
if [ -z "$repos" ]; then repos="$(ls -1 /home/node/repos 2>/dev/null | tr '\n' ' ')"; fi
started=0
for r in $repos; do
  [ -d "/home/node/repos/$r/.git" ] || { echo "skip $r: not a git clone" >&2; continue; }
  ( cd "/home/node/repos/$r" && exec "${AS_NODE[@]}" SOFTWARE_FACTORY_HOST=container claude remote-control \
      --spawn worktree --capacity "${CAPACITY:-1}" --permission-mode bypassPermissions --name "${SESSION_PREFIX:-factory} $r" ) &
  echo "remote-control: ${SESSION_PREFIX:-factory} $r"
  started=$((started + 1))
done
[ "$started" -gt 0 ] || { echo "no git clones in /home/node/repos; run setup first" >&2; exit 1; }
wait -n
echo "a Remote Control exited; the container stops so Docker restarts it" >&2
exit 1
