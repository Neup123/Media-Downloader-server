#!/bin/sh
set -eu
counter() {
  iptables -w -nvxL DOWNLOADER_EGRESS | awk '$3=="REJECT" && $9=="127.0.0.0/8" {print $1}'
}
iptables -w -C OUTPUT -j DOWNLOADER_EGRESS
iptables -w -C DOWNLOADER_EGRESS -d 127.0.0.0/8 -j REJECT
before=$(counter)
test -n "$before"
wget -q -T 3 -O /dev/null http://127.0.0.1:8080/healthz
if wget -q -T 3 -O /dev/null http://127.0.0.2/; then
  echo "Unexpected loopback reachability" >&2
  exit 1
fi
after=$(counter)
test "$after" -gt "$before"
echo "QA_IPV4_LOOPBACK_REJECT_COUNTER_PASS before=$before after=$after"

# Test an owned IPv6 documentation address on loopback; never contact an external host.
ip -6 addr add 2001:db8::72/128 dev lo
# BusyBox ip lacks nodad; allow duplicate-address detection to settle.
sleep 2
trap 'ip -6 addr del 2001:db8::72/128 dev lo' EXIT
v6counter() {
  ip6tables -w -nvxL DOWNLOADER_EGRESS | awk '$3=="REJECT" && $9=="2001:db8::/32" {print $1}'
}
before=$(v6counter)
test -n "$before"
if wget -q -T 3 -O /dev/null 'http://[2001:db8::72]/'; then
  echo "Unexpected IPv6 documentation-address reachability" >&2
  exit 1
fi
after=$(v6counter)
test "$after" -gt "$before"
echo "QA_IPV6_DOCUMENTATION_REJECT_COUNTER_PASS before=$before after=$after"
