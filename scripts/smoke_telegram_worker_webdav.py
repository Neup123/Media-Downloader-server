"""Actual worker and disposable Nextcloud WebDAV; synthetic Telegram transport only."""
import asyncio
import hashlib
import os
from functools import partial
from pathlib import Path
import socket
import tempfile
from types import SimpleNamespace as NS
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet

from app.adapters.telegram_candidate import TelegramIdentity, run_telegram_candidate
from app.completion import load_completed_files
from app.config import Settings
from app.db import Job, initialize_database, make_engine, make_session_factory
from app.main import build_job
from app.job_states import TERMINAL_STATUSES
from app.schemas import JobCreate
from app.telegram_identity import store_identity, remove_identity
from app.worker import JobWorker
from app.telegram_gateway import candidate_runtime_ready

DATA = b"authorized synthetic Telegram fixture\n" * 2048
PUBLIC = "https://t.me/fixture_channel/123"
PRIVATE = "https://t.me/c/123456789/123"
PERSONAL = TelegramIdentity(1, "a"*32, "1fixture_personal")
SHARED = TelegramIdentity(2, "b"*32, "1fixture_shared")
BASE = "http://127.0.0.1/remote.php/dav/files/admin"
FOLDER = "Telegram-Owner-E2E"


class FixtureClient:
    def __init__(self, identity):
        assert identity == PERSONAL, "Wrong selected credential generation"
        self.entity = NS(id=123456789, broadcast=True, noforwards=False)

    async def connect(self): pass
    async def disconnect(self): pass
    async def is_user_authorized(self): return True
    async def iter_dialogs(self, *, limit):
        assert limit == 200
        yield NS(is_channel=True, entity=self.entity)
    async def get_messages(self, entity, *, ids):
        assert entity is self.entity and ids == 123
        return NS(id=123, media=NS(document=NS(size=len(DATA))), file=NS(ext=".bin"))
    async def download_media(self, message, *, file, progress_callback):
        file.write(DATA)
        await progress_callback(len(DATA), len(DATA))
        return file


async def smoke(root):
    assert os.geteuid() == 10001
    assert {name for _, name in socket.if_nameindex()} == {"lo"}
    assert not any(line.split()[1] == "00000000"
                   for line in Path("/proc/net/route").read_text().splitlines()[1:])
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    assert all(int(status[name].strip(), 16) == 0 for name in ("CapEff", "CapPrm", "CapBnd"))
    assert status["NoNewPrivs"].strip() == "1"
    settings = Settings(
        database_url=f"sqlite:///{root / 'db.sqlite'}",
        api_token="synthetic-local-test-token", data_dir=root / "data",
        output_dir=root / "output", max_concurrent_downloads=1, aria2_rpc_port=16891,
        encryption_key=Fernet.generate_key().decode("ascii"),
        allow_private_targets=False, telegram_guarded_runtime=True,
        allow_private_webdav_targets=True, allow_insecure_webdav=True,
    )
    # A disposable loopback HTTP DAV needs explicit test exceptions; assert
    # that the actual guarded runtime rejects this configuration. Only the
    # test's scheduler gate and source DNS are substituted inside network-none.
    assert not candidate_runtime_ready(settings)
    settings.prepare_directories()
    engine = make_engine(settings.database_url)
    initialize_database(engine)
    sessions = make_session_factory(engine)
    worker = JobWorker(sessions, settings)
    calls = []

    def fixture_client(identity):
        calls.append(identity)
        return FixtureClient(identity)

    transport = partial(run_telegram_candidate, client_factory=fixture_client)
    password = os.environ["NEXTCLOUD_ADMIN_PASSWORD"]
    async with httpx.AsyncClient(auth=("admin", password), trust_env=False,
                                 follow_redirects=False, timeout=30) as dav:
        try:
            response = await dav.request("MKCOL", BASE + "/" + FOLDER)
            assert response.status_code in (201, 405)
            delivery = {"mode": "webdav", "webdav_url": BASE,
                        "username": "admin", "app_password": password, "folder": FOLDER}
            payload = JobCreate(engine="telegram", url=PRIVATE, owner_id="admin", delivery=delivery)
            with sessions() as session:
                store_identity(session, None, SHARED, settings.encryption_key)
                store_identity(session, "admin", PERSONAL, settings.encryption_key)
                # Reuse the production job factory; only the runtime predicate
                # is replaced for the loopback HTTP disposable fixture.
                with patch("app.engine_gate.telegram_candidate_permitted", return_value=True):
                    job = build_job(payload, session, settings)
                session.add(job)
                session.commit()
                job_id = job.id
            async def submit_and_wait(identifier):
                async with asyncio.timeout(90):
                    while True:
                        with sessions() as session:
                            job = session.get(Job, identifier)
                            if job.status in TERMINAL_STATUSES:
                                return job.status, job.output_files
                        await asyncio.sleep(.2)

            with patch("app.worker.telegram_candidate_permitted", return_value=True), \
                 patch("app.worker.preflight_source_dns", return_value=None), \
                 patch("app.telegram_download.run_telegram_candidate", transport):
                task = asyncio.create_task(worker._run_loop())
                try:
                    state, records = await submit_and_wait(job_id)
                    assert state == "completed" and len(records) == 1
                    record = records[0]
                    assert record["verified"] and record["delivery"] == "webdav"
                    assert record["size_bytes"] == len(DATA)
                    parts = urlsplit(record["path"])
                    assert (parts.scheme, parts.netloc) == ("http", "127.0.0.1")
                    assert parts.path.startswith("/remote.php/dav/files/admin/" + FOLDER + "/")
                    assert not parts.query and not parts.fragment
                    remote = await dav.get(record["path"])
                    assert remote.status_code == 200
                    assert hashlib.sha256(remote.content).digest() == hashlib.sha256(DATA).digest()
                    paths = load_completed_files(settings.data_dir / "jobs" / job_id)
                    assert len(paths) == 1 and paths[0].read_bytes() == DATA
                    assert not list(settings.output_dir.iterdir())
                    assert calls == [PERSONAL]
                    # Removing personal credentials must not permit the shared
                    # administrator's account to access this private post.
                    with sessions() as session:
                        # Queue a valid job, then revoke before the worker
                        # takes it. Admission and execution both recheck scope.
                        with patch("app.engine_gate.telegram_candidate_permitted", return_value=True):
                            denied = build_job(payload, session, settings)
                        session.add(denied)
                        remove_identity(session, "admin")
                        session.commit()
                        denied_id = denied.id
                    state, records = await submit_and_wait(denied_id)
                    assert state == "failed" and not records and calls == [PERSONAL]
                    assert not load_completed_files(settings.data_dir / "jobs" / denied_id)
                    print("TELEGRAM_SYNTHETIC_PROVIDER_REAL_OWNER_WEBDAV_SHA256=PASS", flush=True)
                    print("TELEGRAM_PRIVATE_SCOPE_AFTER_REVOCATION=PASS", flush=True)
                finally:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    for active in tuple(worker._active):
                        active.cancel()
                    await asyncio.gather(*worker._active, return_exceptions=True)
        finally:
            engine.dispose()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="telegram-worker-smoke-") as directory:
        asyncio.run(smoke(Path(directory)))
