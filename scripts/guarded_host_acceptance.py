#!/usr/bin/env python3
"""Read-only negative egress acceptance against an ALREADY RUNNING guarded core.

Run on the Docker host (including WSL) after starting compose.egress.yaml.
No credentials, download URLs or app passwords are printed. The script
connects only to localhost and reserved/blocked addresses; it performs no
state-changing core API requests, and never starts or stops containers.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


class AcceptanceError(RuntimeError):
    pass


def reject_packets(table: str, cidr: str) -> int:
    """Extract the actual IPv4 REJECT rule packet counter from iptables -nvxL."""
    matches = []
    for line in table.splitlines():
        columns = line.split()
        # Only the unrestricted destination rule is evidence for this policy.
        # A protocol-, interface- or source-specific rule is not equivalent.
        if len(columns) >= 9 and columns[2:9] == [
            "REJECT", "all", "--", "*", "*", "0.0.0.0/0", cidr,
        ] and columns[9:] in ([], ["reject-with", "icmp-port-unreachable"]):
            if not columns[0].isascii() or not columns[0].isdecimal():
                raise AcceptanceError("Malformed IPv4 REJECT packet counter")
            matches.append(int(columns[0]))
    if len(matches) != 1:
        raise AcceptanceError("Missing or ambiguous REJECT counter for required destination policy")
    return matches[0]


def ipv6_reject_packets(table: str, destination: str, *, inverted: bool = False) -> int:
    """Read the exact rule's packet count from ip6tables-save -c output."""
    matches = []
    for line in table.splitlines():
        columns = line.split()
        rule = ["-A", "DOWNLOADER_EGRESS"] + (["!"] if inverted else []) + [
            "-d", destination, "-j", "REJECT",
        ]
        # iptables-save may append the default reject type.
        tail = columns[1:]
        if tail[:len(rule)] == rule and (
            len(tail) == len(rule) or
            tail[len(rule):] == ["--reject-with", "icmp6-port-unreachable"]
        ):
            counter = columns[0]
            match = re.fullmatch(r"\[([0-9]+):([0-9]+)\]", counter)
            if not match:
                raise AcceptanceError("Malformed IPv6 REJECT packet counter")
            matches.append(int(match.group(1)))
    if len(matches) != 1:
        raise AcceptanceError("Missing or ambiguous IPv6 REJECT counter")
    return matches[0]


def verify_ipv6(compose: list[str]) -> dict[str, str]:
    """Distinguish observed firewall rejection from unproven socket failure."""
    command = ["exec", "-T", "egress-guard", "ip6tables-save", "-c", "-t", "filter"]
    results = {}
    for address, destination, inverted in (
        ("::1", "2000::/3", True),
        ("fc00::1", "2000::/3", True),
        ("fe80::1", "2000::/3", True),
        ("2001:db8::1", "2001:db8::/32", False),
    ):
        before = ipv6_reject_packets(require_ok(compose, command, "IPv6 counters"),
                                     destination, inverted=inverted)
        denied = run_on_host(compose, [
            "exec", "-T", "downloader-server", "curl",
            "--noproxy", "*", "--silent", "--output", "/dev/null",
            "--connect-timeout", "2", "--max-time", "4", f"http://[{address + '%25lo' if address.startswith('fe80:') else address}]/",
        ])
        if denied.returncode == 0:
            raise AcceptanceError("Forbidden IPv6 address was reachable")
        after = ipv6_reject_packets(require_ok(compose, command, "IPv6 counters"),
                                    destination, inverted=inverted)
        results[address] = ("blocked_by_ipv6_reject_counter" if after > before
                            else "connection_failed_without_counter_evidence")
    return results


def run_on_host(compose: list[str], args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        compose + args, capture_output=True, text=True, check=False,
        timeout=30,
    )


def require_ok(compose: list[str], args: list[str], label: str) -> str:
    result = run_on_host(compose, args)
    if result.returncode:
        # Do not echo commands or stderr, which may contain host details.
        raise AcceptanceError(f"{label}: failed (see local Docker logs)")
    return result.stdout.strip()


# Read kernel process credentials inside the default downloader exec context,
# not the privileged guard. The image's fixed downloader UID/GID is 10001.
PRIVILEGE_PROBE = r"""
import os

if (os.getuid(), os.geteuid(), os.getgid(), os.getegid()) != (10001,) * 4:
    raise RuntimeError("Unexpected downloader UID/GID")
with open("/proc/self/status", encoding="ascii") as status:
    fields = dict(line.split(":", 1) for line in status if ":" in line)
for field in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"):
    if int(fields[field].strip(), 16) != 0:
        raise RuntimeError("Unexpected downloader capability")
if fields["NoNewPrivs"].strip() != "1":
    raise RuntimeError("Missing no-new-privileges")
print("Guarded downloader privilege boundary: PASS", flush=True)
"""


