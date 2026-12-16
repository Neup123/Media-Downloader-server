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
            async with asyncio.timeout(5):
                while service.process is not None:
                    await asyncio.sleep(.02)
            assert child.returncode is not None
            assert manager.status("cobalt")["state"] == "stopped"
            with manager.sessions() as session:
                assert "daemon boot" not in session.get(Job, ids[0]).log_text
                assert "API ready" in session.get(Job, ids[0]).log_text
                assert "phase" not in session.get(Job, ids[0]).progress
        finally:
            await manager.close()
    asyncio.run(run())



def test_close_does_not_cancel_idle_stop_in_progress(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings, grace=.02)
        service = manager.services["cobalt"]
        entered = asyncio.Event()
        proceed = asyncio.Event()
        completed = asyncio.Event()
        original = manager._stop

        async def controlled_stop(name, job_id=None):
            if name == "cobalt" and job_id is not None:
                entered.set()
                await proceed.wait()
                await original(name, job_id)
                completed.set()
            else:
                await original(name, job_id)

        monkeypatch.setattr(manager, "_stop", controlled_stop)
        closing = None
        try:
            await manager.acquire("cobalt", ids[0])
            child = service.process
            await manager.release("cobalt", ids[0])
            await asyncio.wait_for(entered.wait(), 5)
            closing = asyncio.create_task(manager.close())
            await asyncio.sleep(0)
            assert not closing.done()
            proceed.set()
            await asyncio.wait_for(closing, 5)
            assert completed.is_set()
            assert child.returncode is not None
            assert service.process is None
            assert service.state == ServiceState.STOPPED
        finally:
            proceed.set()
            if closing is not None:
                await asyncio.gather(closing, return_exceptions=True)
            await manager.close()

    asyncio.run(run())


def test_interrupted_stop_reaped_before_new_boot(client, settings):
    async def run():
        manager, ids = setup_service(client, settings)
        service = manager.services["cobalt"]
        try:
            await manager.acquire("cobalt", ids[0])
            child = service.process
            async with service.lock:
                # Model cancellation after the stop transition but before
                # reaping. The retained real child must be reaped first.
                service.transition(ServiceState.STOPPING)
                await manager._start("cobalt")
            assert child.returncode is not None
            assert service.process is not child
            assert service.state == ServiceState.RUNNING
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


def test_custom_pyload_command_accepts_empty_pidfile_argument(client, settings):
    manager, _ = setup_service(client, settings)
    argv = ["pyload", "--pidfile", "", "--storagedir", "/tmp/example"]
    manager.settings = replace(manager.settings, pyload_command=json.dumps(argv))
    assert manager.command("pyload") == argv


@pytest.mark.parametrize("argv", [[], [""], [None], ["pyload", 42],
                                  ["pyload", "\x00"], ["pyload\x00"]])
def test_custom_service_command_rejects_invalid_executable_or_arguments(client, settings, argv):
    manager, _ = setup_service(client, settings)
    manager.settings = replace(manager.settings, pyload_command=json.dumps(argv))
    with pytest.raises(ValueError):
        manager.command("pyload")


@pytest.mark.parametrize("changes", [{}, {"cobalt_guarded_runtime": True, "allow_private_targets": True},
                                    {"cobalt_guarded_runtime": True, "cobalt_api_url": "http://127.0.0.1:9002"}])
def test_native_cobalt_requires_explicit_guarded_candidate(client, settings, changes):
    async def run():
        manager, ids = setup_service(client, settings)
        manager.settings = replace(settings, **changes)
        try:
            with pytest.raises(RuntimeError, match="explicit guarded candidate runtime"):
                await manager.acquire("cobalt", ids[0])
            assert manager.services["cobalt"].process is None
            assert manager.services["cobalt"].cobalt_key is None
        finally:
            await manager.close()
    asyncio.run(run())


def inspection_fixture(manager, monkeypatch):
    # The existing real-loopback child is only a lifecycle fixture. No
    # provider call or production capability is enabled by these tests.
    from uuid import uuid4
    monkeypatch.setattr(manager, "cobalt_candidate_allowed", lambda: True)
    start = manager._start

    async def start_fixture(name):
        await start(name)
        service = manager.services[name]
        if not service.cobalt_key:
            service.cobalt_key = str(uuid4())

    monkeypatch.setattr(manager, "_start", start_fixture)


