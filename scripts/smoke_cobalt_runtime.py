"""Real bundled cobalt lifecycle smoke: no media source, account or external API.

Run as the runtime UID in a disposable container. The fixed ports must not be
mapped outside the container. Docker CI runs it with --network none.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import socket
import tarfile
import tempfile
from pathlib import Path

import httpx

from app.background_services import BackgroundServices
from app.adapters.cobalt_cookies import translate_cookie_export
from app.config import Settings
from app.db import Job, initialize_database, make_engine, make_session_factory

SOURCE = Path("/opt/cobalt/source")
PORTS = (9000, 9001)


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def listeners_are_loopback():
    seen = set()
    for path in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        if not path.exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            parts = line.split()
            address, port = parts[1].split(":")
            port = int(port, 16)
            if parts[3] == "0A" and port in PORTS:
                assert path.name == "tcp" and address == "0100007F", (path.name, address, port)
                seen.add(port)
    assert seen == set(PORTS), seen


async def wait_ports(opened):
    async with asyncio.timeout(10):
        while any(listening(port) != opened for port in PORTS):
            await asyncio.sleep(.1)


def verify_source():
    version = (SOURCE / "UPSTREAM-VERSION").read_text().strip()
    commit = (SOURCE / "UPSTREAM-COMMIT").read_text().strip()
    assert len(commit) == 40 and all(c in "0123456789abcdef" for c in commit)
    assert "GNU AFFERO GENERAL PUBLIC LICENSE" in (SOURCE / "LICENSE").read_text()
    with tarfile.open(SOURCE / "upstream.tar.gz") as source:
        metadata = json.load(source.extractfile("api/package.json"))
        assert metadata["version"] == version
        assert source.extractfile("api/src/core/itunnel.js") is not None
    assert (SOURCE / "patch_cobalt_tunnel.py").is_file()
    return version, commit


async def smoke():
    version, commit = verify_source()
    with tempfile.TemporaryDirectory(prefix="cobalt-runtime-") as directory:
        root = Path(directory)
        settings = Settings(database_url=f"sqlite:///{root / 'core.db'}",
                            api_token=secrets.token_urlsafe(32), data_dir=root,
                            output_dir=root / "downloads", max_concurrent_downloads=1,
                            aria2_rpc_port=16800, encryption_key=None, allow_private_targets=False,
                            cobalt_guarded_runtime=True)
        settings.prepare_directories()
        engine = make_engine(settings.database_url)
        initialize_database(engine)
        sessions = make_session_factory(engine)
        manager = BackgroundServices(sessions, settings, grace=.2, readiness_timeout=45)
        try:
            assert manager.settings_view("cobalt")["activation_available"] is True
            assert manager.settings_view("cobalt")["settings"] == {"mode": "off"}
            await manager.apply("cobalt")
            assert manager.services["cobalt"].process is None
            await wait_ports(False)
            print("FRESH_OFF=PASS", flush=True)

            mode = await manager.save_mode("cobalt", {"mode": "always"})
            assert mode["state"] == "running" and mode["service_error"] is None, mode
            await wait_ports(True)
            listeners_are_loopback()
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                response = await client.get("http://127.0.0.1:9000/")
                response.raise_for_status()
                info = response.json()
                assert info["cobalt"]["version"] == version
                assert info["git"]["commit"] == commit
            old_key = manager.services["cobalt"].cobalt_key
            old_key_path = Path(manager.services["cobalt"].cobalt_key_dir.name) / "keys.json"
            assert old_key and old_key_path.stat().st_mode & 0o777 == 0o600
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                for auth, expected in (
                    (None, "error.api.auth.key.missing"),
                    ("Api-Key 00000000-0000-4000-8000-000000000000", "error.api.auth.key.not_found"),
                    ("Api-Key " + old_key, "error.api.link.missing"),
                ):
                    headers = {"Accept": "application/json"}
                    if auth:
                        headers["Authorization"] = auth
                    reply = await client.post("http://127.0.0.1:9000/", json={}, headers=headers)
                    assert reply.status_code == 400
                    assert reply.json()["error"]["code"] == expected
            print("COBALT_NATIVE_API_AUTH=PASS", flush=True)
            process = manager.services["cobalt"].process
            await asyncio.sleep(1)
            rss = next(line for line in Path(f"/proc/{process.pid}/status").read_text().splitlines()
                       if line.startswith("VmRSS:"))
            print("ACTUAL_ALWAYS_LOOPBACK=PASS VERSION=" + version + " COMMIT=" + commit, flush=True)
            print("IDLE_PROCESS_RSS_KIB=" + rss.split()[1], flush=True)

            mode = await manager.save_mode("cobalt", {"mode": "on-demand"})
            assert mode["state"] == "stopped" and process.returncode is not None
            await wait_ports(False)
            assert manager.services["cobalt"].cobalt_key is None and not old_key_path.exists()
            with sessions() as session:
                jobs = [Job(engine="yt-dlp", url="https://example.org/fixture", status="starting") for _ in range(2)]
                session.add_all(jobs)
                session.commit()
                ids = [job.id for job in jobs]
            await asyncio.gather(*(manager.acquire("cobalt", job) for job in ids))
            child = manager.services["cobalt"].process
            await wait_ports(True)
            assert manager.services["cobalt"].users == set(ids)
            new_key = manager.cobalt_authorization(ids[0])
            assert new_key != old_key and manager.cobalt_authorization(ids[1]) == new_key
            new_key_path = Path(manager.services["cobalt"].cobalt_key_dir.name) / "keys.json"
            await manager.release("cobalt", ids[0])
            await asyncio.sleep(.4)
            assert child.returncode is None
            await manager.release("cobalt", ids[1])
            async with asyncio.timeout(15):
                while manager.services["cobalt"].process is not None:
                    await asyncio.sleep(.1)
            assert child.returncode is not None
            await wait_ports(False)
            assert not new_key_path.exists() and manager.services["cobalt"].cobalt_key is None
            print("ACTUAL_ON_DEMAND_SHARED_AND_REAPED=PASS", flush=True)

            # A real native private process consumes only synthetic data.
            # Network-none ensures no provider or account is ever contacted.
            url = "https://www.instagram.com/p/ABC_123/"
            with sessions() as session:
                for job_id, owner in zip(ids, ("alice", "bob")):
                    job = session.get(Job, job_id)
                    job.url, job.owner_id = url, owner
                session.commit()
            fixture = b"# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tfixture\tsynthetic\n"
            payload = translate_cookie_export(url, fixture)
            private_key = await manager.acquire_cobalt_private(ids[0], "alice", url, payload)
            service = manager.services["cobalt"]
            private_process = service.process
            private_dir = Path(service.cobalt_private.directory.name)
            cookie_file = private_dir / "cookies.json"
            assert cookie_file.stat().st_mode & 0o777 == 0o600
            assert json.loads(cookie_file.read_text()) == payload
            environment = Path(f"/proc/{private_process.pid}/environ").read_bytes().split(b"\0")
            assert b"COOKIE_PATH=" + str(cookie_file).encode() in environment
            assert service.users == {ids[0]}
            try:
                manager.cobalt_authorization(ids[1])
            except RuntimeError:
                pass
            else:
                raise AssertionError("Another job obtained a private API key")
            waiting = asyncio.create_task(manager.acquire("cobalt", ids[1]))
            await asyncio.sleep(.3)
            assert not waiting.done() and service.process is private_process
            await manager.release("cobalt", ids[0], private_key=private_key)
            assert private_process.returncode is not None and not private_dir.exists()
            await asyncio.wait_for(waiting, 45)
            assert service.cobalt_private is None and service.process is not private_process
            assert manager.cobalt_authorization(ids[1]) != private_key
            environment = Path(f"/proc/{service.process.pid}/environ").read_bytes().split(b"\0")
            assert not any(item.startswith(b"COOKIE_PATH=") for item in environment)
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                denied = await client.post("http://127.0.0.1:9000/", json={}, headers={
                    "Accept": "application/json", "Authorization": "Api-Key " + private_key,
                })
                assert denied.json()["error"]["code"] == "error.api.auth.key.not_found"
            await manager.release("cobalt", ids[1])
            print("ACTUAL_PRIVATE_COOKIE_GENERATION_ISOLATED=PASS", flush=True)
            mode = await manager.save_mode("cobalt", {"mode": "off"})
            assert mode["state"] == "stopped"
            await wait_ports(False)
        finally:
            await manager.close()
            engine.dispose()
    print("COBALT_RUNTIME_SMOKE=PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(smoke())