def verify_downloader_privilege(compose: list[str]) -> None:
    result = require_ok(compose, [
        "exec", "-T", "downloader-server", "python", "-c", PRIVILEGE_PROBE,
    ], "Downloader privilege boundary")
    if result != "Guarded downloader privilege boundary: PASS":
        raise AcceptanceError("Downloader privilege proof missing")


# Execute inside the unprivileged downloader namespace, not on the host or
# guard. Only query Docker's embedded resolver for the existing Compose alias.
# No DNS server, dependency or public lookup is introduced.
DNS_PROBE = r"""
import socket
import struct

resolver = ("127.0.0.11", 53)
query_id = 0x37A1
name = b"\x0cegress-guard\x00"
question = name + struct.pack("!2H", 1, 1)
query = struct.pack("!6H", query_id, 0x0100, 1, 0, 0, 0) + question

def validate(response):
    if len(response) < 12 + len(question):
        raise RuntimeError("DNS response truncated")
    identifier, flags, questions, answer_count, _, _ = struct.unpack("!6H", response[:12])
    if (identifier != query_id or not flags & 0x8000 or flags & 0x0200
            or flags & 0x000F or questions != 1 or answer_count < 1
            or response[12:12 + len(question)] != question):
        raise RuntimeError("Docker service alias DNS response invalid")

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.settimeout(5)
    sock.connect(resolver)
    sock.send(query)
    validate(sock.recv(4096))
print("Guarded embedded DNS UDP: PASS", flush=True)

with socket.create_connection(resolver, timeout=5) as sock:
    sock.sendall(struct.pack("!H", len(query)) + query)
    with sock.makefile("rb") as response:
        length = response.read(2)
        if len(length) != 2:
            raise RuntimeError("TCP DNS length missing")
        expected = struct.unpack("!H", length)[0]
        if expected > 4096:
            raise RuntimeError("TCP DNS response too large")
        payload = response.read(expected)
        if len(payload) != expected:
            raise RuntimeError("TCP DNS response truncated")
        validate(payload)
print("Guarded embedded DNS TCP: PASS", flush=True)
"""


def verify_embedded_dns(compose: list[str]) -> None:
    result = require_ok(compose, [
        "exec", "-T", "downloader-server", "python", "-c", DNS_PROBE,
    ], "Embedded Docker DNS over UDP and TCP")
    if result.splitlines() != [
        "Guarded embedded DNS UDP: PASS", "Guarded embedded DNS TCP: PASS",
    ]:
        raise AcceptanceError("Embedded Docker DNS proof missing transport result")


def reject_probe(compose: list[str], target: str, *, redirect: bool = False) -> None:
    curl = [
        "exec", "-T", "downloader-server", "curl",
        "--noproxy", "*", "--silent", "--output", "/dev/null",
        "--connect-timeout", "2", "--max-time", "5",
    ]
    if redirect:
        curl += [
            "--location", "--header", f"Host: {target}",
            "http://127.0.0.1:8080/healthz/",
        ]
    else:
        curl += [
            "--resolve", f"probe.invalid:80:{target}",
            "http://probe.invalid/",
        ]
    result = run_on_host(compose, curl)
    if result.returncode == 0:
        raise AcceptanceError("A forbidden network destination was reachable")


