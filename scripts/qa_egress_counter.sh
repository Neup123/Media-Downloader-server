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
