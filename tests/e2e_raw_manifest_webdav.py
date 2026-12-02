"""Raw HLS/DASH actual worker, durable manifest and remote SHA-256 gate.

Only generated media on the disposable Compose network. No production
credential, provider URL, or user content is involved.
"""
from app.job_states import TERMINAL_STATUSES
from e2e_live_webdav import api_client, SOURCE_URL, wait_for_job
from e2e_p2_site_webdav import inspect_original_files, verify_remote_files


def main():
    engine = "n-m3u8dl-re"
    source_root = SOURCE_URL.rsplit("/", 1)[0]
    with api_client() as client:
        policy = f"/engines/{engine}/policy"
        previous = client.get(policy)
        previous.raise_for_status()
        enabled = previous.json()["enabled"]
        jobs = []
        try:
            client.put(policy, json={"enabled": True}).raise_for_status()
            for name, duration in (("recording-finite.m3u8", 8), ("manifest.mpd", 6)):
                created = client.post("/jobs", json={
                    "url": f"{source_root}/{name}", "engine": "auto",
                    "overrides": {"quality": "best", "container": "mp4"},
                })
                assert created.status_code == 202, "Raw manifest submission failed"
                payload = created.json()
                jobs.append(payload["id"])
                assert payload["engine"] == engine, "Raw manifest auto-routing failed"
                job = wait_for_job(client, payload["id"], engine, name)
                assert job["engine"] == engine and job["status"] == "completed"
                manifest = inspect_original_files(job["id"])
                assert len(manifest) == 1, "Expected exactly one merged file"
                item = manifest[0]
                assert item["relative"].endswith(".mp4")
                assert item["media_verified"] is True and item["size"] > 0
                assert duration - 0.5 <= item["duration"] <= duration + 0.5
                verify_remote_files(job, manifest, label=f"Raw manifest {name}")
                print(f"Raw manifest {name}: auto routing, full duration, decoded "
                      f"media and Nextcloud SHA-256 readback PASS", flush=True)
        finally:
            try:
                for job_id in jobs:
                    current = client.get(f"/jobs/{job_id}")
                    current.raise_for_status()
                    if current.json()["status"] not in TERMINAL_STATUSES:
                        client.post(f"/jobs/{job_id}/cancel").raise_for_status()
            finally:
                client.put(policy, json={"enabled": enabled}).raise_for_status()


if __name__ == "__main__":
    main()