def test_inspection_is_not_reconciled_as_a_missing_job_and_shares_idle_grace(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings, grace=.04)
        inspection_fixture(manager, monkeypatch)
        entered, finish = asyncio.Event(), asyncio.Event()

        async def probe(**kwargs):
            entered.set()
            await finish.wait()
            return ("photo", "video")

        monkeypatch.setattr("app.adapters.cobalt_tunnel.inspect_cobalt_post", probe)
        source = "https://www.instagram.com/p/ABC_123/"
        try:
            await manager.acquire("cobalt", ids[0])
            service = manager.services["cobalt"]
            child = service.process
            task = asyncio.create_task(manager.inspect_cobalt(source))
            await asyncio.wait_for(entered.wait(), 3)
            assert service.has_leases and service.inspection is not None
            assert service.users == {ids[0]}
            with pytest.raises(RuntimeError, match="inspection unavailable"):
                await manager.inspect_cobalt(source)
            await manager.reconcile()
            await manager.release("cobalt", ids[0])
            await asyncio.sleep(.1)
            assert child.returncode is None and not service.users
            assert service.inspection is not None
            finish.set()
            assert await task == ("photo", "video")
            assert service.inspection is None
            await asyncio.sleep(.15)
            assert child.returncode is not None
            assert service.state == ServiceState.STOPPED
        finally:
            finish.set()
            await manager.close()
    asyncio.run(run())


def test_off_revokes_inspection_before_result_and_releases_process(client, settings, monkeypatch):
    async def run():
        manager, _ = setup_service(client, settings)
        inspection_fixture(manager, monkeypatch)
        entered, finish = asyncio.Event(), asyncio.Event()

        async def probe(**kwargs):
            entered.set()
            await finish.wait()
            return (None,)

        monkeypatch.setattr("app.adapters.cobalt_tunnel.inspect_cobalt_post", probe)
        source = "https://www.instagram.com/p/ABC_123/"
        try:
            task = asyncio.create_task(manager.inspect_cobalt(source))
            await asyncio.wait_for(entered.wait(), 3)
            service = manager.services["cobalt"]
            child = service.process
            await manager.save_mode("cobalt", {"mode": "off"})
            assert service.inspection is None and child.returncode is not None
            finish.set()
            with pytest.raises(RuntimeError, match="inspection revoked"):
                await task
            with pytest.raises(RuntimeError, match="inspection unavailable"):
                await manager.inspect_cobalt(source)
            assert service.process is None
        finally:
            finish.set()
            await manager.close()
    asyncio.run(run())


def test_cancelled_inspection_releases_lease_without_job_writes(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings, grace=.02)
        inspection_fixture(manager, monkeypatch)
        entered = asyncio.Event()

        async def probe(**kwargs):
            entered.set()
            await asyncio.Future()

        monkeypatch.setattr("app.adapters.cobalt_tunnel.inspect_cobalt_post", probe)
        try:
            task = asyncio.create_task(manager.inspect_cobalt("https://www.instagram.com/p/ABC_123/"))
            await asyncio.wait_for(entered.wait(), 3)
            service = manager.services["cobalt"]
            child = service.process
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert service.inspection is None and not service.users
            await asyncio.sleep(.15)
            assert child.returncode is not None
            with manager.sessions() as session:
                for job_id in ids:
                    job = session.get(Job, job_id)
                    assert "phase" not in job.progress
                    assert not job.log_text
        finally:
            await manager.close()
    asyncio.run(run())


def test_inspection_rejects_disabled_or_non_post_before_start(client, settings, monkeypatch):
    async def run():
        manager, _ = setup_service(client, settings, mode="off")
        inspection_fixture(manager, monkeypatch)
        try:
            for source in ("https://www.instagram.com/p/ABC_123/",
                           "https://www.youtube.com/playlist?list=PL123"):
                with pytest.raises(RuntimeError, match="inspection unavailable"):
                    await manager.inspect_cobalt(source)
            assert manager.services["cobalt"].process is None
            assert manager.services["cobalt"].inspection is None
        finally:
            await manager.close()
    asyncio.run(run())


