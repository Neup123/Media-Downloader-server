"""Synthetic cookie export and native process lease regression; no providers."""
import asyncio
import hashlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from app.adapters.cobalt_cookies import selected_cookie_payload, translate_cookie_export
from app.cookies import provided_cookie_dir, store_cookie_file
from app.db import Job
from tests.test_background_services import setup_service

POST = "https://www.instagram.com/p/ABC_123/"
YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
HEADER = "# Netscape HTTP Cookie File\n"


def row(domain=".instagram.com", subdomains="TRUE", path="/", secure="TRUE",
        expiry="0", name="fixture", value="synthetic=value"):
    return "\t".join((domain, subdomains, path, secure, expiry, name, value)) + "\n"


def export(*rows):
    return (HEADER + "".join(rows)).encode()


def test_only_representable_root_domain_cookies_are_translated():
    content = export(
        "#HttpOnly_" + row(),
        row(path="/restricted", name="narrow"),
        row(domain="www.instagram.com", subdomains="FALSE", name="host_only"),
        row(secure="FALSE", name="insecure"),
        row(expiry="20", name="expired"),
    )
    assert translate_cookie_export(POST, content, now=100) == {
        "instagram": ["fixture=synthetic=value"]}
    assert translate_cookie_export(YOUTUBE, export(row(domain=".youtube.com"))) == {
        "youtube": ["fixture=synthetic=value"]}


@pytest.mark.parametrize("content", [
    export(row(path="/restricted")),
    export(row(domain="www.instagram.com", subdomains="FALSE")),
    export(row(domain=".other.example")),
    export(row(name="__proto__")),
    export(row(value="value; injected=1")),
    export(row(value="value with spaces")),
    export(row(), row(value="different")),
    export(row(value="x" * 8193)),
])
def test_unrepresentable_exports_fail_without_echoing_content(content):
    with pytest.raises(ValueError) as error:
        translate_cookie_export(POST, content, now=100)
    assert "synthetic=value" not in str(error.value)


def test_vault_reuses_personal_and_exact_host_scope(settings):
    settings.prepare_directories()
    cookie_dir = settings.data_dir / "cookies"
    name = "nc-" + hashlib.sha256(b"alice").hexdigest()[:24] + "-instagram.com.txt"
    store_cookie_file(cookie_dir, name, export(row()), settings.encryption_key)
    personal = dict(settings=settings, owner_id="alice", url=POST, directory=cookie_dir, filename=name)
    assert selected_cookie_payload(**personal) == {"instagram": ["fixture=synthetic=value"]}
    with pytest.raises(ValueError):
        selected_cookie_payload(**{**personal, "owner_id": "bob"})
    provided = provided_cookie_dir(settings.data_dir)
    store_cookie_file(provided, "www.instagram.com.txt", export(row(value="provided")), settings.encryption_key)
    admin = dict(settings=settings, owner_id="bob", url=POST, directory=provided,
                 filename="www.instagram.com.txt")
    assert selected_cookie_payload(**admin) == {"instagram": ["fixture=provided"]}
    with pytest.raises(ValueError):
        selected_cookie_payload(**{**admin, "url": "https://instagram.com/p/ABC_123/"})


def test_private_process_is_exclusive_and_never_implicitly_restarted(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings, grace=.05)
        # Native Cobalt is tested in the Docker smoke; this process fixture
        # exercises the real manager lock, spawn, stop, and cleanup logic.
        monkeypatch.setattr(manager, "cobalt_candidate_allowed", lambda: True)
        start = manager._start

        async def fixture_start(name, **kwargs):
            await start(name, **kwargs)
            if not manager.services[name].cobalt_key:
                manager._new_cobalt_key(manager.services[name])

        monkeypatch.setattr(manager, "_start", fixture_start)
        with manager.sessions() as session:
            for job_id, owner in zip(ids, ("alice", "bob")):
                job = session.get(Job, job_id)
                job.engine, job.url, job.owner_id = "yt-dlp", POST, owner
            session.commit()
        payload = translate_cookie_export(POST, export(row()))
        service = manager.services["cobalt"]
        try:
            with pytest.raises(RuntimeError, match="Live owned"):
                await manager.acquire_cobalt_private(ids[0], "bob", POST, payload)
            await manager.acquire("cobalt", ids[1])
            anonymous = service.process
            pending = asyncio.create_task(manager.acquire_cobalt_private(ids[0], "alice", POST, payload))
            await asyncio.sleep(.2)
            assert not pending.done() and service.process is anonymous
            await manager.release("cobalt", ids[1])
            key = await asyncio.wait_for(pending, 10)
            child = service.process
            assert child is not anonymous and anonymous.returncode is not None
            lease = service.cobalt_private
            private_path = Path(lease.directory.name)
            assert service.users == {ids[0]}
            assert json.loads((private_path / "cookies.json").read_text()) == payload
            assert (private_path / "cookies.json").stat().st_mode & 0o777 == 0o600
            with pytest.raises(RuntimeError):
                manager.cobalt_authorization(ids[1])
            with pytest.raises(RuntimeError):
                await manager.inspect_cobalt(POST)
            with pytest.raises(RuntimeError, match="cannot be restarted"):
                await start("cobalt")
            waiting = asyncio.create_task(manager.acquire("cobalt", ids[1]))
            await asyncio.sleep(.2)
            assert not waiting.done() and service.process is child
            await manager.release("cobalt", ids[0], private_key=key)
            assert child.returncode is not None and not private_path.exists()
            await asyncio.wait_for(waiting, 10)
            assert service.cobalt_private is None and service.process is not child
            assert manager.cobalt_authorization(ids[1]) != key
            await manager.release("cobalt", ids[1])
            key = await manager.acquire_cobalt_private(ids[0], "alice", POST, payload)
            child = service.process
            private_path = Path(service.cobalt_private.directory.name)
            await manager.save_mode("cobalt", {"mode": "off"})
            assert child.returncode is not None and not private_path.exists()
            with pytest.raises(RuntimeError, match="revoked"):
                await manager.release("cobalt", ids[0], private_key=key)
            assert service.cobalt_private is None and service.process is None
        finally:
            await manager.close()
    asyncio.run(run())
