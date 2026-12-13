"""Actual cookie materializer + worker status boundary using synthetic failures."""
import asyncio
import base64

import pytest

from app.cookies import materialize_cookie_file
from app.db import CookieAuthRejection, Job
from app.engine_failures import EngineFailure, EngineFailureKind
from app.worker import JobWorker

DATA = b"# Netscape HTTP Cookie File\n.example.test\tTRUE\t/\tTRUE\t0\tid\tsynthetic-private-value\n"
NAME = "nc-fixture-example.test.txt"


def put(client, headers, name=NAME):
    result = client.put("/api/v1/cookies/" + name, headers=headers,
                        json={"content_base64": base64.b64encode(DATA).decode()})
    assert result.status_code == 200


def list_rows(client, headers):
    response = client.get("/api/v1/cookies", headers=headers)
    assert response.status_code == 200
    assert "synthetic-private-value" not in response.text
    return {r["filename"]: r for r in response.json()}


def run_job(client, settings, monkeypatch, failure, *, engine="yt-dlp", name=NAME, owner="alice", replace=None):
    factory = client.app.state.session_factory
    worker = JobWorker(factory, settings)
    async def download(**kw):
        cookie = kw["overrides"].get("cookies_file") or kw["global_settings"].get("cookies_file")
        with materialize_cookie_file(kw["cookie_dir"] / cookie, kw["workdir"], settings.encryption_key) as tmp:
            assert tmp.read_bytes() == DATA
            if replace is not None:
                replace()
            raise EngineFailure(failure, "synthetic auth diagnostic")
    monkeypatch.setattr("app.worker.preflight_source_dns", lambda _: None)
    for adapter in ("run_ytdlp", "run_you_get", "run_gallery_dl"):
        monkeypatch.setattr("app.worker." + adapter, download)
    with factory() as session:
        job = Job(owner_id=owner, url="https://example.test/media", engine=engine,
                  status="queued", overrides={"cookies_file": name} if name else {})
        session.add(job)
        session.commit()
        job_id = job.id
    asyncio.run(worker._execute(job_id))
    with factory() as session:
        job = session.get(Job, job_id)
        assert job.status == "failed"
        expected = "cookie_auth_required" if failure == EngineFailureKind.AUTH_REQUIRED else None
        assert job.failure_reason == expected
        from app.main import job_to_dict
        assert job_to_dict(job)["failure_reason"] == expected
        assert "synthetic-private-value" not in job.log_text
        assert "synthetic-private-value" not in job.error


@pytest.mark.parametrize("engine", ["yt-dlp", "gallery-dl", "you-get"])
def test_typed_rejection_marks_exact_personal_upload(client, settings, auth_headers, monkeypatch, engine):
    put(client, auth_headers)
    put(client, auth_headers, "other-owner.txt")
    assert "authentication_status" not in list_rows(client, auth_headers)[NAME]
    run_job(client, settings, monkeypatch, EngineFailureKind.AUTH_REQUIRED, engine=engine)
    rows = list_rows(client, auth_headers)
    assert rows[NAME]["authentication_status"] == "expired_or_invalid"
    assert "authentication_status" not in rows["other-owner.txt"]
    assert set(rows[NAME]) == {"filename", "size_bytes", "authentication_status"}
    # Duplicate failure is idempotent.
    run_job(client, settings, monkeypatch, EngineFailureKind.AUTH_REQUIRED, engine=engine)
    assert list_rows(client, auth_headers)[NAME]["authentication_status"] == "expired_or_invalid"
    # New upload generation clears old evidence without deleting secret bytes.
    put(client, auth_headers)
    assert "authentication_status" not in list_rows(client, auth_headers)[NAME]


@pytest.mark.parametrize("kind", [EngineFailureKind.RATE_LIMITED, EngineFailureKind.ACCESS_DENIED, EngineFailureKind.NETWORK])
def test_unrelated_failure_never_marks_cookie(client, settings, auth_headers, monkeypatch, kind):
    put(client, auth_headers)
    run_job(client, settings, monkeypatch, kind)
    assert "authentication_status" not in list_rows(client, auth_headers)[NAME]


def test_stale_failure_does_not_invalidate_replacement(client, settings, auth_headers, monkeypatch):
    put(client, auth_headers)
    run_job(client, settings, monkeypatch, EngineFailureKind.AUTH_REQUIRED,
            replace=lambda: put(client, auth_headers))
    assert "authentication_status" not in list_rows(client, auth_headers)[NAME]


def test_admin_fallback_never_marks_personal_vault(client, settings, auth_headers, monkeypatch):
    put(client, auth_headers)
    res = client.put("/api/v1/provided-cookies/example.test", headers=auth_headers,
                     json={"content_base64": base64.b64encode(DATA).decode()})
    assert res.status_code == 200
    run_job(client, settings, monkeypatch, EngineFailureKind.AUTH_REQUIRED, name=None)
    assert "authentication_status" not in list_rows(client, auth_headers)[NAME]
    assert client.get("/api/v1/provided-cookies", headers=auth_headers).json() == [
        {"hostname": "example.test", "stored": True}
    ]
