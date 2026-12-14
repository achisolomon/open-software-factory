#!/bin/bash
# Runs as root: sets the firewall, then starts one `claude remote-control` per repo as `node`, with no capabilities.
# `shell`: setup shell with the firewall off (sign-ins and clones only; paste nothing untrusted there).
# Repos are the folders under /home/node/repos; REPOS (space-separated folder names) limits the set.
# If any Remote Control exits, the container exits, and Docker's restart policy starts it again.
set -euo pipefail
AS_NODE=(setpriv --reuid=node --regid=node --init-groups --inh-caps=-all --bounding-set=-all
         env HOME=/home/node USER=node PATH="$PATH" PLAYWRIGHT_BROWSERS_PATH="${PLAYWRIGHT_BROWSERS_PATH:-}"
         SOFTWARE_FACTORY_HOST=container)

if [ "${1:-}" = "shell" ]; then cd /home/node; exec "${AS_NODE[@]}" bash; fi

if [ "${FIREWALL:-on}" != "off" ]; then
  /usr/local/bin/init-firewall.sh
  ( while sleep 300; do /usr/local/bin/init-firewall.sh refresh || true; done ) &
fi

repos="${REPOS:-}"
if [ -z "$repos" ]; then repos="$(ls -1 /home/node/repos 2>/dev/null | tr '\n' ' ')"; fi
[ -n "${repos// /}" ] || { echo "no repos in /home/node/repos; run setup first" >&2; exit 1; }

for r in $repos; do
  [ -d "/home/node/repos/$r/.git" ] || { echo "skip $r: not a git clone" >&2; continue; }
  ( cd "/home/node/repos/$r" && exec "${AS_NODE[@]}" claude remote-control --spawn worktree \
      --capacity "${CAPACITY:-2}" --permission-mode bypassPermissions --name "factory $r" ) &
  echo "remote-control: factory $r"
done
wait -n
echo "a Remote Control exited; the container stops so Docker restarts it" >&2
exit 1