def verify(compose: list[str]) -> dict[str, object]:
    require_ok(compose, ["exec", "-T", "egress-guard", "iptables",
                         "-w", "-C", "OUTPUT", "-j", "DOWNLOADER_EGRESS"],
               "IPv4 kernel chain")
    require_ok(compose, ["exec", "-T", "egress-guard", "ip6tables",
                         "-w", "-C", "OUTPUT", "-j", "DOWNLOADER_EGRESS"],
               "IPv6 kernel chain")
    require_ok(compose, ["exec", "-T", "egress-guard", "ip6tables",
                         "-w", "-C", "DOWNLOADER_EGRESS", "!", "-d", "2000::/3",
                         "-j", "REJECT"], "IPv6 non-global destination rule")
    require_ok(compose, [
        "exec", "-T", "downloader-server", "curl",
        "--fail", "--silent", "--noproxy", "*",
        "http://127.0.0.1:8080/healthz",
    ], "Core health inside guarded namespace")

    verify_downloader_privilege(compose)
    verify_embedded_dns(compose)

    table_command = [
        "exec", "-T", "egress-guard", "iptables",
        "-w", "-n", "-v", "-x", "-L", "DOWNLOADER_EGRESS",
    ]
    before = require_ok(compose, table_command, "IPv4 rule counters")
    metadata_before = reject_packets(before, "169.254.0.0/16")
    loopback_before = reject_packets(before, "127.0.0.0/8")

    reject_probe(compose, "169.254.169.254")
    reject_probe(compose, "127.0.0.2")
    after = require_ok(compose, table_command, "IPv4 rule counters")
    if reject_packets(after, "169.254.0.0/16") <= metadata_before:
        raise AcceptanceError("Metadata probe did not hit the kernel REJECT rule")
    if reject_packets(after, "127.0.0.0/8") <= loopback_before:
        raise AcceptanceError("Loopback probe did not hit the kernel REJECT rule")

    # Prove every RFC1918 policy is enforced by the same kernel namespace.
    # A failed DNS/socket request without a matching firewall counter is NOT
    # sufficient: that could be only an unreachable route or DNS failure.
    private_before = {
        cidr: reject_packets(after, cidr)
        for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    }
    reject_probe(compose, "10.0.0.1")
    reject_probe(compose, "172.16.0.1")
    reject_probe(compose, "192.168.0.1")
    private_after = require_ok(compose, table_command, "Private IPv4 rule counters")
    for cidr, count in private_before.items():
        if reject_packets(private_after, cidr) <= count:
            raise AcceptanceError("Private IPv4 probe did not hit the kernel REJECT policy")

    # Benchmark and carrier-grade NAT space must also hit the kernel rules.
    extra_targets = {"198.18.0.0/15": "198.18.0.1", "100.64.0.0/10": "100.64.0.1"}
    extra_before = {cidr: reject_packets(private_after, cidr) for cidr in extra_targets}
    for target in extra_targets.values():
        reject_probe(compose, target)
    extra_after = require_ok(compose, table_command, "Special-use IPv4 rule counters")
    for cidr, count in extra_before.items():
        if reject_packets(extra_after, cidr) <= count:
            raise AcceptanceError("Special-use IPv4 probe did not hit the kernel REJECT policy")

    # Actual API 307 redirect, then follow it from the downloader namespace.
    target = "169.254.169.254"
    location = require_ok(compose, [
        "exec", "-T", "downloader-server", "curl",
        "--noproxy", "*", "--silent", "--show-error",
        "--output", "/dev/null", "--max-time", "8",
        "--header", f"Host: {target}", "--write-out", "%{redirect_url}",
        "http://127.0.0.1:8080/healthz/",
    ], "Controlled local redirect")
    if location != f"http://{target}/healthz":
        raise AcceptanceError("Controlled redirect was not emitted as expected")
    redirect_before = reject_packets(extra_after, "169.254.0.0/16")
    reject_probe(compose, target, redirect=True)
    redirected = require_ok(compose, table_command, "IPv4 rule counters")
    if reject_packets(redirected, "169.254.0.0/16") <= redirect_before:
        raise AcceptanceError("Redirect did not reach the kernel REJECT policy")

    ipv6_results = verify_ipv6(compose)
    ipv6_complete = all(
        result == "blocked_by_ipv6_reject_counter" for result in ipv6_results.values()
    )

    return {
        "acceptance": "passed" if ipv6_complete else "incomplete",
        "guarded_namespace_health": "passed",
        "downloader_privilege_boundary": "passed",
        "embedded_docker_dns_udp_tcp": "passed",
        "ipv4_and_ipv6_chains": "present",
        "private_dns_override": "blocked_by_ipv4_reject_counter",
        "rfc1918_10_and_192_ranges": "blocked_by_ipv4_reject_counters",
        "rfc1918_172_range": "blocked_by_ipv4_reject_counter",
        "benchmark_and_shared_ipv4": "blocked_by_ipv4_reject_counters",
        "metadata_destination": "blocked_by_ipv4_reject_counter",
        "loopback_destination": "blocked_by_ipv4_reject_counter",
        "actual_http_redirect": "blocked_by_ipv4_reject_counter",
        "ipv6_reserved_probe": ("blocked_by_ipv6_reject_counters" if ipv6_complete
                                else "incomplete_kernel_counter_evidence"),
        "ipv6_probe_details": ipv6_results,
        "production_approved": False,
        "note": "This verifies the current host kernel policy, not end-to-end WebDAV, every public engine, or remote Nextcloud.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compose-file", action="append", default=[],
                        help="Compose files in their original order; repeat to add an overlay")
    parser.add_argument("--env-file", type=Path,
                        help="Optional Compose env file; never printed")
    args = parser.parse_args(argv)
    files = args.compose_file or ["compose.egress.yaml"]
    compose = ["docker", "compose"]
    if args.env_file:
        compose += ["--env-file", str(args.env_file)]
    for file in files:
        compose += ["-f", file]
    try:
        report = verify(compose)
        print(json.dumps(report, sort_keys=True, indent=2))
    except (AcceptanceError, OSError, subprocess.TimeoutExpired) as exc:
        # Only the failure class, never any Docker subprocess stdout/stderr.
        print(json.dumps({
            "production_approved": False, "acceptance": "failed",
            "reason": str(exc) if isinstance(exc, AcceptanceError) else type(exc).__name__,
        }, sort_keys=True), file=sys.stderr)
        return 1
    # A missing route is not proof of kernel enforcement. Keep the detailed
    # JSON for diagnosis, but never let incomplete evidence exit successfully.
    return 0 if report["acceptance"] == "passed" else 2


if __name__ == "__main__":
    raise SystemExit(main())
