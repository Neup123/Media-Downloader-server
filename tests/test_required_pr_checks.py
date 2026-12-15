from pathlib import Path

import pytest
import yaml

from scripts.required_pr_checks import REQUIRED, verify_checks


def green():
    return [{"workflow": workflow, "name": name, "state": "SUCCESS"}
            for workflow, name in sorted(REQUIRED)]


def test_all_four_real_pr_checks_are_required():
    assert len(REQUIRED) == 4
    verify_checks(green())
    for index in range(4):
        rows = green()
        rows.pop(index)
        with pytest.raises(ValueError):
            verify_checks(rows)


@pytest.mark.parametrize("state", ["PENDING", "FAILURE", "SKIPPED", "NEUTRAL", "CANCELLED", None])
def test_non_success_is_blocked(state):
    rows = green()
    rows[0]["state"] = state
    with pytest.raises(ValueError):
        verify_checks(rows)


def test_other_workflow_and_duplicate_failures_cannot_satisfy_gate():
    rows = green()
    rows[0]["workflow"] = "Other workflow"
    with pytest.raises(ValueError):
        verify_checks(rows)
    rows = green()
    rows.append(dict(rows[0], state="FAILURE"))
    with pytest.raises(ValueError):
        verify_checks(rows)


def test_promotion_requires_actual_checks_and_exact_head():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/pinned-engine-updates.yml").read_text()
    assert workflow.index("verify_dispatched_checks") < workflow.index("gh pr merge")
    assert '--match-head-commit "$candidate_sha"' in workflow
    assert "DOWNLOADER_AUTOMATED_RELEASES_APPROVED == 'true'" in workflow
    assert "gh pr merge --admin" not in workflow


def assert_workflow_pr_contexts(workflow, required_jobs):
    """Require unconditional check contexts on normal PRs to protected main."""
    trigger = workflow["on"]["pull_request"]
    if trigger != "":
        assert isinstance(trigger, dict), "Unexpected pull_request trigger"
        assert set(trigger) <= {"branches"}, "PR filters can suppress required checks"
        if "branches" in trigger:
            assert "main" in trigger["branches"]
            assert not any(branch.startswith("!") for branch in trigger["branches"])
    for context in required_jobs:
        job = workflow["jobs"][context]
        assert job.get("name", context) == context, "Check name changed"
        assert "if" not in job, "Required job may be skipped"
        assert "matrix" not in job.get("strategy", {}), "Check context may be expanded"
        assert job.get("continue-on-error", "false").lower() == "false"


def test_required_workflow_contract_rejects_filtered_or_renamed_checks():
    source = """name: Test
on:
  pull_request:
    branches: [main]
jobs:
  python-tests:
    runs-on: ubuntu-latest
"""
    parsed = yaml.load(source, Loader=yaml.BaseLoader)
    assert_workflow_pr_contexts(parsed, {"python-tests"})
    for original, replacement in (
        ("[main]", "[integration]"),
        ("[main]", "[main, '!main']"),
        ("branches: [main]", "paths: ['app/**']"),
        ("runs-on: ubuntu-latest", "name: renamed"),
        ("runs-on: ubuntu-latest", "if: false"),
        ("runs-on: ubuntu-latest", "continue-on-error: true"),
        ("runs-on: ubuntu-latest", "strategy: {matrix: {version: [1, 2]}}"),
    ):
        with pytest.raises(AssertionError):
            assert_workflow_pr_contexts(
                yaml.load(source.replace(original, replacement), Loader=yaml.BaseLoader),
                {"python-tests"},
            )


def test_actual_required_workflows_are_unfiltered_for_protected_main():
    root = Path(__file__).resolve().parents[1]
    observed = set()
    for filename in ("test.yml", "live-nextcloud-e2e.yml"):
        workflow = yaml.load(
            (root / ".github/workflows" / filename).read_text(encoding="utf-8"),
            Loader=yaml.BaseLoader,
        )
        name = workflow["name"]
        contexts = {context for expected, context in REQUIRED if expected == name}
        assert contexts, "Expected workflow name changed"
        assert_workflow_pr_contexts(workflow, contexts)
        observed.update((name, context) for context in contexts)
    assert observed == REQUIRED
    rollout = (root / "docs/protected-main-rollout.md").read_text(encoding="utf-8")
    for name, context in REQUIRED:
        assert f"| {name} | {context} |" in rollout


def test_dispatched_checks_require_exact_sha_run_app_and_success():
    from copy import deepcopy
    from scripts.required_pr_checks import verify_dispatched_checks

    sha = "a" * 40
    repo = "Neup123/Media-Downloader-server"
    runs = {"Test": 100, "Live Nextcloud WebDAV E2E": 200}
    rows = [{"name": name, "head_sha": sha, "status": "completed",
             "conclusion": "success", "app": {"slug": "github-actions"},
             "details_url": f"https://github.com/{repo}/actions/runs/{runs[workflow]}/job/{i}"}
            for i, (workflow, name) in enumerate(sorted(REQUIRED), 1)]
    verify_dispatched_checks(rows, sha, repo, runs)
    for field, value in (("head_sha", "b" * 40), ("conclusion", "failure"),
                         ("status", "in_progress"), ("app", {"slug": "other"}),
                         ("details_url", "https://github.com/other/repo/actions/runs/100/job/1")):
        bad = deepcopy(rows)
        bad[0][field] = value
        with pytest.raises(ValueError):
            verify_dispatched_checks(bad, sha, repo, runs)
    for bad in (rows[1:], rows + [rows[0]]):
        with pytest.raises(ValueError):
            verify_dispatched_checks(bad, sha, repo, runs)
