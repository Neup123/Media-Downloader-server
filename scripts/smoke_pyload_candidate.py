"""Real pyLoad candidate process and authentication, not a hoster acceptance."""
from __future__ import annotations

import asyncio
import json
import secrets
import socket
import subprocess
import tempfile
from pathlib import Path

import httpx

from app.background_services import BackgroundServices
from app.config import Settings
from app.db import Job, initialize_database, make_engine, make_session_factory

ROOT = Path(__file__).resolve().parents[1]
INTERPRETER = "/opt/pyload/bin/python"
EXECUTABLE = "/opt/pyload/bin/pyload"


def listening(port):
    with socket.socket() as sock:
        sock.settimeout(.2)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def verify_listener():
    seen = False
    for path in (Path("/proc/net/tcp"), Path("/proc/net/tcp6")):
        if not path.exists():
            continue
        for line in path.read_text().splitlines()[1:]:
            parts = line.split()
            host, port = parts[1].split(":")
            if parts[3] != "0A":
                continue
            assert int(port, 16) != 9666, "Unexpected ClickNLoad listener"
            if int(port, 16) == 8000:
                assert path.name == "tcp" and host == "0100007F"
                seen = True
    assert seen


async def wait_closed():
    async with asyncio.timeout(15):
        while listening(8000):
            await asyncio.sleep(.1)


async def smoke():
    installed = subprocess.check_output(
        [INTERPRETER, "-c", "from importlib.metadata import version; print(version('pyload-ng'))"],
        text=True, timeout=10,
    ).strip()
    assert installed == "0.5.0b3.dev102", "Unexpected installed pyload-ng distribution"
    print("PINNED_DISTRIBUTION=PASS VERSION=" + installed, flush=True)
    with tempfile.TemporaryDirectory(prefix="pyload-candidate-") as directory:
        root = Path(directory)
        profile = root / "services" / "pyload"
        temp = root / "pyload-cache"
        downloads = root / "pyload-downloads"
        key_file = root / "fixture.key"
        subprocess.run([INTERPRETER, str(ROOT / "scripts/prepare_disposable_pyload_profile.py"),
                        str(profile), str(temp), str(downloads), str(key_file)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        key = key_file.read_text()
        key_file.unlink()
        assert key.startswith("pl_")
        command = [EXECUTABLE, "--userdir", str(profile), "--tempdir", str(temp),
                   "--storagedir", str(downloads), "--pidfile", ""]
        settings = Settings(database_url=f"sqlite:///{root / 'core.db'}",
                            api_token=secrets.token_urlsafe(32), data_dir=root,
                            output_dir=root / "core-output", max_concurrent_downloads=1,
                            aria2_rpc_port=16800, encryption_key=None, allow_private_targets=False,
                            pyload_api_key=key, pyload_shared_root=downloads,
                            pyload_command=json.dumps(command))
        settings.prepare_directories()
        engine = make_engine(settings.database_url)
        initialize_database(engine)
        sessions = make_session_factory(engine)
        manager = BackgroundServices(sessions, settings, grace=.2, readiness_timeout=45)
        try:
            assert manager.settings_view("pyload")["settings"] == {"mode": "off"}
            await manager.apply("pyload")
            assert not listening(8000)
            print("FRESH_OFF=PASS", flush=True)
            result = await manager.save_mode("pyload", {"mode": "always"})
            assert result["state"] == "running" and result["service_error"] is None, result
            verify_listener()
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                url = "http://127.0.0.1:8000/api/get_server_version"
                assert (await client.get(url)).status_code in (401, 403)
                assert (await client.get(url, headers={"X-API-Key": "invalid"})).status_code in (401, 403)
                response = await client.get(url, headers={"X-API-Key": key})
                response.raise_for_status()
                # Upstream pyload.__version__ uses packaging.Version.base_version.
                # The authenticated HTTP API deliberately omits the pre-release suffix.
                assert response.json() == "0.5.0", "Unexpected pyLoad server base version"
            child = manager.services["pyload"].process
            await asyncio.sleep(1)
            rss = next(line for line in Path(f"/proc/{child.pid}/status").read_text().splitlines()
                       if line.startswith("VmRSS:"))
            print("AUTHENTICATED_ACTUAL_PYLOAD_LOOPBACK=PASS", flush=True)
            print("IDLE_PROCESS_RSS_KIB=" + rss.split()[1], flush=True)
            assert (await manager.save_mode("pyload", {"mode": "on-demand"}))["state"] == "stopped"
            await wait_closed()
            assert child.returncode is not None
            with sessions() as session:
                jobs = [Job(engine="generic", url="https://example.org/fixture", status="starting") for _ in range(2)]
                session.add_all(jobs)
                session.commit()
                ids = [job.id for job in jobs]
            await asyncio.gather(*(manager.acquire("pyload", job) for job in ids))
            child = manager.services["pyload"].process
            assert manager.services["pyload"].users == set(ids)
            await manager.release("pyload", ids[0])
            await asyncio.sleep(.4)
            assert child.returncode is None
            await manager.release("pyload", ids[1])
            async with asyncio.timeout(15):
                while manager.services["pyload"].process is not None:
                    await asyncio.sleep(.1)
            assert child.returncode is not None
            await wait_closed()
            print("SHARED_ON_DEMAND_REAPED=PASS", flush=True)
            assert (await manager.save_mode("pyload", {"mode": "off"}))["state"] == "stopped"
        finally:
            await manager.close()
            engine.dispose()
    print("PYLOAD_CANDIDATE_SMOKE=PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(smoke())
