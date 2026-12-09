"""Lifecycle races, real subprocess teardown, and B-side API contract."""
import asyncio
import json
import socket
import sys
from dataclasses import replace

import pytest

from app.background_services import BackgroundServices, Service, ServiceState
from app.db import EngineSetting, Job


def test_service_state_rejects_invalid_transitions():
    service = Service()
    with pytest.raises(ValueError):
        service.transition(ServiceState.RUNNING)
    with pytest.raises(ValueError):
        service.transition("starting")
    service.transition(ServiceState.STARTING)
    service.transition(ServiceState.RUNNING)
    service.transition(ServiceState.STOPPING)
    service.transition(ServiceState.STOPPED)


def setup_service(client, settings, mode="on-demand", **options):
    sessions = client.app.state.session_factory
    with sessions() as session:
        session.add(EngineSetting(engine="cobalt", settings={"mode": mode}))
        jobs = [Job(engine="cobalt", url="https://example.org/a", status="starting") for _ in range(2)]
        session.add_all(jobs)
        session.commit()
        ids = [job.id for job in jobs]
    # A real loopback child answers readiness, writes a log, and is reaped.
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    script = "import http.server; print('daemon boot', flush=True); http.server.HTTPServer(('127.0.0.1', %d), http.server.SimpleHTTPRequestHandler).serve_forever()" % port
    config = replace(settings, cobalt_api_url=f"http://127.0.0.1:{port}",
                     cobalt_command=json.dumps([sys.executable, "-u", "-c", script]))
    return BackgroundServices(sessions, config, **options), ids


def set_mode(manager, mode):
    with manager.sessions() as session:
        session.get(EngineSetting, "cobalt").settings = {"mode": mode}
        session.commit()


def test_real_shared_process_grace_reuse_and_logs(client, settings):
    async def run():
        manager, ids = setup_service(client, settings, grace=.08)
        try:
            await manager.apply("cobalt")
            await asyncio.gather(*(manager.acquire("cobalt", job) for job in ids))
            service = manager.services["cobalt"]
            child = service.process
            assert manager.status("cobalt")["state"] == "running"
            with manager.sessions() as session:
                assert session.get(Job, ids[0]).progress == {"phase": "starting_service", "service": "cobalt", "state": "starting"}
            await manager.release("cobalt", ids[0])
            await asyncio.sleep(.12)
            assert child.returncode is None  # Other job still owns it.
            await manager.release("cobalt", ids[1])
            await manager.apply("cobalt")  # Same-mode autosave preserves grace.
            assert service.process is child
            await manager.acquire("cobalt", ids[0])
            assert service.process is child
            await manager.release("cobalt", ids[0])
            await asyncio.sleep(.2)
            assert child.returncode is not None
            assert manager.status("cobalt")["state"] == "stopped"
            with manager.sessions() as session:
                assert "daemon boot" not in session.get(Job, ids[0]).log_text
                assert "API ready" in session.get(Job, ids[0]).log_text
                assert "phase" not in session.get(Job, ids[0]).progress
        finally:
            await manager.close()
    asyncio.run(run())


def test_start_failure_specific_and_retryable(client, settings):
    async def run():
        manager, ids = setup_service(client, settings, readiness_timeout=.15)
        manager.settings = replace(manager.settings, cobalt_command=json.dumps([
            sys.executable, "-c", "print('diagnostic failure', flush=True); raise SystemExit(2)",
        ]))
        for _ in range(2):
            with pytest.raises(RuntimeError, match="cobalt service did not start"):
                await manager.acquire("cobalt", ids[0])
            assert manager.status("cobalt")["state"] == "stopped"
        with manager.sessions() as session:
            assert "diagnostic failure" not in session.get(Job, ids[0]).log_text
            assert "service did not start" in session.get(Job, ids[0]).log_text
        await manager.close()
    asyncio.run(run())


