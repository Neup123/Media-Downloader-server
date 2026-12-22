import json
import shutil
from pathlib import Path

import pytest
import yaml

from scripts.stage_patch_release import stage_patch_release


ROOT = Path(__file__).resolve().parents[1]
VERSION_FILES = ("VERSION", "openapi.yaml", "web/package.json", "web/package-lock.json")


def version_files(tmp_path):
    for path in VERSION_FILES:
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    return {path: (tmp_path / path).read_bytes() for path in VERSION_FILES}


def test_stages_the_same_version_in_all_shipped_metadata(tmp_path):
    initial = version_files(tmp_path)
    assert stage_patch_release(tmp_path, ["v3.2.10", "v4.0.0-rc.1", "canary"]) == "3.2.11"
    assert (tmp_path / "VERSION").read_text().strip() == "3.2.11"
    spec = yaml.safe_load((tmp_path / "openapi.yaml").read_text())
    assert spec["info"]["version"] == "3.2.11"
    for name in ("web/package.json", "web/package-lock.json"):
        manifest = json.loads((tmp_path / name).read_text())
        before = json.loads(initial[name])
        assert manifest["version"] == "3.2.11"
        before["version"] = "3.2.11"
        if "packages" in before:
            before["packages"][""]["version"] = "3.2.11"
        assert manifest == before


def test_drift_fails_before_mutating_any_files(tmp_path):
    version_files(tmp_path)
    package = tmp_path / "web/package.json"
    content = json.loads(package.read_text())
    content["version"] = "0.1.0"
    package.write_text(json.dumps(content))
    initial = {path: (tmp_path / path).read_bytes() for path in VERSION_FILES}
    with pytest.raises(ValueError, match="does not match VERSION"):
        stage_patch_release(tmp_path, [])
    assert {path: (tmp_path / path).read_bytes() for path in VERSION_FILES} == initial


def test_approval_preserves_version_in_the_exact_candidate_and_release():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pinned-engine-updates.yml").read_text())
    steps = workflow["jobs"]["candidate-gate"]["steps"]
    stage = next(i for i, step in enumerate(steps) if "Stage the next stable version" in step.get("name", ""))
    build = next(i for i, step in enumerate(steps) if "Compile the production image" in step.get("name", ""))
    publish = next(step for step in steps if "Cut a patch release" in step.get("name", ""))
    assert stage < build
    assert "vars.DOWNLOADER_AUTOMATED_RELEASES_APPROVED == 'true'" in steps[stage]["if"]
    assert "github.ref == 'refs/heads/main'" in steps[stage]["if"]
    assert "github.ref == 'refs/heads/main'" in publish["if"]
    assert "cat VERSION" in publish["run"]
    assert "/app/VERSION | cmp - VERSION" in publish["run"]
