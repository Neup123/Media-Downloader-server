"""Pure test doubles for the WSL/Linux guarded-host probe."""
import json
import subprocess
from unittest.mock import patch, mock_open

import pytest

from scripts.guarded_host_acceptance import (
    AcceptanceError, reject_packets, reject_probe, verify, verify_ipv6, ipv6_reject_packets, verify_embedded_dns, DNS_PROBE, verify_downloader_privilege, PRIVILEGE_PROBE, main,
)

DNS_OK = "Guarded embedded DNS UDP: PASS\nGuarded embedded DNS TCP: PASS\n"
PRIVILEGE_OK = "Guarded downloader privilege boundary: PASS\n"

TABLE_HEAD = (
    "Chain DOWNLOADER_EGRESS (1 references)\n"
    " pkts bytes target prot opt in out source destination\n"
)


def table(meta=0, loop=0, private10=0, private172=0, private192=0, benchmark=0, shared=0):
    return TABLE_HEAD + (
        f" {meta} {meta*50} REJECT all -- * * 0.0.0.0/0 169.254.0.0/16 reject-with icmp-port-unreachable\n"
        f" {loop} {loop*50} REJECT all -- * * 0.0.0.0/0 127.0.0.0/8 reject-with icmp-port-unreachable\n"
        f" {private10} {private10*50} REJECT all -- * * 0.0.0.0/0 10.0.0.0/8 reject-with icmp-port-unreachable\n"
        f" {private172} {private172*50} REJECT all -- * * 0.0.0.0/0 172.16.0.0/12 reject-with icmp-port-unreachable\n"
        f" {private192} {private192*50} REJECT all -- * * 0.0.0.0/0 192.168.0.0/16 reject-with icmp-port-unreachable\n"
        f" {benchmark} {benchmark*50} REJECT all -- * * 0.0.0.0/0 198.18.0.0/15 reject-with icmp-port-unreachable\n"
        f" {shared} {shared*50} REJECT all -- * * 0.0.0.0/0 100.64.0.0/10 reject-with icmp-port-unreachable\n"
    )


def test_reject_packet_counters_are_matched_by_exact_destination():
    assert reject_packets(table(meta=7), "169.254.0.0/16") == 7
    assert reject_packets(table(loop=3), "127.0.0.0/8") == 3
    assert reject_packets(table(private172=4), "172.16.0.0/12") == 4
    with pytest.raises(AcceptanceError):
        reject_packets(table(), "192.0.2.0/24")


def test_private_probe_must_fail_closed_if_curl_succeeds():
    with patch("scripts.guarded_host_acceptance.run_on_host",
               return_value=subprocess.CompletedProcess([], 0, "")):
        with pytest.raises(AcceptanceError, match="forbidden"):
            reject_probe(["docker", "compose"], "169.254.169.254")


@pytest.mark.parametrize("ipv6_counts,expected", [
    (list(range(8)), "passed"),
    ([0, 1, 1, 1, 1, 2, 2, 3], "incomplete"),
])
def test_full_probe_requires_kernel_counter_confirmation(ipv6_counts, expected):
    tables = iter([table(), table(meta=1, loop=1),
                   table(meta=1, loop=1, private10=1, private172=1, private192=1),
                   table(meta=1, loop=1, private10=1, private172=1, private192=1, benchmark=1, shared=1),
                   table(meta=2, loop=1, private10=1, private172=1, private192=1, benchmark=1, shared=1)])
    seen = []
    ipv6_counts = iter(ipv6_counts)

    def fake_run(compose, args):
        seen.append(args)
        if "ip6tables-save" in args:
            count = next(ipv6_counts)
            return subprocess.CompletedProcess(args, 0, table6(count, count))
        if "python" in args:
            return subprocess.CompletedProcess(args, 0, PRIVILEGE_OK if args[-1] == PRIVILEGE_PROBE else DNS_OK)
        if "-L" in args:
            return subprocess.CompletedProcess(args, 0, next(tables))
        if "--write-out" in args:
            return subprocess.CompletedProcess(args, 0, "http://169.254.169.254/healthz")
        if "curl" in args and "http://127.0.0.1:8080/healthz" not in args:
            return subprocess.CompletedProcess(args, 7, "")
        return subprocess.CompletedProcess(args, 0, "ok")

    with patch("scripts.guarded_host_acceptance.run_on_host", side_effect=fake_run):
        report = verify(["docker", "compose"])
    assert report["embedded_docker_dns_udp_tcp"] == "passed"
    assert report["metadata_destination"] == "blocked_by_ipv4_reject_counter"
    assert report["actual_http_redirect"] == "blocked_by_ipv4_reject_counter"
    assert report["rfc1918_10_and_192_ranges"] == "blocked_by_ipv4_reject_counters"
    assert report["rfc1918_172_range"] == "blocked_by_ipv4_reject_counter"
    assert report["benchmark_and_shared_ipv4"] == "blocked_by_ipv4_reject_counters"
    assert report["acceptance"] == expected
    assert report["downloader_privilege_boundary"] == "passed"
    assert report["ipv6_reserved_probe"] == (
        "blocked_by_ipv6_reject_counters" if expected == "passed"
        else "incomplete_kernel_counter_evidence"
    )
    assert report["production_approved"] is False
    assert any("probe.invalid:80:172.16.0.1" in args for args in seen)
    assert any("--resolve" in args for args in seen)
    assert any("--location" in args for args in seen)
    assert sum("ip6tables" in args for args in seen) >= 2