def test_off_never_starts_and_always_mode_transitions(client, settings):
    async def run():
        manager, ids = setup_service(client, settings, mode="off", grace=.02)
        with pytest.raises(RuntimeError, match="off"):
            await manager.acquire("cobalt", ids[0])
        assert manager.services["cobalt"].process is None
        assert ids[0] not in manager.services["cobalt"].logs
        with manager.sessions() as session:
            assert "phase" not in session.get(Job, ids[0]).progress
        set_mode(manager, "always")
        await manager.apply("cobalt")
        child = manager.services["cobalt"].process
        await asyncio.sleep(.05)
        assert child.returncode is None
        set_mode(manager, "on-demand")
        await manager.apply("cobalt")
        assert child.returncode is not None
        assert manager.services["cobalt"].process is None
        set_mode(manager, "off")
        await manager.apply("cobalt")
        await manager.close()
    asyncio.run(run())


def test_cancelled_wait_for_service_lock_clears_phase_and_subscriber(client, settings):
    async def run():
        manager, ids = setup_service(client, settings)
        service = manager.services["cobalt"]
        await service.lock.acquire()
        try:
            task = asyncio.create_task(manager.acquire("cobalt", ids[0]))
            await asyncio.sleep(0)
            assert ids[0] in service.logs
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert ids[0] not in service.logs
            assert ids[0] not in service.users
            with manager.sessions() as session:
                assert "phase" not in session.get(Job, ids[0]).progress
        finally:
            service.lock.release()
            await manager.close()
    asyncio.run(run())


def test_active_lease_survives_until_terminal(client, settings):
    async def run():
        manager, ids = setup_service(client, settings, grace=.03)
        await manager.acquire("cobalt", ids[0])
        with manager.sessions() as session:
            session.get(Job, ids[0]).status = "downloading"
            session.commit()
        await manager.reconcile()
        await asyncio.sleep(.08)
        assert manager.status("cobalt")["state"] == "running"
        with manager.sessions() as session:
            session.get(Job, ids[0]).status = "cancelled"
            session.commit()
        await manager.reconcile()
        await asyncio.sleep(.1)
        assert manager.status("cobalt")["state"] == "stopped"
        await manager.close()
    asyncio.run(run())


def test_stale_port_is_specific_and_can_recover(client, settings):
    async def run():
        manager, ids = setup_service(client, settings)
        _, host, port = manager.endpoint("cobalt")
        server = await asyncio.start_server(lambda r, w: w.close(), host, port)
        try:
            with pytest.raises(RuntimeError, match="occupied by an unowned or stale process"):
                await manager.acquire("cobalt", ids[0])
            assert manager.services["cobalt"].process is None
        finally:
            server.close()
            await server.wait_closed()
        await manager.acquire("cobalt", ids[0])
        await manager.close()
    asyncio.run(run())


def test_readiness_phase_precedes_wait_and_cancellation_reaps_child(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings)
        entered = asyncio.Event()

        async def not_ready(name):
            with manager.sessions() as session:
                assert session.get(Job, ids[0]).progress["phase"] == "starting_service"
            assert manager.status(name)["state"] == "starting"
            entered.set()
            await asyncio.Future()

        monkeypatch.setattr(manager, "ready", not_ready)
        task = asyncio.create_task(manager.acquire("cobalt", ids[0]))
        await entered.wait()
        child = manager.services["cobalt"].process
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert child.returncode is not None
        assert manager.status("cobalt")["state"] == "stopped"
        await manager.close()
    asyncio.run(run())


@pytest.mark.parametrize("revocation", ["off", "shutdown"])
def test_revocation_while_readiness_succeeds_reaps_child(client, settings, monkeypatch, revocation):
    async def run():
        manager, ids = setup_service(client, settings)
        child = None

        async def ready_after_revocation(name):
            nonlocal child
            child = manager.services[name].process
            if revocation == "off":
                set_mode(manager, "off")
            else:
                manager.closed = True
            return True

        monkeypatch.setattr(manager, "ready", ready_after_revocation)
        try:
            with pytest.raises(RuntimeError, match="start revoked"):
                await manager.acquire("cobalt", ids[0])
            assert child is not None and child.returncode is not None
            assert manager.services["cobalt"].process is None
            assert not manager.services["cobalt"].users
        finally:
            await manager.close()
    asyncio.run(run())


