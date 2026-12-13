"""Internal scheduler/credential generation acceptance. No provider account or network."""
import asyncio
from pathlib import Path

import pytest

from app.adapters.telegram_candidate import TelegramIdentity
from app.completion import load_completed_files
from app.db import Job
from app.engine_failures import EngineFailure, EngineFailureKind
from app.telegram_download import run_scoped_telegram
from app.telegram_identity import remove_identity, store_identity
from app.worker import JobWorker

URL = "https://t.me/fixture_channel/123"
PRIVATE = "https://t.me/c/123456789/123"
ADMIN = TelegramIdentity(1, "a"*32, "1fixture_admin")
ALICE = TelegramIdentity(2, "b"*32, "1fixture_alice")
DATA = b"synthetic authorized Telegram document"


def save(factory, settings, owner, identity):
    with factory() as session:
        store_identity(session, owner, identity, settings.encryption_key)
        session.commit()


@pytest.mark.parametrize("case", ["personal", "shared", "private-denied", "missing",
                                  "revoked-idle", "revoked-progress", "replacement", "cancelled"])
def test_scoped_transfer_generation(client, settings, tmp_path, monkeypatch, case):
    factory = client.app.state.session_factory
    if case != "missing":
        save(factory, settings, None, ADMIN)
    if case == "personal":
        save(factory, settings, "alice", ALICE)
    work = tmp_path / "scoped"
    calls = []
    cleaned = []
    progress = []
    cancelled = False
    monkeypatch.setattr("app.telegram_download.LEASE_CHECK_SECONDS", 0.01)

    async def transport(**kwargs):
        nonlocal cancelled
        calls.append(kwargs["identity"])
        work.mkdir()
        output = work / "fixture.bin"
        try:
            if case in {"revoked-idle", "revoked-progress", "replacement", "cancelled"}:
                if case == "replacement":
                    save(factory, settings, "alice", ALICE)
                elif case == "cancelled":
                    cancelled = True
                else:
                    with factory() as session:
                        remove_identity(session, None)
                        session.commit()
                if case == "revoked-progress":
                    await kwargs["on_progress"]({"downloaded_bytes": 1})
                await asyncio.Event().wait()
            output.write_bytes(DATA)
            await kwargs["on_progress"]({"downloaded_bytes": len(DATA)})
            return [output]
        finally:
            cleaned.append(True)

    async def update(data):
        progress.append(data)

    async def log(_):
        pass

    async def is_cancelled():
        return cancelled

    async def exercise():
        async with asyncio.timeout(2):
            return await run_scoped_telegram(
                session_factory=factory, encryption_key=settings.encryption_key, owner_id="alice",
                url=PRIVATE if case == "private-denied" else URL, workdir=work,
                on_progress=update, on_log=log, is_cancelled=is_cancelled, transport=transport,
            )

    if case in {"personal", "shared"}:
        output, = asyncio.run(exercise())
        assert output.read_bytes() == DATA
        assert calls == [ALICE if case == "personal" else ADMIN]
        assert progress == [{"downloaded_bytes": len(DATA)}]
    elif case == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(exercise())
    else:
        with pytest.raises(EngineFailure) as exc:
            asyncio.run(exercise())
        assert exc.value.kind == EngineFailureKind.AUTH_REQUIRED
    if case in {"private-denied", "missing"}:
        assert not calls and not work.exists()
    else:
        assert cleaned == [True]
    if case not in {"personal", "shared"}:
        assert not progress


@pytest.mark.parametrize("case", ["success", "disabled", "missing", "overrides", "invalid-url", "revoked"])
def test_internal_worker_reuses_manifest_and_local_delivery(client, settings, auth_headers, monkeypatch, case):
    factory = client.app.state.session_factory
    worker = JobWorker(factory, settings)
    calls = []

    # The default public registry remains unchanged.
    assert client.post("/api/v1/jobs", headers=auth_headers,
                       json={"url": URL, "engine": "telegram"}).status_code == 422
    if case != "missing":
        save(factory, settings, None, ADMIN)
    with factory() as session:
        job = Job(url="https://example.test/fixture" if case == "invalid-url" else URL,
                  engine="telegram", status="queued",
                  overrides={"filename": "other"} if case == "overrides" else {})
        session.add(job)
        session.commit()
        job_id = job.id
    if case != "disabled":
        monkeypatch.setattr("app.worker.telegram_candidate_permitted", lambda _: True)
    monkeypatch.setattr("app.worker.preflight_source_dns", lambda _: None)

    async def transport(**kwargs):
        calls.append(kwargs["identity"])
        if case == "revoked":
            with factory() as session:
                remove_identity(session, None)
                session.commit()
            await kwargs["on_progress"]({"state": "downloading", "downloaded_bytes": 1})
        await kwargs["on_progress"]({"state": "downloading", "downloaded_bytes": len(DATA),
                                     "total_bytes": len(DATA), "percent": 100})
        output = kwargs["workdir"] / "telegram_123.bin"
        output.write_bytes(DATA)
        return [output]

    monkeypatch.setattr("app.telegram_download.run_telegram_candidate", transport)
    worker._active_engines[job_id] = "telegram"
    asyncio.run(worker._execute(job_id))
    work = settings.data_dir / "jobs" / job_id
    with factory() as session:
        job = session.get(Job, job_id)
        if case == "success":
            assert job.status == "completed", job.error
            assert load_completed_files(work) == [work / "telegram_123.bin"]
            assert (settings.output_dir / job_id / "telegram_123.bin").read_bytes() == DATA
            assert calls == [ADMIN]
            assert job.output_files[0]["verified"] is True
        else:
            assert job.status == ("queued" if case == "disabled" else "failed"), job.error
            assert not job.output_files
            assert not load_completed_files(work)
            assert not (settings.output_dir / job_id).exists()
            assert calls == ([ADMIN] if case == "revoked" else [])
        assert "fixture_admin" not in job.log_text
        assert ADMIN.api_hash not in job.log_text