def test_shutdown_revokes_inspection_and_reaps_child(client, settings, monkeypatch):
    async def run():
        manager, _ = setup_service(client, settings)
        inspection_fixture(manager, monkeypatch)
        entered, finish = asyncio.Event(), asyncio.Event()

        async def probe(**kwargs):
            entered.set()
            await finish.wait()
            return (None,)

        monkeypatch.setattr("app.adapters.cobalt_tunnel.inspect_cobalt_post", probe)
        source = "https://www.instagram.com/p/ABC_123/"
        task = asyncio.create_task(manager.inspect_cobalt(source))
        try:
            await asyncio.wait_for(entered.wait(), 3)
            service = manager.services["cobalt"]
            child = service.process
            await manager.close()
            assert service.inspection is None
            assert child.returncode is not None
            finish.set()
            with pytest.raises(RuntimeError, match="inspection revoked"):
                await task
            with pytest.raises(RuntimeError, match="inspection unavailable"):
                await manager.inspect_cobalt(source)
        finally:
            finish.set()
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await manager.close()
    asyncio.run(run())

def test_pyload_binding_uses_canonical_owner_and_live_lease(client, settings, monkeypatch):
    from types import SimpleNamespace
    from app.job_states import transition_job, JobStatus
    monkeypatch.setattr("app.engine_gate.pyload_isolated_worker_allowed", lambda _: True)
    async def run():
        manager = BackgroundServices(client.app.state.session_factory, replace(settings, pyload_api_key="pl_fixture_only"))
        with manager.sessions() as session:
            session.add(EngineSetting(engine="pyload", settings={"mode": "always"}))
            jobs = [Job(engine="pyload", url="https://example.org/same", status="starting", owner_id=owner)
                    for owner in ("alice", "bob", None)]
            session.add_all(jobs)
            session.commit()
            alice, bob, unowned = [job.id for job in jobs]
        service = manager.services["pyload"]
        service.transition(ServiceState.STARTING)
        service.transition(ServiceState.RUNNING)
        original = SimpleNamespace(returncode=None)
        service.process = original
        service.users.update((alice, bob, unowned))
        first = (7, 9, "core-" + "a" * 32)
        second = (8, 10, "core-" + "b" * 32)
        await manager.bind_pyload_package(alice, first)
        assert await manager.owned_pyload_package(alice, "alice") == first
        assert await manager.owned_pyload_package(alice, "bob") is None
        assert await manager.owned_pyload_package(bob, "bob") is None
        with pytest.raises(RuntimeError, match="Duplicate"):
            await manager.bind_pyload_package(bob, first)
        await manager.bind_pyload_package(bob, second)
        await manager.bind_pyload_package(unowned, (11, 12, "core-" + "c" * 32))
        assert await manager.owned_pyload_package(unowned, None) is None
        assert await manager.owned_pyload_package(unowned, "alice") is None
        with manager.sessions() as session:
            job = session.get(Job, alice)
            job.cancel_requested = True
            session.commit()
        assert await manager.owned_pyload_package(alice, "alice") is None
        await manager.bind_pyload_package(alice, None)
        assert alice not in service.pyload_bindings
        assert await manager.owned_pyload_package(bob, "bob") == second
        service.process = SimpleNamespace(returncode=None)
        assert await manager.owned_pyload_package(bob, "bob") is None
        service.process = original
        with manager.sessions() as session:
            transition_job(session.get(Job, bob), JobStatus.CANCELLED)
            session.commit()
        assert await manager.owned_pyload_package(bob, "bob") is None
        await manager.release("pyload", bob)
        assert bob not in service.pyload_bindings
        service.process = None
        await manager._stop("pyload")
        assert not service.pyload_bindings
        await manager.close()
    asyncio.run(run())

