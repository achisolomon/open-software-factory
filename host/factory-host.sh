#!/bin/bash
# Factory host containers, one per GitHub owner (one token each), one Remote Control per repo inside.
#   factory-host.sh build <name> [tools]     build image factory-host:<name>; tools: "java php playwright terraform"
#   factory-host.sh setup <name>             one-time shell: sign-ins and clones (firewall on, interactive)
#   factory-host.sh up <name>                start it (restarts with Docker); env MEMORY, CPUS, CAPACITY, EXTRA_DOMAINS
#   factory-host.sh down|logs|status <name>
#   factory-host.sh import-state <name> <tgz> copy a laptop ~/.software-factory export into the container (KPI history)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
cmd="${1:-}"; name="${2:-}"

need_name() { [[ "$name" =~ ^[a-z0-9-]+$ ]] || { echo "name: lowercase letters, digits, dashes" >&2; exit 2; }; }
image() { echo "factory-host:$name"; }
CAPS=(--cap-drop ALL --cap-add NET_ADMIN --cap-add NET_RAW --cap-add SETUID --cap-add SETGID
      --security-opt no-new-privileges)

case "$cmd" in
  build) need_name; docker build --build-arg TOOLS="${3:-}" -t "$(image)" "$HERE" ;;
  setup)
    need_name
    docker volume create "factory-$name" >/dev/null
    cat <<'EOF'
Inside the shell, run these yourself, one line at a time, then type exit:
  gh auth login                  # GitHub.com, HTTPS, "Paste an authentication token", paste the fine-grained token
  gh auth setup-git
  git config --global user.name "<your name>"
  git config --global user.email "<your GitHub noreply email>"
  mkdir -p repos
  git clone https://github.com/<owner>/<repo>.git repos/<repo>      # once per repo
  claude                         # sign in with your Claude account, accept the trust prompt, /exit
  claude plugin marketplace add achisolomon/open-software-factory
  claude plugin install software-factory@software-factory-marketplace --scope user
  claude --permission-mode bypassPermissions   # in each repo folder: accept the warning and trust prompt, /exit
  python3 ~/.claude/plugins/cache/software-factory-marketplace/software-factory/*/scripts/retro-schedule install
EOF
    docker run --rm -it "${CAPS[@]}" -e EXTRA_DOMAINS="${EXTRA_DOMAINS:-}" -v "factory-$name:/home/node" "$(image)" shell ;;
  up)
    need_name
    docker run -d -t --name "factory-$name" --restart unless-stopped \
      "${CAPS[@]}" --pids-limit 2048 --memory "${MEMORY:-2500m}" --cpus "${CPUS:-3}" \
      -e FACTORY_NAME="$name" -e CAPACITY="${CAPACITY:-1}" -e REPOS="${REPOS:-}" -e SESSION_PREFIX="${SESSION_PREFIX:-factory}" -e EXTRA_DOMAINS="${EXTRA_DOMAINS:-}" \
      -e DISABLE_AUTOUPDATER=1 -e DISABLE_TELEMETRY=1 -e DISABLE_ERROR_REPORTING=1 \
      -v "factory-$name:/home/node" "$(image)"
    echo "started factory-$name; open claude.ai/code (web, desktop or phone) and pick a \"factory <repo>\" environment" ;;
  down) need_name; docker rm -f "factory-$name" ;;
  logs) need_name; docker logs -f "factory-$name" ;;
  status) need_name; docker ps --filter "name=factory-$name"; docker exec -u node "factory-$name" gh auth status || true ;;
  import-state)
    need_name; tgz="${3:?path to the .tgz made on the laptop}"
    # Only plain files and folders under .software-factory/: no absolute paths, no "..", no links or devices.
    bad="$(tar -tvzf "$tgz" | awk '$1 !~ /^[-d]/ {print "type: " $NF} $NF !~ /^\.software-factory(\/|$)/ || $NF ~ /(^|\/)\.\.(\/|$)/ {print "path: " $NF}' | head -5)"
    [ -z "$bad" ] || { echo "import-state: refusing archive:" >&2; echo "$bad" >&2; exit 1; }
    docker run --rm -i -u node -v "factory-$name:/home/node" --entrypoint tar "$(image)" \
      -xzf - --no-same-owner --no-same-permissions -C /home/node .software-factory < "$tgz" ;;
  *) sed -n '2,8p' "$0"; exit 2 ;;
esac