def test_close_retries_stop_if_idle_stop_is_cancelled(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings, grace=0)
        entered = asyncio.Event()

        class Process:
            pid = 987654
            returncode = None
            waits = 0

            def terminate(self):
                pass

            async def wait(self):
                self.waits += 1
                if self.waits == 1:
                    entered.set()
                    await asyncio.Future()
                self.returncode = 0
                return self.returncode

        child = Process()
        service = manager.services["cobalt"]
        service.process = child
        service.transition(ServiceState.STARTING)
        service.transition(ServiceState.RUNNING)
        monkeypatch.setattr("app.background_services.os.killpg", lambda pid, sig: None, raising=False)
        service.idle = asyncio.create_task(manager._idle_stop("cobalt", ids[0]))
        await asyncio.wait_for(entered.wait(), 2)
        await manager.close()
        assert child.waits == 2
        assert child.returncode == 0
        assert service.process is None
        assert service.state == ServiceState.STOPPED

    asyncio.run(run())


def test_stop_timeout_escalates_without_failing_completed_job(client, settings, monkeypatch):
    class StubbornProcess:
        returncode = None
        pid = 123
        killed = False

        def terminate(self):
            pass

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            if not self.killed:
                await asyncio.Future()
            return self.returncode

    async def run():
        manager, ids = setup_service(client, settings, stop_timeout=.02)
        child = StubbornProcess()
        manager.services["cobalt"].process = child
        # Exercise both platform paths without sending a real OS signal.
        monkeypatch.setattr("app.background_services.os.killpg", lambda pid, sig: child.kill() if sig == 9 else None, raising=False)
        with manager.sessions() as session:
            session.get(Job, ids[0]).status = "completed"
            session.commit()
        observed = []
        original = manager.phase

        def phase(*args):
            observed.append(args[-1])
            original(*args)

        monkeypatch.setattr(manager, "phase", phase)
        await manager._stop("cobalt", ids[0])
        assert child.killed
        assert observed == ["stopping_service", None]
        assert "forced termination" in manager.status("cobalt")["service_error"]
        with manager.sessions() as session:
            assert session.get(Job, ids[0]).status == "completed"
        await manager.close()
    asyncio.run(run())


def test_failed_cleanup_handle_cannot_bypass_readiness(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings)
        from types import SimpleNamespace
        service = manager.services["cobalt"]
        service.process = SimpleNamespace(returncode=None)
        service.transition(ServiceState.STARTING)
        service.transition(ServiceState.RUNNING)
        service.error = "Service stop failed"

        async def cannot_stop(*args):
            with manager.sessions() as session:
                assert session.get(Job, ids[0]).progress["phase"] == "starting_service"

        with monkeypatch.context() as patch:
            patch.setattr(manager, "_stop", cannot_stop)
            with pytest.raises(RuntimeError, match="service did not start: previous process"):
                await manager.acquire("cobalt", ids[0])
        assert not service.users
        with manager.sessions() as session:
            assert "phase" not in session.get(Job, ids[0]).progress
        service.process = None
        await manager.close()
    asyncio.run(run())

def test_child_does_not_inherit_core_credentials(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings)
        monkeypatch.setenv("APP_API_TOKEN", "synthetic-core-token")
        monkeypatch.setenv("APP_ENCRYPTION_KEY", "synthetic-core-key")
        monkeypatch.setenv("PYLOAD_API_KEY", "synthetic-daemon-key")
        original = json.loads(manager.settings.cobalt_command)
        original[-1] = ("import os; assert all(k not in os.environ for k in "
                        "('APP_API_TOKEN','APP_ENCRYPTION_KEY','PYLOAD_API_KEY')); "
                        + original[-1])
        manager.settings = replace(manager.settings, cobalt_command=json.dumps(original))
        try:
            await manager.acquire("cobalt", ids[0])
            assert manager.status("cobalt")["state"] == "running"
        finally:
            await manager.close()
    asyncio.run(run())


def test_pyload_requires_provisioned_key(client, settings):
    async def run():
        manager, ids = setup_service(client, settings)
        with manager.sessions() as session:
            session.add(EngineSetting(engine="pyload", settings={"mode": "always"}))
            session.commit()
        try:
            with pytest.raises(RuntimeError, match="owner-provisioned API key"):
                await manager.apply("pyload")
            assert manager.services["pyload"].process is None
        finally:
            await manager.close()
    asyncio.run(run())