def test_curl_error_alone_is_not_accepted_without_kernel_packet_count():
    def fake_run(_compose, args):
        if "python" in args:
            return subprocess.CompletedProcess(args, 0, PRIVILEGE_OK if args[-1] == PRIVILEGE_PROBE else DNS_OK)
        if "-L" in args:
            return subprocess.CompletedProcess(args, 0, table())
        if "curl" in args and "http://127.0.0.1:8080/healthz" not in args:
            return subprocess.CompletedProcess(args, 7, "")
        return subprocess.CompletedProcess(args, 0, "ok")

    with patch("scripts.guarded_host_acceptance.run_on_host", side_effect=fake_run):
        with pytest.raises(AcceptanceError, match="did not hit the kernel REJECT"):
            verify(["docker", "compose"])


@pytest.mark.parametrize("counts", [
    dict(private10=0, private172=1, private192=1),
    dict(private10=1, private172=0, private192=1),
    dict(private10=1, private172=1, private192=0),
])
def test_private_ipv4_socket_failure_without_kernel_reject_is_not_a_pass(counts):
    tables = iter([table(), table(meta=1, loop=1), table(meta=1, loop=1, **counts)])

    def fake_run(_compose, args):
        if "python" in args:
            return subprocess.CompletedProcess(args, 0, PRIVILEGE_OK if args[-1] == PRIVILEGE_PROBE else DNS_OK)
        if "-L" in args:
            return subprocess.CompletedProcess(args, 0, next(tables))
        if "curl" in args and "http://127.0.0.1:8080/healthz" not in args:
            return subprocess.CompletedProcess(args, 7, "")
        return subprocess.CompletedProcess(args, 0, "ok")

    with patch("scripts.guarded_host_acceptance.run_on_host", side_effect=fake_run):
        with pytest.raises(AcceptanceError, match="Private IPv4 probe did not hit"):
            verify(["docker", "compose"])


@pytest.mark.parametrize("benchmark,shared", [(0, 1), (1, 0)])
def test_special_use_ipv4_requires_kernel_counter(benchmark, shared):
    private = dict(meta=1, loop=1, private10=1, private172=1, private192=1)
    tables = iter([table(), table(meta=1, loop=1), table(**private),
                   table(**private, benchmark=benchmark, shared=shared)])

    def fake_run(_compose, args):
        if "python" in args:
            return subprocess.CompletedProcess(args, 0, PRIVILEGE_OK if args[-1] == PRIVILEGE_PROBE else DNS_OK)
        if "-L" in args:
            return subprocess.CompletedProcess(args, 0, next(tables))
        if "curl" in args and "http://127.0.0.1:8080/healthz" not in args:
            return subprocess.CompletedProcess(args, 7, "")
        return subprocess.CompletedProcess(args, 0, "ok")

    with patch("scripts.guarded_host_acceptance.run_on_host", side_effect=fake_run):
        with pytest.raises(AcceptanceError, match="Special-use IPv4 probe did not hit"):
            verify(["docker", "compose"])


