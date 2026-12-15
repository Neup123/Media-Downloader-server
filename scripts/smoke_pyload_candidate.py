"""Real pyLoad candidate process and authentication, not a hoster acceptance."""
from __future__ import annotations

import asyncio
import base64
import shutil
import time
import hashlib
import http.server
import os
import threading
import json
import secrets
import socket
import subprocess
import tempfile
from pathlib import Path

import httpx

from app.worker import JobWorker
from app.engine_gate import pyload_candidate_permitted, engine_permitted
from native_service_control import NativeServiceControl
from app.config import Settings
from app.db import Job

ROOT = Path(__file__).resolve().parents[1]
INTERPRETER = "/opt/pyload/bin/python"
EXECUTABLE = str(ROOT / "scripts/run_pyload_candidate.py")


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


async def verify_package_handoff(root, manager, settings, sessions, control):
    # The fixture IP is assigned to lo by the disposable network-none
    # workflow. Assert actual namespace isolation before any request.
    assert os.geteuid() == 10001
    proc_status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    assert all(int(proc_status[name].strip(), 16) == 0 for name in ("CapEff", "CapPrm", "CapBnd"))
    assert set(name for _, name in socket.if_nameindex()) == {"lo"}
    assert all(line.split()[1] != "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:])
    address = "192.0.0.9"
    payload = b"synthetic pyLoad fixture\n" * 8192
    requests = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()

        def do_GET(self):
            if self.path != "/fixture.bin":
                self.send_error(404)
                return
            requests.append(self.path)
            self.do_HEAD()
            self.wfile.write(payload)

    server = http.server.ThreadingHTTPServer((address, 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    worker = JobWorker(sessions, settings)
    worker.services = manager
    observed_bindings = []
    owner = settings.pyload_isolated_fixture_owner
    auto_ocr = os.getenv("PYLOAD_ISOLATED_OCR_SMOKE") == "1"
    if auto_ocr:
        assert owner == "admin"
    original_binding = manager.bind_pyload_package
    async def verify_binding(job_id, identity):
        await original_binding(job_id, identity)
        if identity is not None:
            binding = manager.services['pyload'].pyload_bindings[job_id]
            assert (binding.package_id, binding.file_id, binding.label) == identity
            assert binding.owner_id == owner
            assert await manager.owned_pyload_package(job_id, 'other-owner') is None
            if owner is not None:
                assert await manager.owned_pyload_package(job_id, owner) == identity
            else:
                assert await manager.owned_pyload_package(job_id, None) is None
        else:
            assert job_id not in manager.services['pyload'].pyload_bindings
        observed_bindings.append(identity)
    manager.bind_pyload_package = verify_binding
    try:
        url = f"http://{address}:{server.server_port}/fixture.bin"
        with sessions() as session:
            assert pyload_candidate_permitted(session, settings)
            assert not engine_permitted(session, "pyload"), "Public registry must remain closed"
            delivery_token = None
            if owner is not None:
                from app.delivery import encrypt_job_delivery
                from app.schemas import DeliverySettingsIn
                assert owner == "admin"
                delivery_token = encrypt_job_delivery(DeliverySettingsIn(
                    mode="webdav", webdav_url="http://127.0.0.1/remote.php/dav/files/admin",
                    username=owner, app_password=os.environ["NEXTCLOUD_ADMIN_PASSWORD"], folder="",
                ), owner, settings)
            job = Job(engine="pyload", url=url, status="queued", owner_id=owner,
                      delivery_token=delivery_token)
            session.add(job)
            session.commit()
            job_id = job.id
        # The real scheduler selects the job and invokes the ordinary worker.
        task = asyncio.create_task(worker._run_loop())
        manual_answered = False
        try:
            async with asyncio.timeout(90):
                while True:
                    with sessions() as session:
                        job = session.get(Job, job_id)
                        state = job.status
                        if state in ("completed", "failed", "cancelled", "skipped"):
                            assert state == "completed", (state, job.error)
                            records = job.output_files
                            assert "verification_expires_at" not in (job.progress or {})
                            break
                        if state == "captcha-waiting":
                            assert job.progress["verification_expires_at"] > time.time()
                    if state == "captcha-waiting" and not manual_answered:
                        assert not auto_ocr, "High confidence synthetic text unexpectedly required manual input"
                        assert owner == "admin" and not requests
                        assert worker._available_slots() == 1
                        prefix = "/api/v1/pyload/manual"
                        scope = {"job_id": job_id, "owner_id": owner}
                        other = {**scope, "owner_id": "other-owner"}
                        async with control.client() as client:
                            assert (await client.post(prefix + "/task", json=scope)).status_code == 401
                            assert (await client.post(prefix + "/task", json=other, headers=control.headers)).status_code == 404
                            assert (await client.post(prefix + "/waiting", json={"owner_id": "other-owner"}, headers=control.headers)).json() == []
                            waiting = await client.post(prefix + "/waiting", json={"owner_id": owner}, headers=control.headers)
                            assert waiting.status_code == 200 and [row["job_id"] for row in waiting.json()] == [job_id]
                            view = await client.post(prefix + "/task", json=scope, headers=control.headers)
                            assert view.status_code == 200 and view.headers["Cache-Control"] == "no-store"
                            body = view.json()
                            assert body["image_mime"] == "image/png" and body["seconds_remaining"] > 0
                            assert base64.b64decode(body["image_base64"], validate=True).startswith(bytes.fromhex("89504e470d0a1a0a"))
                            answer = {**scope, "verification_id": body["verification_id"], "answer": "fixture-manual-answer"}
                            denied = await client.post(prefix + "/answer", json={**answer, "owner_id": "other-owner"}, headers=control.headers)
                            assert denied.status_code == 404
                            response = await client.post(prefix + "/answer", json=answer, headers=control.headers)
                            assert response.status_code == 200 and response.json() == {"accepted": True}
                            assert (await client.post(prefix + "/answer", json=answer, headers=control.headers)).status_code == 404
                        manual_answered = True
                    await asyncio.sleep(.2)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            for active in tuple(worker._active):
                active.cancel()
            await asyncio.gather(*worker._active, return_exceptions=True)
        assert manual_answered == (owner is not None and not auto_ocr), "Unexpected manual input for fixture"
        if auto_ocr:
            print("ACTUAL_OWNED_LOCAL_OCR_RESUME=PASS", flush=True)
        assert len(records) == 1 and records[0]["verified"] and requests
        if os.getenv("PYLOAD_ISOLATED_WEBDAV_SMOKE") == "1":
            from urllib.parse import urlsplit
            record = records[0]
            assert record["delivery"] == "webdav" and record["size_bytes"] == len(payload)
            parts = urlsplit(record["path"])
            assert (parts.scheme, parts.netloc) == ("http", "127.0.0.1")
            assert owner == "admin"
            assert parts.path.startswith("/remote.php/dav/files/admin/" + job_id + "/")
            assert not parts.query and not parts.fragment
            digest = hashlib.sha256()
            count = 0
            async with httpx.AsyncClient(
                auth=("admin", os.environ["NEXTCLOUD_ADMIN_PASSWORD"]),
                timeout=30, trust_env=False, follow_redirects=False,
            ) as client:
                async with client.stream("GET", record["path"]) as response:
                    response.raise_for_status()
                    async for chunk in response.aiter_bytes():
                        count += len(chunk)
                        digest.update(chunk)
            assert count == len(payload) and digest.digest() == hashlib.sha256(payload).digest()
            assert not list(settings.output_dir.iterdir()), "Unexpected local delivery"
            print("ACTUAL_PYLOAD_NEXTCLOUD_WEBDAV_READBACK=PASS", flush=True)
            print("ACTUAL_PYLOAD_OWNED_WORKER_WEBDAV_READBACK=PASS", flush=True)
            print("ACTUAL_PYLOAD_OWNED_MANUAL_RESUME_WEBDAV=PASS", flush=True)
        else:
            destination = Path(records[0]["path"])
            assert destination.is_relative_to(settings.output_dir)
            assert hashlib.sha256(destination.read_bytes()).digest() == hashlib.sha256(payload).digest()
        from app.completion import load_completed_files
        paths = load_completed_files(root / "jobs" / job_id)
        assert len(paths) == 1
        assert hashlib.sha256(paths[0].read_bytes()).digest() == hashlib.sha256(payload).digest()
        assert not list(settings.pyload_shared_root.iterdir()), "Owned source folder remains after handoff"
        assert job_id not in manager.services["pyload"].users
        assert job_id not in manager.services["pyload"].pyload_bindings
        assert len(observed_bindings) == 2 and observed_bindings[0] is not None and observed_bindings[1] is None
        print("ACTUAL_PYLOAD_CORE_PACKAGE_BINDING=PASS", flush=True)
        print("ACTUAL_PYLOAD_OWNED_SOURCE_CLEANUP=PASS", flush=True)
        print("ACTUAL_PYLOAD_PACKAGE_SHA256_AND_MANIFEST=PASS", flush=True)
        if os.getenv("PYLOAD_ISOLATED_WEBDAV_SMOKE") != "1":
            print("ACTUAL_PYLOAD_WORKER_QUEUE_AND_LOCAL_DELIVERY=PASS", flush=True)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


async def verify_dual_service_control(control):
    """Same Core, real candidate processes, no provider or package requests."""
    manager = control.manager
    assert manager.activation_available("cobalt")
    ports = {"pyload": (8000,), "cobalt": (9000, 9001)}
    async with control.client() as client:
        async def verify(active):
            async with asyncio.timeout(15):
                while any(listening(port) != (name in active)
                          for name, group in ports.items() for port in group):
                    await asyncio.sleep(.1)
            for name in ports:
                response = await client.get(f"/api/v1/engines/{name}/settings", headers=control.headers)
                assert response.status_code == 200
                view = response.json()
                assert view["state"] == ("running" if name in active else "stopped")
                assert view["settings"]["mode"] == ("always" if name in active else "off")
                child = manager.services[name].process
                assert (child is not None and child.returncode is None) == (name in active)

        async def save(name, mode):
            response = await client.put(f"/api/v1/engines/{name}/settings",
                                        headers=control.headers, json={"settings": {"mode": mode}})
            assert response.status_code == 200
            assert response.json()["service_error"] is None

        await verify(set())
        for first, second in (("pyload", "cobalt"), ("cobalt", "pyload")):
            await save(first, "always")
            await verify({first})
            first_process = manager.services[first].process
            await save(second, "always")
            await verify({first, second})
            second_process = manager.services[second].process
            assert manager.services[first].process is first_process
            await save(first, "off")
            await verify({second})
            assert first_process.returncode is not None
            assert manager.services[second].process is second_process
            await save(second, "off")
            await verify(set())
            assert second_process.returncode is not None
    print("NATIVE_DUAL_SERVICE_ADMIN_INDEPENDENCE=PASS", flush=True)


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
        prepared = subprocess.run([INTERPRETER, str(ROOT / "scripts/prepare_disposable_pyload_profile.py"),
                                   str(profile), str(temp), str(downloads), str(key_file)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, timeout=60)
        if prepared.returncode:
            # Print only our explicit class marker, never third-party output.
            from re import fullmatch
            for line in prepared.stderr.splitlines():
                if fullmatch(r"PYLOAD_PROFILE_PREPARE_FAILED=[A-Za-z_][A-Za-z0-9_]*", line):
                    print(line, flush=True)
            raise RuntimeError("Disposable pyLoad profile preparation failed")
        key = key_file.read_text()
        key_file.unlink()
        assert key.startswith("pl_")
        command = [INTERPRETER, EXECUTABLE, "--userdir", str(profile), "--tempdir", str(temp),
                   "--storagedir", str(downloads), "--pidfile", ""]
        webdav = os.getenv("PYLOAD_ISOLATED_WEBDAV_SMOKE") == "1"
        if webdav:
            from cryptography.fernet import Fernet
            assert os.getenv("PYLOAD_ISOLATED_PACKAGE_SMOKE") == "1"
            fixture_plugin = profile / "plugins" / "downloaders" / "FixtureManualDownload.py"
            fixture_plugin.parent.mkdir(parents=True, exist_ok=True)
            assert not fixture_plugin.exists()
            template = ROOT / "scripts/fixtures/FixtureManualDownload.py"
            if os.getenv("PYLOAD_ISOLATED_OCR_SMOKE") == "1":
                from app.local_text_ocr import recognize_local_text
                from synthetic_ocr_fixture import synthetic_samples
                # Choose a known benign generated text the actual installed
                # model can recognize confidently. The separate pyLoad
                # worker must recognize it again, without manual input.
                for known, encoded in synthetic_samples():
                    result = recognize_local_text(encoded, "image/png")
                    assert result is None or result == known
                    if result == known:
                        break
                else:
                    raise AssertionError("No high-confidence benign OCR fixture")
                import re
                plugin_text = template.read_text()
                plugin_text, count = re.subn(r'^FIXTURE_IMAGE_BASE64 = ".*"$',
                                             "FIXTURE_IMAGE_BASE64 = " + repr(encoded),
                                             plugin_text, flags=re.MULTILINE)
                assert count == 1
                plugin_text, count = re.subn(r'^FIXTURE_EXPECTED_ANSWER = ".*"$',
                                             "FIXTURE_EXPECTED_ANSWER = " + repr(known),
                                             plugin_text, flags=re.MULTILINE)
                assert count == 1
                fixture_plugin.write_text(plugin_text)
            else:
                shutil.copyfile(template, fixture_plugin)
            encryption_key = Fernet.generate_key().decode("ascii")
        else:
            encryption_key = None
        settings = Settings(database_url=f"sqlite:///{root / 'core.db'}",
                            api_token=secrets.token_urlsafe(32), data_dir=root,
                            output_dir=root / "core-output", max_concurrent_downloads=1,
                            aria2_rpc_port=16800, encryption_key=encryption_key, allow_private_targets=False,
                            allow_private_webdav_targets=webdav, allow_insecure_webdav=webdav,
                            pyload_isolated_candidate_worker=os.getenv("PYLOAD_ISOLATED_PACKAGE_SMOKE") == "1",
                            pyload_isolated_fixture_owner="admin" if webdav else None,
                            pyload_api_key=key, pyload_shared_root=downloads,
                            pyload_command=json.dumps(command))
        dual = os.getenv("NATIVE_DUAL_SERVICE_SMOKE") == "1"
        if dual:
            from dataclasses import replace
            assert not webdav and not settings.pyload_isolated_candidate_worker
            assert set(name for _, name in socket.if_nameindex()) == {"lo"}
            settings = replace(settings, cobalt_guarded_runtime=True)
        control = NativeServiceControl(settings, "pyload")
        manager = control.manager
        sessions = control.app.state.session_factory
        try:
            await control.verify_initial()
            if dual:
                await verify_dual_service_control(control)
                return
            # No global WebDAV settings: the owned fixture must use its encrypted
            # per-job delivery snapshot, never an administrator fallback.

            assert manager.settings_view("pyload")["settings"] == {"mode": "off"}
            await manager.apply("pyload")
            assert not listening(8000)
            print("FRESH_OFF=PASS", flush=True)
            result = await control.save_mode("pyload", {"mode": "always"})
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
                manual_url = "http://127.0.0.1:8000/core-candidate/manual/image"
                assert (await client.post(manual_url, json={})).status_code in (401, 403)
                invalid = await client.post(manual_url, json={}, headers={"X-API-Key": key})
                assert invalid.status_code == 400 and invalid.headers["Cache-Control"] == "no-store"
                print("ACTUAL_PYLOAD_PRIVATE_MANUAL_LISTENER=PASS", flush=True)
            child = manager.services["pyload"].process
            await asyncio.sleep(1)
            rss = next(line for line in Path(f"/proc/{child.pid}/status").read_text().splitlines()
                       if line.startswith("VmRSS:"))
            print("AUTHENTICATED_ACTUAL_PYLOAD_LOOPBACK=PASS", flush=True)
            print("IDLE_PROCESS_RSS_KIB=" + rss.split()[1], flush=True)
            assert (await control.save_mode("pyload", {"mode": "on-demand"}))["state"] == "stopped"
            await wait_closed()
            assert child.returncode is not None
            with sessions() as session:
                jobs = [Job(engine="generic", url="https://example.org/fixture", status="starting") for _ in range(2)]
                session.add_all(jobs)
                session.commit()
                ids = [job.id for job in jobs]
            if os.getenv("PYLOAD_ISOLATED_PACKAGE_SMOKE") == "1":
                await verify_package_handoff(root, manager, settings, sessions, control)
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
            assert (await control.save_mode("pyload", {"mode": "off"}))["state"] == "stopped"
            print("ACTUAL_PYLOAD_AUTHENTICATED_ADMIN_CONTROL=PASS", flush=True)
        finally:
            await control.close()
    print("PYLOAD_CANDIDATE_SMOKE=PASS", flush=True)


if __name__ == "__main__":
    asyncio.run(smoke())
