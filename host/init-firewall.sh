#!/bin/bash
# Outbound allowlist: Anthropic, claude.ai, GitHub, npm, pypi. Everything else is dropped.
# Run as root at container start. `refresh` only re-resolves the domains (CDN addresses rotate).
set -euo pipefail

DOMAINS="api.anthropic.com claude.ai console.anthropic.com platform.claude.com
registry.npmjs.org pypi.org files.pythonhosted.org
objects.githubusercontent.com raw.githubusercontent.com codeload.github.com ${EXTRA_DOMAINS:-}"
META=/var/cache/gh-meta.json

resolve() {
  for d in $DOMAINS; do
    for _ in 1 2 3; do
      for ip in $(dig +short A "$d" | grep -E '^[0-9.]+$' || true); do ipset add -exist allowed "$ip"; done
    done
  done
}

if [ "${1:-}" = "refresh" ]; then resolve; exit 0; fi

iptables -F OUTPUT
ipset destroy allowed 2>/dev/null || true
ipset create allowed hash:net

# GitHub publishes its ranges (web, api, git cover clone, push and gh). Cached in case of the API rate limit.
curl -fsS --max-time 10 https://api.github.com/meta -o "$META.new" && mv "$META.new" "$META" || true
jq -r '(.web + .api + .git)[]' "$META" | grep -v ':' | while read -r cidr; do ipset add -exist allowed "$cidr"; done
resolve

iptables -A OUTPUT -o lo -j ACCEPT
for ns in $(awk '/^nameserver/{print $2}' /etc/resolv.conf | grep -E '^[0-9.]+$' || true); do
  iptables -A OUTPUT -d "$ns" -p udp --dport 53 -j ACCEPT
  iptables -A OUTPUT -d "$ns" -p tcp --dport 53 -j ACCEPT
done
iptables -A OUTPUT -m state --state ESTABLISHED,RELATED -j ACCEPT
iptables -A OUTPUT -m set --match-set allowed dst -j ACCEPT
iptables -P OUTPUT DROP
# Fails closed: if ip6tables does not work here, the container does not start.
ip6tables -F OUTPUT
ip6tables -A OUTPUT -o lo -j ACCEPT
ip6tables -P OUTPUT DROP

if curl -fsS --max-time 5 https://example.com >/dev/null 2>&1; then echo "firewall: example.com reachable" >&2; exit 1; fi
curl -fsSI --max-time 5 https://github.com >/dev/null || { echo "firewall: GitHub blocked" >&2; exit 1; }
echo "firewall: on"
