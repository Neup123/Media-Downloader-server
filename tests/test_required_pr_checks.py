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
    assert workflow.index("gh pr checks") < workflow.index("python -m scripts.required_pr_checks") < workflow.index("gh pr merge")
    assert '--match-head-commit "$candidate_sha"' in workflow
    assert "DOWNLOADER_AUTOMATED_RELEASES_APPROVED == 'true'" in workflow
    assert "gh pr merge --admin" not in workflow


def assert_workflow_pr_contexts(workflow, required_jobs):
    """Require unconditional check contexts on normal PRs to both landing branches."""
    trigger = workflow["on"]["pull_request"]
    if trigger != "":
        assert isinstance(trigger, dict), "Unexpected pull_request trigger"
        assert set(trigger) <= {"branches"}, "PR filters can suppress required checks"
        if "branches" in trigger:
            assert {"main", "integration"} <= set(trigger["branches"])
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
    branches: [main, integration]
jobs:
  python-tests:
    runs-on: ubuntu-latest
"""
    parsed = yaml.load(source, Loader=yaml.BaseLoader)
    assert_workflow_pr_contexts(parsed, {"python-tests"})
    for original, replacement in (
        ("[main, integration]", "[main]"),
        ("[main, integration]", "[main, integration, '!integration']"),
        ("branches: [main, integration]", "paths: ['app/**']"),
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


def test_actual_required_workflows_are_unfiltered_for_both_landing_branches():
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
