from __future__ import annotations

import pytest

from scripts.engine_updates import (
    apply_updates, newer, pins_from_requirements, plan_updates,
    select_stable_release,
)


def artifacts(version, yanked=False):
    return [{
        "packagetype": "bdist_wheel",
        "filename": f"engine-{version}-py3-none-any.whl",
        "yanked": yanked,
        "digests": {"sha256": "a" * 64},
    }]


def test_semantic_numeric_version_ordering():
    assert newer("2026.10.26", "2026.9.19")
    assert newer("1.32.19", "1.32.9")
    assert not newer("1.2", "1.2.0")
    assert not newer("1.9", "1.10")
    with pytest.raises(ValueError):
        newer("2.0rc1", "1.9")


def test_release_selection_skips_yanked_prereleases_and_missing_hashes():
    metadata = {"releases": {
        "1.9": artifacts("1.9"),
        "1.10rc1": artifacts("1.10rc1"),
        "1.10": artifacts("1.10", yanked=True),
        "1.11": [{"packagetype": "sdist", "yanked": False, "digests": {}}],
        "1.12": artifacts("1.12"),
    }}
    assert select_stable_release(metadata) == ("1.12", "a" * 64)


def test_version_updates_are_pinned_and_preserve_unrelated_requirements():
    original = "fastapi==0.128.2\nyt-dlp==2026.10.26\ngallery-dl==1.32.19\n"
    def read(name):
        versions = {"yt-dlp": "2026.11.5", "gallery-dl": "1.32.19"}
        return {"releases": {versions[name]: artifacts(versions[name])}}

    plan = plan_updates(original, read)
    assert plan["checked"] == {"yt-dlp": "2026.10.26", "gallery-dl": "1.32.19"}
    assert plan["updates"] == [{
        "engine": "yt-dlp", "from": "2026.10.26",
        "to": "2026.11.5", "artifact_sha256": "a" * 64,
    }]
    bumped = apply_updates(original, plan)
    assert bumped == "fastapi==0.128.2\nyt-dlp==2026.11.5\ngallery-dl==1.32.19\n"


def test_does_not_downgrade_when_registry_reports_older_version():
    original = "you-get==0.4.1743\n"
    def read(_name):
        return {"releases": {"0.4.1700": artifacts("0.4.1700")}}
    assert plan_updates(original, read)["updates"] == []


def test_scheduled_plan_updates_covered_pins_and_preserves_deferred_candidate():
    original = "gallery-dl==1.32.22\nsvtplay-dl==4.211\n"
    latest = {"gallery-dl": "1.32.23", "svtplay-dl": "4.223"}

    def read(name):
        return {"releases": {latest[name]: artifacts(latest[name])}}

    plan = plan_updates(original, read, verified_only=True)
    assert apply_updates(original, plan) == "gallery-dl==1.32.23\nsvtplay-dl==4.211\n"
    assert plan["deferred_updates"] == [{
        "engine": "svtplay-dl", "from": "4.211", "to": "4.223",
        "artifact_sha256": "a" * 64, "reason": "No verified legal Nextcloud WebDAV smoke fixture",
    }]
    assert [change["engine"] for change in plan_updates(original, read)["updates"]] == [
        "gallery-dl", "svtplay-dl",
    ]


def test_duplicate_pins_and_non_engine_pins():
    with pytest.raises(ValueError, match="Duplicate"):
        pins_from_requirements("yt-dlp==1.2\nyt-dlp==1.3\n")
    with pytest.raises(ValueError, match="No pinned"):
        pins_from_requirements("requests==2.32.5\n")


def test_candidate_plan_detects_concurrent_pin_changes():
    plan = {"updates": [{"engine": "yt-dlp", "from": "1.0", "to": "1.1"}]}
    with pytest.raises(ValueError, match="Version changed"):
        apply_updates("yt-dlp==1.2\n", plan)



def test_update_workflow_is_gated_and_has_blocked_issue_path():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/pinned-engine-updates.yml").read_text())
    assert workflow["concurrency"]["cancel-in-progress"] is False
    assert workflow["permissions"] == {
        "contents": "write", "packages": "write", "pull-requests": "write", "issues": "write",
        "actions": "write", "checks": "read"
    }
    steps = workflow["jobs"]["candidate-gate"]["steps"]
    descriptions = [step.get("name", "") for step in steps]
    assert any("Detect stable" in text for text in descriptions)
    assert any("disposable Nextcloud" in text for text in descriptions)
    assert any("SHA-256" in text for text in descriptions)
    assert any("Require a real smoke test" in text for text in descriptions)
    assert any("Merge green candidate" in text for text in descriptions)
    assert any("blocked-update issue" in text for text in descriptions)
    for item in steps:
        if "Merge green candidate" in item.get("name", ""):
            assert "success()" in item["if"]
            assert "vars.DOWNLOADER_AUTOMATED_RELEASES_APPROVED == 'true'" in item["if"]
        if "Cut a patch release" in item.get("name", ""):
            assert "vars.DOWNLOADER_AUTOMATED_RELEASES_APPROVED == 'true'" in item["if"]
        if "blocked-update issue" in item.get("name", ""):
            assert "failure()" in item["if"]


