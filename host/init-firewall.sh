#!/bin/bash
# Outbound allowlist: Anthropic, claude.ai, GitHub, npm, PyPI, plus EXTRA_DOMAINS. Everything else is dropped.
# DNS: a local dnsmasq answers only the allowlisted names (others get REFUSED) and adds their addresses to the ipset;
# only dnsmasq may reach the upstream resolver. Run as root at container start.
# `refresh` rebuilds the address set (CDN addresses rotate) and swaps it in, so stale addresses go away.
# Residual risk: allowlisted names sit on shared CDN addresses, and GitHub itself can carry data out. See README.
set -euo pipefail

DOMAINS="anthropic.com claude.ai claude.com npmjs.org pypi.org pythonhosted.org
github.com githubusercontent.com ${EXTRA_DOMAINS:-}"
META=/var/cache/gh-meta.json
UPSTREAM_FILE=/var/cache/upstream-dns

for d in $DOMAINS; do
  [[ "$d" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]] || { echo "firewall: bad domain '$d' in EXTRA_DOMAINS" >&2; exit 1; }
done

fill() {  # fill ipset $1 with GitHub's published ranges and the current addresses of every allowlisted name
  jq -r '(.web + .api + .git)[]' "$META" | grep -v ':' | while read -r cidr; do ipset add -exist "$1" "$cidr"; done
  for d in $DOMAINS; do
    for n in "$d" "www.$d" "api.$d" "registry.$d"; do  # names are validated above, so no option can sneak in
      for ip in $(dig +short A "$n" @127.0.0.1 | grep -E '^[0-9.]+$' || true); do ipset add -exist "$1" "$ip"; done
    done
  done
}

if [ "${1:-}" = "refresh" ]; then
  ipset create allowed-new hash:net -exist
  ipset flush allowed-new
  fill allowed-new
  ipset swap allowed-new allowed
  ipset destroy allowed-new
  exit 0
fi

# Drop first, then open what is needed, so there is no moment with open egress.
iptables -P OUTPUT DROP; iptables -F OUTPUT
ip6tables -P OUTPUT DROP; ip6tables -F OUTPUT
ip6tables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -o lo -j ACCEPT
iptables -A OUTPUT -m state --state ESTABLISHED,RELATED -j ACCEPT

# Upstream resolvers come from Docker's resolv.conf; only dnsmasq (running as root) may query them.
[ -s "$UPSTREAM_FILE" ] || awk '/^nameserver/{print $2}' /etc/resolv.conf | grep -E '^[0-9.]+$' | grep -v '^127\.' > "$UPSTREAM_FILE"
[ -s "$UPSTREAM_FILE" ] || { echo "firewall: no upstream DNS server in /etc/resolv.conf" >&2; exit 1; }
owner_ok=1
for ns in $(cat "$UPSTREAM_FILE"); do
  for proto in udp tcp; do
    iptables -A OUTPUT -d "$ns" -p "$proto" --dport 53 -m owner --uid-owner 0 -j ACCEPT 2>/dev/null || owner_ok=0
  done
done
if [ "$owner_ok" = 0 ]; then
  echo "firewall: kernel has no owner match; DNS to the upstream resolver is open to every process" >&2
  for ns in $(cat "$UPSTREAM_FILE"); do
    iptables -A OUTPUT -d "$ns" -p udp --dport 53 -j ACCEPT
    iptables -A OUTPUT -d "$ns" -p tcp --dport 53 -j ACCEPT
  done
fi

ipset destroy allowed 2>/dev/null || true
ipset create allowed hash:net
iptables -A OUTPUT -m set --match-set allowed dst -j ACCEPT

conf=/etc/dnsmasq.d/factory.conf
{
  echo "no-resolv"; echo "listen-address=127.0.0.1"; echo "bind-interfaces"; echo "user=root"
  for d in $DOMAINS; do
    for ns in $(cat "$UPSTREAM_FILE"); do echo "server=/$d/$ns"; done
    echo "ipset=/$d/allowed"
  done
} > "$conf"
pkill -x dnsmasq 2>/dev/null || true
dnsmasq --conf-file="$conf"
echo "nameserver 127.0.0.1" > /etc/resolv.conf

# dnsmasq adds each answer to the set, so this lookup of api.github.com opens it before the set is filled.
# GitHub publishes its ranges (web, api, git cover clone, push and gh). Cached in case of the API rate limit.
curl -fsS --max-time 10 https://api.github.com/meta -o "$META.new" 2>/dev/null && mv "$META.new" "$META" || true
[ -s "$META" ] || { echo "firewall: no GitHub ranges (api.github.com/meta unreachable, no cache)" >&2; exit 1; }
fill allowed

if curl -fsS --max-time 5 https://example.com >/dev/null 2>&1; then echo "firewall: example.com reachable" >&2; exit 1; fi
if [ -n "$(dig +short A example.com @127.0.0.1 2>/dev/null)" ]; then echo "firewall: DNS answers example.com" >&2; exit 1; fi
curl -fsSI --max-time 5 https://github.com >/dev/null || { echo "firewall: GitHub blocked" >&2; exit 1; }
curl -sS -o /dev/null --max-time 5 https://api.anthropic.com || { echo "firewall: Anthropic blocked" >&2; exit 1; }
echo "firewall: on"
