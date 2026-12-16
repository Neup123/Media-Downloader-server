"""Static invariants complement live kernel egress acceptance in GitHub Actions."""
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_guarded_compose_requires_healthy_firewall_before_downloader_starts():
    config = yaml.safe_load((ROOT / "compose.egress.yaml").read_text())
    guard = config["services"]["egress-guard"]
    downloader = config["services"]["downloader-server"]
    assert "NET_ADMIN" in guard["cap_add"]
    assert "NET_ADMIN" not in downloader.get("cap_add", [])
    assert "ALL" in downloader["cap_drop"]
    assert downloader["network_mode"] == "service:egress-guard"
    assert downloader["depends_on"]["egress-guard"]["condition"] == "service_healthy"
    assert "ports" not in downloader
    assert "ports" in guard
    assert downloader["environment"]["ALLOW_PRIVATE_TARGETS"] == "false"
    assert downloader["environment"]["ALLOW_PRIVATE_WEBDAV_TARGETS"] == "false"
    assert downloader["environment"]["ALLOW_INSECURE_WEBDAV"] == "false"


def test_kernel_rules_cover_metadata_docker_bridge_and_ipv6():
    rules = (ROOT / "scripts/egress_guard.sh").read_text()
    for cidr in (
        "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10",
        "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
        "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4",
        "240.0.0.0/4", "2001:db8::/32",
    ):
        assert cidr in rules
    assert "ip6tables -w -A DOWNLOADER_EGRESS ! -d 2000::/3 -j REJECT" in rules
    assert "iptables -w -I OUTPUT 1 -j DOWNLOADER_EGRESS" in rules
    assert "ip6tables -w -I OUTPUT 1 -j DOWNLOADER_EGRESS" in rules
    assert "iptables -w -A DOWNLOADER_EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT" in rules
    assert "ip6tables -w -A DOWNLOADER_EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT" in rules
    assert "exec sleep infinity" in rules
    assert "for protocol in udp tcp; do" in rules
    assert '127.0.0.11/32 -p "$protocol"' in rules
    assert "--ctdir ORIGINAL --ctorigdst 127.0.0.11 --ctorigdstport 53 -j ACCEPT" in rules
    assert rules.index("--ctorigdstport 53") < rules.index("for cidr in")
    assert "-d 127.0.0.11/32 -j ACCEPT" not in rules


def test_ci_probes_real_downloader_namespace_and_fails_on_reachable_targets():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/egress-guard-e2e.yml").read_text()
    )
    steps = workflow["jobs"]["kernel-egress"]["steps"]
    script = "\n".join(step.get("run", "") for step in steps)
    assert "up -d --build --wait" in script
    assert "exec -T downloader-server curl" in script
    assert "--resolve" in script
    assert "169.254.169.254" in script
    assert "192.168.0.1" in script
    assert "2001:db8::1" in script
    assert "down --volumes --remove-orphans" in script


def test_ci_follows_real_http_redirect_into_denied_ip_without_external_site():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/egress-guard-e2e.yml").read_text()
    )
    scripts = "\\n".join(
        step.get("run", "") for step in workflow["jobs"]["kernel-egress"]["steps"]
    )
    # A real HTTP 307 must first be observed from the isolated application
    # before failure to connect to a blocked redirect is counted as success.
    assert "http://127.0.0.1:8080/healthz/" in scripts
    assert "--header \"Host: $target\"" in scripts
    assert "--write-out '%{redirect_url}'" in scripts
    assert '[[ "$location" != "http://$target/healthz" ]]' in scripts
    assert "--location --silent" in scripts
    assert "followed redirect into denied IPv4 destination" in scripts
    assert "169.254.169.254 10.0.0.1 192.168.0.1 127.0.0.2" in scripts
    assert scripts.index('[[ "$location" !=') < scripts.index("--location --silent")


def test_guard_ci_requires_positive_embedded_dns_over_both_transports():
    workflow = yaml.safe_load((ROOT / ".github/workflows/egress-guard-e2e.yml").read_text())
    steps = workflow["jobs"]["kernel-egress"]["steps"]
    names = [step.get("name") for step in steps]
    probe = names.index("Reproduce host acceptance using portable WSL/Linux probe")
    assert probe < names.index("Verify real kernel restrictions inside the downloader namespace")
    run = steps[probe]["run"]
    assert "python3 scripts/guarded_host_acceptance.py" in run
    assert 'report["embedded_docker_dns_udp_tcp"] == "passed"' in run
    assert steps[probe].get("continue-on-error", False) is False
    source = (ROOT / "scripts/guarded_host_acceptance.py").read_text()
    assert "127.0.0.11" in source and "socket.SOCK_DGRAM" in source
    assert "socket.create_connection" in source
    assert "answer_count < 1" in source
    assert "verify_embedded_dns(compose)" in source


def test_disposable_ci_proves_ipv6_reject_counters_using_owned_local_aliases():
    workflow = yaml.safe_load((ROOT / ".github/workflows/egress-guard-e2e.yml").read_text())
    run = next(step["run"] for step in workflow["jobs"]["kernel-egress"]["steps"]
               if step.get("name") == "Reproduce host acceptance using portable WSL/Linux probe")
    assert "fc00::1 fe80::1 2001:db8::1" in run
    assert 'ip -6 addr add "$target/128" dev lo' in run
    assert 'ip -6 addr del "$target/128" dev lo' in run
    assert "trap cleanup_ipv6 EXIT" in run
    assert '== "blocked_by_ipv6_reject_counter"' in run
    assert "PORTABLE_GUARD_DNS_AND_IPV6_KERNEL_COUNTERS_PASS" in run
    # The operator's real-host script remains read-only: only the disposable
    # CI setup creates temporary routes/addresses.
    source = (ROOT / "scripts/guarded_host_acceptance.py").read_text()
    assert "addr add" not in source and "addr del" not in source


def test_guard_ci_requires_complete_status_and_live_privilege_readback_after_restart():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/egress-guard-e2e.yml").read_text()
    )
    steps = workflow["jobs"]["kernel-egress"]["steps"]
    names = [step.get("name") for step in steps]
    restart = names.index("Restart downloader without changing the guard")
    probe = names.index("Reproduce host acceptance using portable WSL/Linux probe")
    assert restart < probe
    assert 'restart downloader-server' in steps[restart]["run"]
    assert 'up -d --wait' in steps[restart]["run"]
    assert 'report["acceptance"] == "passed"' in steps[probe]["run"]
    assert 'test "$probe_status" -eq 0' in steps[probe]["run"]
    assert steps[probe]["run"].index("cat guard-report.json") < steps[probe]["run"].index('test "$probe_status" -eq 0')
    assert 'report["downloader_privilege_boundary"] == "passed"' in steps[probe]["run"]
    assert steps[probe].get("continue-on-error", False) is False
    source = (ROOT / "scripts/guarded_host_acceptance.py").read_text()
    assert "verify_downloader_privilege(compose)" in source
    assert "CapEff" in source and "CapBnd" in source and "NoNewPrivs" in source
