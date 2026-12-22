"""Release promotion must publish a pullable, SHA-identifiable GHCR image."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_automatic_engine_release_publishes_image_before_annotated_release():
    text = (ROOT / ".github/workflows/pinned-engine-updates.yml").read_text()
    workflow = yaml.safe_load(text)
    assert workflow["permissions"]["packages"] == "write"
    assert workflow["permissions"]["contents"] == "write"

    steps = workflow["jobs"]["candidate-gate"]["steps"]
    promote = next(s for s in steps if s.get("id") == "promote")
    release = next(s for s in steps if s.get("name") == "Cut a patch release from the tested merged main")
    assert "vars.DOWNLOADER_AUTOMATED_RELEASES_APPROVED == 'true'" in promote["if"]
    assert release["if"] == promote["if"]

    script = release["run"]
    required = (
        'git switch --detach "$merged_sha"',
        'test "$(git rev-parse HEAD)" = "$merged_sha"',
        'docker manifest inspect "$IMAGE:$version"',
        'git diff --exit-code "$candidate_sha" "$merged_sha" --',
        'scripts/label_accepted_engine_image.sh downloader-server:engine-candidate',
        'Cannot establish registry tag absence; refusing publication',
        'test "$(docker image inspect --format \'{{.Id}}\' "$digest_ref")" = "$release_id"',
        'docker login ghcr.io',
        'docker push "$IMAGE:$version"',
        'docker pull "$IMAGE:$version"',
        'docker pull "$digest_ref"',
        'git ls-remote origin refs/heads/main',
        'gh release create "$tag" --target "$merged_sha"',
    )
    for text_snippet in required:
        assert text_snippet in script
    assert script.index('docker pull "$digest_ref"') < script.index('gh release create "$tag"')
    assert script.index('docker login ghcr.io') < script.index('docker manifest inspect "$IMAGE:$version"') < script.index('docker push "$IMAGE:$version"')
    assert script.index('git diff --exit-code "$candidate_sha" "$merged_sha" --') < script.index('docker push "$IMAGE:$version"')
    assert script.index("scripts/label_accepted_engine_image.sh") < script.index('docker push "$IMAGE:$version"')
    helper = (ROOT / "scripts/label_accepted_engine_image.sh").read_text()
    for required in ("docker build --pull=false --network none", "FROM %s", ".RootFS.Layers", "org.opencontainers.image.revision=$source_sha"):
        assert required in helper
    assert helper.index('test "$(docker image inspect') < helper.index("docker build")
    assert "engine-update-release.md" in script
    assert 'Verified OCI image digest:' in script


def test_compose_acceptance_uses_exact_candidate_image_not_a_rebuild():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pinned-engine-updates.yml").read_text())
    steps = workflow["jobs"]["candidate-gate"]["steps"]
    build = next(s for s in steps if s.get("name") == "Compile the production image with candidate engine versions")["run"]
    launch = next(s for s in steps if s.get("name") == "Launch disposable Nextcloud and candidate downloader")["run"]
    promote = next(s for s in steps if s.get("id") == "promote")["run"]
    assert "ACCEPTED_CANDIDATE_IMAGE_ID" in build
    assert 'scripts/start_accepted_engine_compose.sh downloader-server:engine-candidate "$ACCEPTED_CANDIDATE_IMAGE_ID"' in launch
    helper = (ROOT / "scripts/start_accepted_engine_compose.sh").read_text()
    assert "up -d --no-build" in helper
    assert "up -d --build" not in helper
    assert 'docker tag "$candidate" downloader-server:local' in helper
    assert ".Image" in helper and "$accepted_id" in helper
    assert helper.index('docker image inspect') < helper.index("up -d --no-build")
    e2e = yaml.safe_load((ROOT / ".github/workflows/live-nextcloud-e2e.yml").read_text())
    actual = next(s for s in e2e["jobs"]["live-webdav"]["steps"]
                  if s.get("name") == "Start disposable Nextcloud and Downloader Server containers")["run"]
    assert 'scripts/start_accepted_engine_compose.sh downloader-server:local "$ACCEPTED_CANDIDATE_IMAGE_ID"' in actual
    assert 'scripts/start_accepted_engine_compose.sh downloader-server:local "$bogus"' in actual
    assert promote.index('git rev-parse "$candidate_sha^"') < promote.index("gh pr merge")


def test_rehearsal_cannot_publish_engine_image_or_release():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pinned-engine-updates.yml").read_text())
    steps = workflow["jobs"]["candidate-gate"]["steps"]
    release = next(s for s in steps if s.get("name") == "Cut a patch release from the tested merged main")
    assert "inputs.rehearsal_only != true" in release["if"]
    assert "steps.detect.outputs.changed == 'true'" in release["if"]


def test_engine_candidate_acceptance_precedes_permission_gated_pr_creation():
    """A blocked Actions createPullRequest permission must not skip acceptance."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/pinned-engine-updates.yml").read_text())
    steps = workflow["jobs"]["candidate-gate"]["steps"]
    names = [step.get("name") for step in steps]
    patch = names.index("Preserve exact proposed pin patch before acceptance")
    policy = names.index("Require a real smoke test and reviewed source provenance for every updated engine")
    python = names.index("Install pinned dependencies and test requirements")
    image = names.index("Compile the production image with candidate engine versions")
    webdav = names.index("Verify real downloads and delivered SHA-256 hashes in Nextcloud")
    pr = names.index("Open a candidate PR after full acceptance (not a prerequisite to tests)")
    diagnostics = names.index("Collect sanitized diagnostic logs and release manifest")
    assert patch < policy < python < image < webdav < pr < diagnostics
    patch_step = steps[patch]
    assert "inputs.rehearsal_only != true" in patch_step["if"]
    assert (
        "git diff -- requirements.txt Dockerfile VERSION openapi.yaml web/package.json "
        "web/package-lock.json > engine-candidate.patch"
    ) in patch_step["run"]
    assert "test -s engine-candidate.patch" in patch_step["run"]

    candidate = steps[pr]
    assert "steps.detect.outputs.changed == 'true'" in candidate["if"]
    assert "inputs.rehearsal_only != true" in candidate["if"]
    assert "gh pr create" in candidate["run"]
    assert 'git diff --quiet HEAD -- requirements.txt Dockerfile' in candidate["run"]
    assert "engine-update-pr.log" in candidate["run"]
    # A denied PR still fails the job, retains the tested patch and diagnostics,
    # and must never be eligible for a release through the success() gate.
    artifacts = steps[names.index("Collect sanitized diagnostic logs and release manifest")]
    upload = next(step for step in steps if step.get("uses", "").startswith("actions/upload-artifact"))
    promotion = next(step for step in steps if step.get("id") == "promote")
    assert artifacts["if"].startswith("always()")
    assert upload["if"].startswith("always()")
    assert "engine-candidate.patch" in upload["with"]["path"]
    assert "engine-update-diagnostics.txt" in upload["with"]["path"]
    assert "success()" in promotion["if"]
    assert "steps.open_pr.outputs.number" in promotion["run"]
    assert "vars.DOWNLOADER_AUTOMATED_RELEASES_APPROVED == 'true'" in promotion["if"]


