from __future__ import annotations

from uuid import uuid4

import pytest

from scripts.p2_smoke_support import (
    relative_webdav_output, validate_site_smoke_source, verify_output_sets,
    build_p2_smoke_attestation,
)

JOB = str(uuid4())
URL = f"http://nextcloud/remote.php/dav/files/admin/Downloader-E2E/{JOB}/album/cover.jpg"
DIGEST = "a" * 64


def test_only_explicit_public_safe_p2_sources_are_accepted():
    assert validate_site_smoke_source("svtplay-dl", "https://example.org/show/episode") == "https://example.org/show/episode"
    assert validate_site_smoke_source("get-sauce", "https://example.org/album") == "https://example.org/album"
    assert validate_site_smoke_source("bbdown", "https://www.bilibili.com/video/BV1Fb4111732/") == "https://www.bilibili.com/video/BV1Fb4111732/"
    for engine, url in [
        ("yt-dlp", "https://example.org/media"),
        ("get-sauce", "http://127.0.0.1/local"),
        ("get-sauce", "https://example.org/media?token=abc"),
        ("svtplay-dl", "https://user:pass@example.org/media"),
        ("svtplay-dl", "ftp://example.org/media"),
        ("get-sauce", "https://example.org/path#private"),
        ("bbdown", "https://example.org/video/fixture"),
        ("bbdown", "https://bilibili.com.evil.example/video/fixture"),
        ("bbdown", "https://www.bilibili.com/video/fixture?token=secret"),
    ]:
        with pytest.raises(ValueError):
            validate_site_smoke_source(engine, url)


def test_webdav_remote_path_matches_exact_workspace_output():
    assert relative_webdav_output(URL, JOB) == "album/cover.jpg"
    for invalid in [
        URL.replace("nextcloud", "different"),
        URL.replace("/album/cover.jpg", "/album/../../private.txt"),
        URL.replace(f"/{JOB}/", "/unrelated-job/"),
        URL + "?auth=private",
    ]:
        with pytest.raises(ValueError):
            relative_webdav_output(invalid, JOB)


def test_manifest_and_delivery_sets_have_to_match_byte_for_byte():
    manifest = [{"relative": "album/cover.jpg", "size": 123, "sha256": DIGEST}]
    delivery = [{"path": URL, "size_bytes": 123, "verified": True}]
    assert verify_output_sets(manifest, delivery, JOB) == {
        "album/cover.jpg": manifest[0],
    }
    with pytest.raises(ValueError):
        verify_output_sets(manifest, delivery + delivery, JOB)
    with pytest.raises(ValueError):
        verify_output_sets(manifest, [{"path": URL, "size_bytes": 122, "verified": True}], JOB)
    with pytest.raises(ValueError):
        verify_output_sets(manifest, [{"path": URL, "size_bytes": 123, "verified": False}], JOB)
    with pytest.raises(ValueError):
        verify_output_sets([], delivery, JOB)


def test_manual_p2_ci_does_not_enable_p2_auto_update_gate():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[1]
    workflow = yaml.safe_load((root / ".github/workflows/manual-p2-site-webdav.yml").read_text())
    assert "p2-site-smoke" in workflow["jobs"]
    code = "\n".join(
        step.get("run", "") for step in workflow["jobs"]["p2-site-smoke"]["steps"]
    )
    assert "tests/e2e_p2_site_webdav.py" in code
    e2e = next(step for step in workflow["jobs"]["p2-site-smoke"]["steps"]
               if "tests/e2e_p2_site_webdav.py" in step.get("run", ""))
    assert e2e["env"]["PYTHONPATH"] == "."
    assert "docker compose" in code
    assert "gh pr merge" not in code
    from scripts.engine_smoke_coverage import PYPI_ENGINE_SMOKE_VERIFIED
    assert "svtplay-dl" not in PYPI_ENGINE_SMOKE_VERIFIED


def test_p2_attestation_proves_exact_revision_and_redacts_source_names():
    original = [
        {"relative": "secret-episode-name.mp4", "size": 4300, "sha256": "a" * 64, "media_verified": True},
        {"relative": "private-cover.jpg", "size": 501, "sha256": "b" * 64, "media_verified": True},
    ]
    proof = build_p2_smoke_attestation("svtplay-dl", original, "c" * 40)
    assert proof["schema_version"] == 1
    assert proof["status"] == "verified"
    assert proof["file_count"] == 2
    assert proof["total_verified_bytes"] == 4801
    assert proof["source_revision"] == "c" * 40
    assert proof["media_parsed_or_checked"] == 2
    assert proof["webdav_stream_sha256_verified"] is True
    assert proof["durable_after_compose_restart"] is True
    assert proof["redelivery_from_same_job_verified"] is True
    assert proof["production_target_verified"] is False
    assert proof["automatic_p2_releases_authorized"] is False
    serialized = __import__("json").dumps(proof)
    assert "secret-episode-name" not in serialized
    assert "private-cover" not in serialized
    assert "source_url" not in serialized.replace('"source_url_recorded"', "")
    assert proof["source_url_recorded"] is False
    assert build_p2_smoke_attestation(
        "svtplay-dl", list(reversed(original)), "c" * 40
    )["completion_manifest_sha256"] == proof["completion_manifest_sha256"]
    changed = [{**original[0], "sha256": "f" * 64}, original[1]]
    assert build_p2_smoke_attestation(
        "svtplay-dl", changed, "c" * 40
    )["completion_manifest_sha256"] != proof["completion_manifest_sha256"]


@pytest.mark.parametrize("engine,manifest,sha", [
    ("yt-dlp", [{"relative": "a", "size": 1, "sha256": "a" * 64}], "c" * 40),
    ("get-sauce", [], "c" * 40),
    ("get-sauce", [{"relative": "../secret", "size": 1, "sha256": "a" * 64}], "c" * 40),
    ("get-sauce", [{"relative": "a", "size": -1, "sha256": "a" * 64}], "c" * 40),
    ("get-sauce", [{"relative": "a", "size": 1, "sha256": "z" * 64}], "c" * 40),
    ("get-sauce", [{"relative": "a", "size": 1, "sha256": "a" * 64}] * 2, "c" * 40),
    ("get-sauce", [{"relative": "a", "size": 1, "sha256": "a" * 64}], "unknown"),
])
def test_p2_attestation_fails_closed_on_unverified_manifest(engine, manifest, sha):
    with pytest.raises(ValueError):
        build_p2_smoke_attestation(engine, manifest, sha)
