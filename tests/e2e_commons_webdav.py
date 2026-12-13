"""Single public-domain Wikimedia file diagnostic; no retries or raw logs."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from app.security import preflight_source_dns
from e2e_live_webdav import api_client, configure_webdav, wait_for_services
from e2e_p2_site_webdav import inspect_original_files, verify_remote_files

SOURCE = "https://commons.wikimedia.org/wiki/File:Example.jpg"
CATEGORY = "https://commons.wikimedia.org/wiki/Category:Sun_Setting_over_a_Lake"
# Public-domain fixture listed in the category, independently identified by
# its Commons description page (File:Beispiel.jpg) and original-file checksum.
SELECTED_CATEGORY = "https://commons.wikimedia.org/wiki/Category:German-language_image_placeholders"
SELECTED_TITLE = "File:Beispiel.jpg"
SELECTED_SHA1 = "ad8dce3c0c20858b108fb4ab73ac8d8231ab5285"
SELECTED_SIZE = 13784
OPTIONS = {
    # The upstream extractor may enumerate image revisions; explicitly request
    # the first file rather than assuming a File: page yields exactly one.
    "extractor.file-range": "1",
    "extractor.retries": "0",
    "extractor.wikimedia.retries": "0",
    "downloader.http.retries": "0",
    "extractor.timeout": "20",
}
RESULT = Path("commons-smoke-attestation.json")


def safe_failure_category(job: dict) -> str:
    # Only fixed diagnostic categories leave this runner. Never echo logs.
    detail = str(job.get("error") or "") + "\n" + str(job.get("log_text") or "")
    if re.search(r"\b429\b|too many requests|rate.limit", detail, re.I):
        return "source_rate_limited"
    if re.search(r"\b403\b|forbidden", detail, re.I):
        return "source_access_denied"
    if re.search(r"no output file|no results|no files", detail, re.I):
        return "no_extractor_output"
    if re.search(r"timed? out|timeout", detail, re.I):
        return "timeout"
    return "download_or_delivery_failed"


def fixture_output_summary(manifest: list[dict]) -> dict:
    # Fixed aggregate fields only. Never expose source names, paths or URLs.
    return {
        "output_count": len(manifest),
        "jpeg_named_count": sum(
            item["relative"].lower().endswith((".jpg", ".jpeg")) for item in manifest
        ),
        "media_signature_checked_count": sum(
            item["media_verified"] is True for item in manifest
        ),
        "total_output_bytes": sum(item["size"] for item in manifest),
        "all_outputs_within_fixture_size_limit": all(
            0 < item["size"] <= 1024 * 1024 for item in manifest
        ),
    }


def report(category: str, **details) -> None:
    RESULT.write_text(json.dumps({
        "schema_version": 1,
        "source_revision": os.environ.get("GITHUB_SHA", "local"),
        "fixture": "Wikimedia Commons public-domain Example.jpg",
        "engine": "gallery-dl",
        "outcome": category,
        "production_target_verified": False,
        **details,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print("Commons single-file diagnostic: " + category, flush=True)
    if category == "unexpected_fixture_output":
        print("Safe fixture output counts: " + json.dumps(details, sort_keys=True), flush=True)


def submit_and_wait(client, url, overrides):
    response = client.post("/jobs", json={
        "url": url, "engine": "gallery-dl",
        "overrides": overrides,
    })
    if response.status_code != 202:
        report("submission_rejected", http_status=response.status_code)
        raise RuntimeError("Fixture submission rejected")
    identifier = response.json()["id"]
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        status = client.get(f"/jobs/{identifier}")
        if status.status_code != 200:
            report("status_unavailable")
            raise RuntimeError("Fixture status unavailable")
        job = status.json()
        if job["status"] == "completed":
            break
        if job["status"] in {"failed", "cancelled", "skipped"}:
            report(safe_failure_category(job))
            raise RuntimeError("Fixture did not complete")
        time.sleep(3)
    else:
        report("job_timeout")
        raise RuntimeError("Fixture job timed out")
    return job, identifier


def verify_category_selection(client):
    import subprocess
    preview = client.post("/preview", json={
        "url": SELECTED_CATEGORY, "engine": "gallery-dl", "max_entries": 50,
    })
    if preview.status_code != 200:
        report("identity_preview_failed", http_status=preview.status_code)
        raise RuntimeError("Identity category preview failed")
    entries = preview.json().get("entries", [])
    # Select the exact publisher file title, then submit the opaque identity
    # returned by the real extractor. Do not assume its URL representation.
    matches = [item for item in entries if item.get("title") == SELECTED_TITLE
               and isinstance(item.get("selection_id"), str)
               and re.fullmatch(r"[a-f0-9]{64}", item["selection_id"])]
    if len(matches) != 1:
        report("identity_not_found", match_count=len(matches),
               entry_count=len(entries), has_more=bool(preview.json().get("has_more")))
        raise RuntimeError("The reviewed public-domain fixture was not uniquely selectable")
    job, identifier = submit_and_wait(client, SELECTED_CATEGORY, {
        "gallery_item_ids": [matches[0]["selection_id"]],
        "options": {"extractor.retries": "0", "extractor.timeout": "20"},
    })
    manifest = inspect_original_files(identifier)
    if (len(manifest) != 1 or manifest[0]["size"] != SELECTED_SIZE
            or not manifest[0]["relative"].lower().endswith(".jpg")
            or manifest[0]["media_verified"] is not True):
        report("identity_output_unexpected", **fixture_output_summary(manifest))
        raise RuntimeError("Expected exactly the reviewed JPEG")
    # Verify the original publisher's independent checksum, not just
    # equality between an arbitrary local file and its remote copy.
    check = subprocess.run(
        ["docker", "exec", "downloader-server", "python", "-c",
         "import hashlib,sys; from pathlib import Path; from app.completion import load_completed_files; "
         "paths=load_completed_files(Path('/data/jobs')/sys.argv[1]); "
         "assert len(paths)==1; print(hashlib.sha1(paths[0].read_bytes()).hexdigest())",
         identifier],
        capture_output=True, text=True, timeout=30, check=False,
    )
    if check.returncode != 0 or check.stdout.strip() != SELECTED_SHA1:
        report("identity_publisher_checksum_mismatch")
        raise RuntimeError("Selected output does not match the reviewed publisher checksum")
    verify_remote_files(job, manifest, label="Commons selected category")
    print("Commons actual category identity selection, publisher SHA-1 and WebDAV SHA-256 PASS", flush=True)
    return manifest[0]["sha256"]


def main() -> None:
    report("not_completed")
    preflight_source_dns(SOURCE)
    wait_for_services()
    with api_client() as client:
        # Exercise the actual flat category metadata path, not a crawl or download.
        preview = client.post("/preview", json={"url": CATEGORY, "engine": "gallery-dl", "max_entries": 1})
        if preview.status_code != 200:
            report("category_preview_failed", http_status=preview.status_code)
            raise RuntimeError("Bounded Commons category preview failed")
        entries = preview.json().get("entries", [])
        if len(entries) != 1 or not entries[0].get("selection_id"):
            report("category_preview_unexpected")
            raise RuntimeError("Expected one selectable Commons category entry")
        print("Commons flat category preview: one bounded selectable entry PASS", flush=True)
        configure_webdav(client)
        job, identifier = submit_and_wait(client, SOURCE, {"options": OPTIONS})
    manifest = inspect_original_files(identifier)
    if (
        len(manifest) != 1
        or not manifest[0]["relative"].lower().endswith((".jpg", ".jpeg"))
        or manifest[0]["media_verified"] is not True
        or not 0 < manifest[0]["size"] <= 1024 * 1024
    ):
        report("unexpected_fixture_output", **fixture_output_summary(manifest))
        raise RuntimeError("Expected one small JPEG")
    verify_remote_files(job, manifest)
    with api_client() as client:
        selected_sha256 = verify_category_selection(client)
    report("verified", file_count=1, size_bytes=manifest[0]["size"],
           sha256=manifest[0]["sha256"], webdav_sha256_verified=True,
           category_identity_verified=True, category_selected_sha256=selected_sha256)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        print("Diagnostic did not pass; see bounded attestation, not raw logs.", file=sys.stderr)
        raise SystemExit(1)