def test_final_promotion_diagnostics_are_retained_before_blocked_issue():
    workflow = yaml.safe_load((ROOT / ".github/workflows/pinned-engine-updates.yml").read_text())
    steps = workflow["jobs"]["candidate-gate"]["steps"]
    names = [step.get("name") for step in steps]
    initial = names.index("Collect sanitized diagnostic logs and release manifest")
    promote = names.index("Merge green candidate (normal branch protection still applies)")
    release = names.index("Cut a patch release from the tested merged main")
    final = names.index("Collect final promotion and release diagnostics")
    blocked = names.index("Open or refresh blocked-update issue on any red gate")
    upload = next(i for i, step in enumerate(steps)
                  if step.get("with", {}).get("name") == "engine-update-promotion-diagnostics")
    assert initial < promote < release < final < upload < blocked
    assert steps[initial]["run"].strip() == steps[final]["run"].strip()
    assert steps[final]["if"].startswith("always()")
    assert "steps.promote.outcome != 'skipped'" in steps[final]["if"]
    assert steps[upload]["if"] == steps[final]["if"]
    assert "engine-update-diagnostics.txt" in steps[upload]["with"]["path"]


def test_diagnostics_refresh_includes_late_failures_and_redacts_values(tmp_path):
    from scripts.engine_update_diagnostics import collect_diagnostics, blocked_issue_body

    (tmp_path / "engine-update-tests.log").write_text("tests passed")
    first = collect_diagnostics(tmp_path)
    assert "tests passed" in first.read_text()
    assert "release-gate" not in first.read_text()
    (tmp_path / "engine-update-promote-gate.log").write_text("merged candidate")
    (tmp_path / "engine-update-release-gate.log").write_text(
        "registry readback failed password=fixture-only-value")
    final = collect_diagnostics(tmp_path).read_text()
    assert "tests passed" in final
    assert "merged candidate" in final
    assert "registry readback failed" in final
    assert "fixture-only-value" not in final
    assert "password=[REDACTED]" in final
    body = blocked_issue_body("fixture", "https://example.invalid/run", final)
    assert "registry readback failed" in body
    assert "candidate PR is left unmerged" not in body
    assert "deployment status is not inferred" in body


def test_pr_permission_failure_does_not_claim_candidate_tests_never_ran():
    from scripts.engine_update_diagnostics import (
        PR_CREATION_PERMISSION_ERROR, first_pass_interpretation,
    )
    message = first_pass_interpretation(PR_CREATION_PERMISSION_ERROR)
    assert "PR creation follows the candidate acceptance gates" in message
    assert "never acceptance-tested" not in message