def test_pyload_manual_bridge_owner_replay_and_revocation(client, settings, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr("app.engine_gate.pyload_isolated_worker_allowed", lambda _: True)
    calls = []
    task = {"task_id": 41, "image_mime": "image/png", "image_base64": "fixture",
            "seconds_remaining": 60}

    async def read(**kwargs):
        calls.append(("read", kwargs))
        return dict(task)

    async def answer(**kwargs):
        calls.append(("answer", kwargs))
        return True

    monkeypatch.setattr("app.adapters.pyload_candidate.read_manual_image", read)
    monkeypatch.setattr("app.adapters.pyload_candidate.submit_manual_answer", answer)

    async def run():
        manager = BackgroundServices(client.app.state.session_factory, replace(settings, pyload_api_key="pl_fixture_only"))
        with manager.sessions() as session:
            session.add(EngineSetting(engine="pyload", settings={"mode": "always"}))
            jobs = [Job(engine="pyload", url="https://example.org/same", status="starting", owner_id=o)
                    for o in ("alice", "bob")]
            session.add_all(jobs)
            session.commit()
            alice, bob = [job.id for job in jobs]
        service = manager.services["pyload"]
        service.transition(ServiceState.STARTING)
        service.transition(ServiceState.RUNNING)
        service.process = SimpleNamespace(returncode=None)
        service.users.update((alice, bob))
        first = (7, 9, "core-" + "a" * 32)
        await manager.bind_pyload_package(alice, first)
        assert await manager.read_pyload_manual_task(alice, "bob") is None
        assert await manager.read_pyload_manual_task(bob, "bob") is None
        assert not calls
        view = await manager.read_pyload_manual_task(alice, "alice")
        assert set(view) == {"verification_id", "image_mime", "image_base64", "seconds_remaining"}
        token = view["verification_id"]
        assert (await manager.read_pyload_manual_task(alice, "alice"))["verification_id"] == token
        assert not await manager.answer_pyload_manual_task(alice, "bob", token, "human")
        assert not await manager.answer_pyload_manual_task(alice, "alice", token, "")
        assert sorted(await asyncio.gather(*(manager.answer_pyload_manual_task(alice, "alice", token, "human")
                                             for _ in range(2)))) == [False, True]
        submits = [kw for name, kw in calls if name == "answer"]
        assert len(submits) == 1 and submits[0]["task_id"] == 41 and submits[0]["identity"] == first
        assert await manager.read_pyload_manual_task(alice, "alice") is None
        task["task_id"] = 42
        new = await manager.read_pyload_manual_task(alice, "alice")
        assert new["verification_id"] != token
        assert not await manager.answer_pyload_manual_task(alice, "alice", token, "human")
        with manager.sessions() as session:
            session.get(Job, alice).cancel_requested = True
            session.commit()
        assert not await manager.answer_pyload_manual_task(alice, "alice", new["verification_id"], "human")
        await manager.bind_pyload_package(alice, None)
        assert alice not in service.pyload_manual_tasks
        service.process = None
        await manager.close()

    asyncio.run(run())


def test_private_process_is_exclusive_and_never_implicitly_restarted(client, settings, monkeypatch):
    from pathlib import Path
    from app.adapters.cobalt_cookies import translate_cookie_export
    POST = "https://www.instagram.com/p/ABC_123/"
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
        payload = translate_cookie_export(POST, b"# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tfixture\tsynthetic=value\n")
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


def test_private_preview_exclusive_cleanup_and_no_job_identity(client, settings, monkeypatch):
    from pathlib import Path
    from app.adapters.cobalt_cookies import translate_cookie_export
    url = "https://www.instagram.com/p/ABC_123/"
    async def run():
        manager, ids = setup_service(client, settings, grace=.05)
        service = manager.services["cobalt"]
        monkeypatch.setattr(manager, "cobalt_candidate_allowed", lambda: True)
        start = manager._start
        async def fixture_start(name, **kwargs):
            await start(name, **kwargs)
            if not service.cobalt_key:
                manager._new_cobalt_key(service)
        monkeypatch.setattr(manager, "_start", fixture_start)
        entered, finish = asyncio.Event(), asyncio.Event()
        async def probe(**kwargs):
            assert service.cobalt_private.claim is service.inspection
            assert not service.users
            entered.set()
            await finish.wait()
            return ("photo",)
        monkeypatch.setattr("app.adapters.cobalt_tunnel.inspect_cobalt_post", probe)
        payload = translate_cookie_export(url, b"# Netscape HTTP Cookie File\n.instagram.com\tTRUE\t/\tTRUE\t0\tfixture\tdummy\n")
        try:
            task = asyncio.create_task(manager.inspect_cobalt(url, cookie_payload=payload))
            await asyncio.wait_for(entered.wait(), 10)
            child = service.process
            private_path = Path(service.cobalt_private.directory.name)
            await manager.reconcile()
            assert child.returncode is None and private_path.exists()
            with pytest.raises(RuntimeError):
                await manager.inspect_cobalt(url)
            waiting = asyncio.create_task(manager.acquire("cobalt", ids[0]))
            await asyncio.sleep(.2)
            assert not waiting.done()
            finish.set()
            assert await asyncio.wait_for(task, 10) == ("photo",)
            assert not private_path.exists() and child.returncode is not None
            await asyncio.wait_for(waiting, 10)
            assert service.cobalt_private is None and service.process is not child
            await manager.release("cobalt", ids[0])
        finally:
            await manager.close()
    asyncio.run(run())


@pytest.mark.parametrize("prediction", ["AB12", None])
def test_local_text_attempt_is_bound_once_and_preserves_manual_fallback(client, settings, monkeypatch, prediction):
    from types import SimpleNamespace
    monkeypatch.setattr("app.engine_gate.pyload_isolated_worker_allowed", lambda _: True)
    calls, inferred = [], []
    task = {"task_id": 41, "image_mime": "image/png", "image_base64": "synthetic",
            "seconds_remaining": 60}

    async def read(**kwargs):
        return dict(task)

    async def answer(**kwargs):
        calls.append(kwargs)
        return True

    def recognize(encoded, mime):
        inferred.append((encoded, mime))
        return prediction

    monkeypatch.setattr("app.adapters.pyload_candidate.read_manual_image", read)
    monkeypatch.setattr("app.adapters.pyload_candidate.submit_manual_answer", answer)
    monkeypatch.setattr("app.local_text_ocr.recognize_local_text", recognize)

    async def run():
        manager = BackgroundServices(client.app.state.session_factory, replace(settings, pyload_api_key="pl_fixture_only"))
        with manager.sessions() as session:
            session.add(EngineSetting(engine="pyload", settings={"mode": "always"}))
            job = Job(engine="pyload", url="https://example.org/fixture", status="starting", owner_id="alice")
            session.add(job)
            session.commit()
            job_id = job.id
        service = manager.services["pyload"]
        service.transition(ServiceState.STARTING)
        service.transition(ServiceState.RUNNING)
        service.process = SimpleNamespace(returncode=None)
        service.users.add(job_id)
        identity = (7, 9, "core-" + "a" * 32)
        await manager.bind_pyload_package(job_id, identity)
        assert await manager.pyload_wait_deadline(job_id, "bob") is None
        assert not inferred and not calls
        deadline = await manager.pyload_wait_deadline(job_id, "alice")
        assert len(inferred) == 1
        if prediction:
            assert deadline is None
            assert len(calls) == 1 and calls[0]["answer"] == prediction
            assert calls[0]["identity"] == identity and calls[0]["task_id"] == 41
            assert await manager.read_pyload_manual_task(job_id, "alice") is None
        else:
            assert deadline is not None and not calls
            view = await manager.read_pyload_manual_task(job_id, "alice")
            assert view is not None
            assert await manager.pyload_wait_deadline(job_id, "alice") is not None
            assert len(inferred) == 1
            assert await manager.answer_pyload_manual_task(job_id, "alice", view["verification_id"], "human")
            assert calls[-1]["answer"] == "human"
        task["task_id"] = 42
        assert await manager.pyload_wait_deadline(job_id, "alice") is not None
        assert len(inferred) == 1 and len(calls) == 1
        await manager.bind_pyload_package(job_id, None)
        service.process = None
        await manager.close()

    asyncio.run(run())


def test_reconcile_rechecks_mode_after_waiting_for_service_lock(client, settings, monkeypatch):
    async def run():
        manager, _ = setup_service(client, settings, mode="always")
        service = manager.services["cobalt"]
        starts = []

        async def record_start(name):
            starts.append(name)

        monkeypatch.setattr(manager, "_start", record_start)
        await service.lock.acquire()
        try:
            task = asyncio.create_task(manager.reconcile())
            await asyncio.sleep(0)
            assert not task.done()
            set_mode(manager, "on-demand")
        finally:
            service.lock.release()
        try:
            await asyncio.wait_for(task, 5)
            assert starts == []
            assert service.process is None
        finally:
            await manager.close()

    asyncio.run(run())


def test_reconcile_retries_retained_process_after_off_stop_failure(client, settings, monkeypatch):
    async def run():
        manager, ids = setup_service(client, settings)
        service = manager.services["cobalt"]
        original = manager._stop
        attempts = []

        async def fail_once(name, job_id=None):
            if name == "cobalt":
                attempts.append(name)
                if len(attempts) == 1:
                    service.error = "Service stop failed: fixture"
                    return
            await original(name, job_id)

        try:
            await manager.acquire("cobalt", ids[0])
            child = service.process
            monkeypatch.setattr(manager, "_stop", fail_once)
            await manager.save_mode("cobalt", {"mode": "off"})
            assert service.process is child
            assert child.returncode is None
            await manager.reconcile()
            assert attempts == ["cobalt", "cobalt"]
            assert child.returncode is not None
            assert service.process is None
            assert not service.users
            assert not service.logs
            assert manager.mode("cobalt") == "off"
            await manager.reconcile()
            assert len(attempts) == 2
        finally:
            await manager.close()

    asyncio.run(run())