def table6(non_global=0, documentation=0):
    return (
        f"[{documentation}:0] -A DOWNLOADER_EGRESS -d 2001:db8::/32 -j REJECT --reject-with icmp6-port-unreachable\n"
        f"[{non_global}:0] -A DOWNLOADER_EGRESS ! -d 2000::/3 -j REJECT --reject-with icmp6-port-unreachable\n"
    )


def test_ipv6_counter_requires_exact_inverted_rule():
    assert ipv6_reject_packets(table6(3, 5), "2000::/3", inverted=True) == 3
    assert ipv6_reject_packets(table6(3, 5), "2001:db8::/32") == 5
    with pytest.raises(AcceptanceError):
        ipv6_reject_packets(table6(), "2000::/3")
    with pytest.raises(AcceptanceError):
        ipv6_reject_packets(table6() + table6(), "2000::/3", inverted=True)


def test_ipv6_failed_socket_is_not_credited_without_counter_change():
    counts = iter([table6(0, 0), table6(1, 0),
                   table6(1, 0), table6(1, 0),
                   table6(1, 0), table6(1, 0),
                   table6(1, 0), table6(1, 2)])
    def fake_run(_compose, args):
        if "ip6tables-save" in args:
            return subprocess.CompletedProcess(args, 0, next(counts))
        return subprocess.CompletedProcess(args, 7, "")
    with patch("scripts.guarded_host_acceptance.run_on_host", side_effect=fake_run):
        report = verify_ipv6(["docker", "compose"])
    assert report["::1"] == "blocked_by_ipv6_reject_counter"
    assert report["fc00::1"] == "connection_failed_without_counter_evidence"
    assert report["fe80::1"] == "connection_failed_without_counter_evidence"
    assert report["2001:db8::1"] == "blocked_by_ipv6_reject_counter"


def test_ipv6_reachable_target_fails_acceptance():
    def fake_run(_compose, args):
        return subprocess.CompletedProcess(args, 0, table6())
    with patch("scripts.guarded_host_acceptance.run_on_host", side_effect=fake_run):
        with pytest.raises(AcceptanceError, match="Forbidden IPv6"):
            verify_ipv6(["docker", "compose"])


@pytest.mark.parametrize("mutation", [
    lambda text: text.replace("REJECT all", "REJECT tcp"),
    lambda text: text.replace("* * 0.0.0.0/0", "* eth0 0.0.0.0/0"),
    lambda text: text.replace("0.0.0.0/0", "10.0.0.0/8"),
    lambda text: text.replace("reject-with", "tcp dpt:80 reject-with"),
    lambda text: text + text,
    lambda text: text.replace(" 7 350 REJECT", " invalid 350 REJECT"),
])
def test_ipv4_counter_rejects_noncanonical_or_ambiguous_evidence(mutation):
    with pytest.raises(AcceptanceError):
        reject_packets(mutation(table(meta=7)), "169.254.0.0/16")


@pytest.mark.parametrize("counter", ["[-1:0]", "[1]", "[1:-2]", "[1:2:3]", "[x:0]", "[١:0]", "[]"])
def test_ipv6_counter_requires_unsigned_packet_and_byte_fields(counter):
    from scripts.guarded_host_acceptance import ipv6_reject_packets
    rule = f"{counter} -A DOWNLOADER_EGRESS ! -d 2000::/3 -j REJECT"
    with pytest.raises(AcceptanceError, match="Malformed IPv6"):
        ipv6_reject_packets(rule, "2000::/3", inverted=True)


def test_ipv6_counter_accepts_exact_unsigned_pair():
    from scripts.guarded_host_acceptance import ipv6_reject_packets
    assert ipv6_reject_packets("[42:2048] -A DOWNLOADER_EGRESS ! -d 2000::/3 -j REJECT",
                               "2000::/3", inverted=True) == 42