def test_pypi_auto_upgrade_allowlist_requires_real_e2e_engine_coverage():
    """Prevent a version-updater allowlist entry without real SHA-256 delivery."""
    import ast
    from pathlib import Path

    from scripts.engine_smoke_coverage import PYPI_ENGINE_SMOKE_VERIFIED

    root = Path(__file__).resolve().parents[1]
    e2e = ast.parse((root / "tests/e2e_live_webdav.py").read_text(encoding="utf-8"))
    covered = set()
    for node in ast.walk(e2e):
        if (
            isinstance(node, ast.For)
            and isinstance(node.target, ast.Name)
            and node.target.id == "engine"
            and isinstance(node.iter, (ast.Tuple, ast.List))
        ):
            called = {
                item.func.id for item in ast.walk(node)
                if isinstance(item, ast.Call) and isinstance(item.func, ast.Name)
            }
            if {"submit_and_wait", "verify_downloaded_files"} <= called:
                covered.update(
                    item.value for item in node.iter.elts
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                )
    assert PYPI_ENGINE_SMOKE_VERIFIED <= covered, (
        "Pinned-update allowlist claims engines not exercised by real WebDAV E2E: "
        f"{PYPI_ENGINE_SMOKE_VERIFIED - covered}"
    )
    assert {"yt-dlp", "gallery-dl", "you-get"} <= PYPI_ENGINE_SMOKE_VERIFIED
    assert "svtplay-dl" not in PYPI_ENGINE_SMOKE_VERIFIED

    workflow = (root / ".github/workflows/pinned-engine-updates.yml").read_text(encoding="utf-8")
    gate = (root / "scripts/engine_candidate_gate.py").read_text(encoding="utf-8")
    assert "from scripts.engine_smoke_coverage import PYPI_ENGINE_SMOKE_VERIFIED" in gate
    assert "unsupported = sorted(set(approved) - allowed)" in gate
    assert "python -m scripts.engine_candidate_gate" in workflow


def test_e2e_fixtures_use_exact_production_or_candidate_docker_ffmpeg():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[1]
    for workflow_path, image in (
        (".github/workflows/live-nextcloud-e2e.yml", "downloader-server:local"),
        (".github/workflows/pinned-engine-updates.yml", "downloader-server:engine-candidate"),
    ):
        workflow = yaml.safe_load((root / workflow_path).read_text(encoding="utf-8"))
        fixture = next(
            step["run"]
            for job in workflow["jobs"].values()
            for step in job["steps"]
            if "fixture" in step.get("name", "").lower()
            and "--entrypoint ffmpeg" in step.get("run", "")
        )
        assert "mkdir -p fixture" in fixture, workflow_path
        assert "--entrypoint ffmpeg " + image in fixture
        assert "--entrypoint ffprobe " + image in fixture
        assert "/fixtures/sample.mp4" in fixture
        assert "ffmpeg -hide_banner" not in fixture
        assert "sudo apt-get" not in fixture, workflow_path



def test_candidate_dispatch_preserves_independent_required_check_gate():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/pinned-engine-updates.yml").read_text())
    steps = workflow["jobs"]["candidate-gate"]["steps"]
    dispatch = next(step for step in steps if step.get("name") == "Dispatch and await independent required candidate CI")
    merge = next(step for step in steps if step.get("id") == "promote")
    assert steps.index(dispatch) < steps.index(merge)
    assert dispatch["if"] == merge["if"]
    assert "test.yml live-nextcloud-e2e.yml" in dispatch["run"]
    assert 'gh workflow run "$workflow" --ref "$CANDIDATE_BRANCH"' in dispatch["run"]
    assert '--commit "$CANDIDATE_SHA"' in dispatch["run"]
    assert '--event workflow_dispatch' in dispatch["run"]
    assert 'test "$SECONDS" -lt "$deadline"' in dispatch["run"]
    assert "== completed" in dispatch["run"]
    assert "conclusion" in dispatch["run"] and "= success" in dispatch["run"]
    assert "Ambiguous candidate CI runs" in dispatch["run"]
    assert 'gh pr checks "$number"' in merge["run"]
    assert "verify_dispatched_checks" in merge["run"]
    assert "--match-head-commit" in merge["run"]
    for filename in ("test.yml", "live-nextcloud-e2e.yml"):
        required = yaml.safe_load((root / ".github/workflows" / filename).read_text())
        assert "workflow_dispatch" in required[True]  # PyYAML YAML 1.1 parses 'on' as True.
