"""Real gateway cookie selection + Core + protected media + disposable WebDAV.

The gateway context is synthetic; this does not exercise signed AppAPI routes
or real provider accounts. Only generated media and disposable credentials
are used. Do not print cookie values, credentials or response bodies.
"""
import asyncio
import base64
import os
import time
from types import SimpleNamespace

import httpx

from e2e_live_webdav import api_client, wait_for_job, NC_PASSWORD, WEBDAV_URL
from e2e_p2_site_webdav import inspect_original_files, verify_remote_files
from app.job_states import TERMINAL_STATUSES

os.environ["DOWNLOADER_API_URL"] = "http://127.0.0.1:8080"
os.environ["DOWNLOADER_API_TOKEN"] = os.environ["APP_API_TOKEN"]
os.environ["DOWNLOADER_ALLOW_TRUSTED_HTTP"] = "true"

from nextcloud_exapp.main import attach_owner_cookie
from nextcloud_exapp.user import scoped_cookie_filename

SOURCE = "http://media-source.test:9000/protected/"


def wait_failure(client, identifier):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        response = client.get("/jobs/" + identifier)
        response.raise_for_status()
        job = response.json()
        if job["status"] == "failed":
            return job
        if job["status"] in {"completed", "cancelled"}:
            raise AssertionError("Unexpected protected-job terminal status")
        time.sleep(2)
    raise AssertionError("Protected job timed out")


def main():
    names = {who: scoped_cookie_filename(who, "media-source.test.txt") for who in ("admin", "bob")}
    # Owner-scoped delivery deliberately requires the destination to exist.
    # Create it as the actual disposable Nextcloud user, not through Core.
    folder_url = "http://127.0.0.1:8081/remote.php/dav/files/admin/Manifest-Owner-E2E"
    with httpx.Client(auth=("admin", NC_PASSWORD), trust_env=False, timeout=20) as dav:
        response = dav.request("MKCOL", folder_url)
        if response.status_code not in (201, 405):
            raise AssertionError(f"Could not prepare disposable destination: HTTP {response.status_code}")
    with api_client() as client:
        policy = "/engines/n-m3u8dl-re/policy"
        previous = client.get(policy)
        previous.raise_for_status()
        enabled = previous.json()["enabled"]
        created_jobs = []
        try:
            client.put(policy, json={"enabled": True}).raise_for_status()
            def upload(who, value):
                content = ("# Netscape HTTP Cookie File\n"
                           f"media-source.test\tFALSE\t/protected/\tFALSE\t0\tfixture_auth\t{value}\n")
                response = client.put("/cookies/" + names[who], json={
                    "content_base64": base64.b64encode(content.encode()).decode(),
                })
                response.raise_for_status()
            upload("bob", "rejected")

            async def submit(who, filename, expected):
                payload = {
                    "url": SOURCE + filename, "engine": "n-m3u8dl-re", "owner_id": who,
                    "overrides": {"quality": "best", "container": "mp4"},
                    "delivery": {"mode": "webdav", "webdav_url": WEBDAV_URL.rsplit("/", 1)[0] + "/" + who,
                                 "username": who, "app_password": NC_PASSWORD,
                                 "folder": "Manifest-Owner-E2E"},
                }
                await attach_owner_cookie(SimpleNamespace(user_id=who), payload)
                assert payload["overrides"].get("cookies_file") == expected
                response = client.post("/jobs", json=payload)
                assert response.status_code == 202, f"Protected manifest submission failed HTTP {response.status_code}"
                identifier = response.json()["id"]
                created_jobs.append(identifier)
                return identifier

            def remedy(who, filename, selected=None):
                data = {"owner_id": who, "url": SOURCE + filename}
                if selected is not None:
                    data["cookies_file"] = selected
                reply = client.post("/manifest-cookie-remedy", json=data)
                assert reply.status_code == 200
                assert set(reply.json()) == {"required"}
                return reply.json()["required"]

            assert not remedy("admin", "recording-finite.m3u8")
            missing = asyncio.run(submit("admin", "recording-finite.m3u8", None))
            failed = wait_failure(client, missing)
            assert "authentication" in (failed.get("error") or "").lower()
            assert failed["failure_reason"] == "cookie_auth_required"
            assert remedy("admin", "recording-finite.m3u8")
            assert not remedy("bob", "recording-finite.m3u8", names["bob"])
            invalid = asyncio.run(submit("bob", "recording-finite.m3u8", names["bob"]))
            failed = wait_failure(client, invalid)
            assert "cookie" in (failed.get("error") or "").lower()
            assert failed["failure_reason"] == "cookie_auth_required"
            assert remedy("bob", "recording-finite.m3u8", names["bob"])
            upload("admin", "accepted")
            assert not remedy("admin", "recording-finite.m3u8", names["admin"])
            rows = client.get("/cookies")
            rows.raise_for_status()
            flags = {row["filename"]: row.get("authentication_status") for row in rows.json()}
            assert flags[names["bob"]] == "expired_or_invalid"
            assert flags[names["admin"]] != "expired_or_invalid"

            for name in ("recording-finite.m3u8", "manifest.mpd"):
                identifier = asyncio.run(submit("admin", name, names["admin"]))
                job = wait_for_job(client, identifier, "n-m3u8dl-re", "owner cookie")
                assert job["failure_reason"] is None
                manifest = inspect_original_files(identifier)
                assert len(manifest) == 1 and manifest[0]["media_verified"]
                verify_remote_files(job, manifest, label="Authenticated manifest")
            provisioned = ("# Netscape HTTP Cookie File\n"
                           "media-source.test\tFALSE\t/protected/\tFALSE\t0\tfixture_auth\taccepted\n")
            client.put("/provided-cookies/media-source.test", json={
                "content_base64": base64.b64encode(provisioned.encode()).decode(),
            }).raise_for_status()
            client.delete("/cookies/" + names["admin"]).raise_for_status()
            assert not remedy("admin", "recording-finite.m3u8")
            assert remedy("bob", "recording-finite.m3u8", names["bob"])
            inherited = asyncio.run(submit("admin", "recording-finite.m3u8", None))
            job = wait_for_job(client, inherited, "n-m3u8dl-re", "administrator cookie")
            verify_remote_files(job, inspect_original_files(inherited), label="Administrator-provided manifest")
            invalid_again = asyncio.run(submit("bob", "recording-finite.m3u8", names["bob"]))
            failed_again = wait_failure(client, invalid_again)
            assert "cookie" in (failed_again.get("error") or "").lower()
            assert failed_again["failure_reason"] == "cookie_auth_required"
            print("Owner cookie precedence, administrator fallback, 401 status, protected HLS/DASH and remote SHA-256 PASS", flush=True)
            print("Actual manifest re-paste remedy: missing/rejected, replacement, owner isolation, silent fallback PASS", flush=True)
        finally:
            for identifier in created_jobs:
                current = client.get("/jobs/" + identifier)
                if current.status_code == 200 and current.json()["status"] not in TERMINAL_STATUSES:
                    client.post("/jobs/" + identifier + "/cancel")
            for filename in names.values():
                client.delete("/cookies/" + filename)
            client.delete("/provided-cookies/media-source.test")
            client.put(policy, json={"enabled": enabled}).raise_for_status()


if __name__ == "__main__":
    main()