@pytest.mark.parametrize("exit_code,stdout", [
    (1, DNS_OK),
    (0, "Guarded embedded DNS UDP: PASS"),
    (0, "Guarded embedded DNS TCP: PASS"),
    (0, "not a verified transport result"),
])
def test_embedded_dns_requires_both_positive_transport_results(exit_code, stdout):
    with patch("scripts.guarded_host_acceptance.run_on_host",
               return_value=subprocess.CompletedProcess([], exit_code, stdout)) as runner:
        with pytest.raises(AcceptanceError, match="Embedded Docker DNS"):
            verify_embedded_dns(["docker", "compose"])
        args = runner.call_args.args[1]
        assert args == ["exec", "-T", "downloader-server", "python", "-c", DNS_PROBE]


def test_embedded_dns_positive_proof_uses_fixed_local_resolver_and_alias():
    with patch("scripts.guarded_host_acceptance.run_on_host",
               return_value=subprocess.CompletedProcess([], 0, DNS_OK)):
        verify_embedded_dns(["docker", "compose"])
    assert '127.0.0.11' in DNS_PROBE and 'egress-guard' in DNS_PROBE
    assert 'socket.SOCK_DGRAM' in DNS_PROBE
    assert 'socket.create_connection' in DNS_PROBE
    compile(DNS_PROBE, "<embedded-dns>", "exec")


@pytest.mark.parametrize("exit_code,stdout", [
    (1, PRIVILEGE_OK), (0, "missing proof"), (0, PRIVILEGE_OK + "extra"),
])
def test_downloader_privilege_requires_exact_marker(exit_code, stdout):
    with patch("scripts.guarded_host_acceptance.run_on_host",
               return_value=subprocess.CompletedProcess([], exit_code, stdout)) as runner:
        with pytest.raises(AcceptanceError, match="privilege"):
            verify_downloader_privilege(["docker", "compose"])
        assert runner.call_args.args[1] == [
            "exec", "-T", "downloader-server", "python", "-c", PRIVILEGE_PROBE,
        ]


def _execute_privilege_probe(uid=10001, gid=10001, **overrides):
    fields = dict(CapInh="0000000000000000", CapPrm="0000000000000000",
                  CapEff="0000000000000000", CapBnd="0000000000000000",
                  CapAmb="0000000000000000", NoNewPrivs="1")
    fields.update(overrides)
    status = "\n".join(f"{key}:\t{value}" for key, value in fields.items()
                       if value is not None)
    with patch("os.getuid", return_value=uid), patch("os.geteuid", return_value=uid), \
         patch("os.getgid", return_value=gid), patch("os.getegid", return_value=gid), \
         patch("builtins.open", mock_open(read_data=status)):
        exec(compile(PRIVILEGE_PROBE, "<privilege-probe>", "exec"), {})


def test_actual_privilege_probe_accepts_expected_readback(capsys):
    _execute_privilege_probe()
    assert capsys.readouterr().out == PRIVILEGE_OK


@pytest.mark.parametrize("mutation", [
    {"uid": 0}, {"gid": 0}, {"uid": 1}, {"CapEff": "0000000000001000"},
    {"CapBnd": "1"}, {"CapPrm": "1"}, {"CapInh": "1"}, {"CapAmb": "1"},
    {"NoNewPrivs": "0"}, {"NoNewPrivs": None}, {"CapEff": "not-hex"},
])
def test_actual_privilege_probe_declines_invalid_readback(mutation, capsys):
    with pytest.raises((RuntimeError, ValueError, KeyError)):
        _execute_privilege_probe(**mutation)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("status,expected_exit", [("passed", 0), ("incomplete", 2)])
def test_cli_exit_status_distinguishes_complete_and_incomplete_ipv6(status, expected_exit, capsys):
    report = {"acceptance": status, "production_approved": False,
              "ipv6_probe_details": {"fc00::1": "connection_failed_without_counter_evidence"}}
    with patch("scripts.guarded_host_acceptance.verify", return_value=report):
        assert main([]) == expected_exit
    output = capsys.readouterr()
    assert json.loads(output.out) == report
    assert output.err == ""


def test_cli_failure_stays_nonzero_and_sanitized(capsys):
    with patch("scripts.guarded_host_acceptance.verify",
               side_effect=AcceptanceError("Downloader privilege proof missing")):
        assert main([]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert json.loads(output.err) == {"acceptance": "failed", "production_approved": False,
                                      "reason": "Downloader privilege proof missing"}
