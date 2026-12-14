"""Mocked REST boundary/ownership tests; real pinned service tested separately."""
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.adapters.pyload_candidate import run_pyload_candidate
from app.engine_failures import EngineFailure

SOURCE = "https://example.org/owned-fixture.bin"
DATA = b"synthetic authorized file"


class Fixture:
    def __init__(self, root, fault=None):
        self.root = root
        self.fault = fault
        self.label = None
        self.dest = 0
        self.deleted = False
        self.calls = []
        self.polls = 0

    def handle(self, request):
        assert request.headers["X-API-Key"] == "pl_fixture_only"
        route = request.url.path.rsplit("/", 1)[-1]
        self.calls.append(route)
        if route == "add_package":
            body = json.loads(request.content)
            assert body["dest"] == 0 and body["links"] == [SOURCE]
            self.label = body["name"]
            (self.root / self.label).mkdir()
            (self.root / self.label / "fixture.bin").write_bytes(DATA)
            return httpx.Response(200, json=7)
        if route == "get_package_data":
            assert request.url.params["package_id"] == "7"
            if self.dest:
                self.polls += 1
            name = "fixture.bin"
            if self.fault == "filename" and self.dest:
                name = "../outside"
            row = {"fid": 9, "package_id": 7, "name": name, "url": SOURCE,
                   "size": len(DATA) + (1 if self.fault == "size" else 0),
                   "status": 3 if not self.dest or self.polls == 1 else 0}
            if self.fault == "manual-wait" and self.dest and self.polls <= 2:
                row["status"] = 3
            if self.fault in {"failed", "failed-extra", "failed-replaced", "failed-cleanup"} and self.dest:
                row["status"] = 8
            if self.fault == "wrong-fid" and self.dest:
                row["fid"] = 10
            return httpx.Response(200, json={"pid": 7, "name": self.label,
                "folder": "some-other-package" if self.fault == "folder" else self.label,
                "dest": self.dest, "links": [row, row] if self.fault == "multiple" else [row]})
        if route == "attach":
            assert request.url.path == "/core-candidate/manual/attach"
            assert self.dest == 0
            assert json.loads(request.content) == {"package_id": 7, "file_id": 9, "label": self.label}
            return httpx.Response(200, json={"attached": self.fault != "attach-denied"})
        if route == "push_to_queue":
            assert json.loads(request.content) == {"package_id": 7}
            self.dest = 1
            if self.fault == "failed-extra":
                (self.root / self.label / "unknown.bin").write_bytes(b"foreign fixture")
            if self.fault == "symlink":
                target = self.root / self.label / "fixture.bin"
                target.unlink()
                target.symlink_to(self.root / "outside")
                (self.root / "outside").write_bytes(DATA)
            return httpx.Response(200, content=b"null", headers={"Content-Type": "application/json"})
        if route == "delete_packages":
            assert json.loads(request.content) == {"package_ids": [7]}
            self.deleted = self.fault not in {"cleanup", "failed-cleanup"}
            if self.deleted:
                folder = self.root / self.label
                if self.fault == "already-removed":
                    (folder / "fixture.bin").unlink()
                    folder.rmdir()
                elif self.fault in {"source-replaced", "failed-replaced"}:
                    (folder / "fixture.bin").rename(self.root / "original.bin")
                    (folder / "fixture.bin").write_bytes(DATA)
                elif self.fault == "extra-file":
                    (folder / "unrelated.bin").write_bytes(b"not owned by handoff")
            return httpx.Response(200, content=b"null", headers={"Content-Type": "application/json"})
        if route in {"get_queue", "get_collector"}:
            return httpx.Response(200, json=[] if self.deleted else [{"pid": 7}])
        raise AssertionError(route)


def exercise(tmp_path, fault=None, cancel=False, **kwargs):
    shared = tmp_path / "shared"
    shared.mkdir()
    work = tmp_path / "work"
    fixture = Fixture(shared, fault)
    logs = []
    async def log(msg):
        logs.append(msg)
    async def progress(_):
        pass
    progress_callback = kwargs.pop("on_progress", progress)
    async def cancelled():
        return cancel and fixture.dest == 1
    async def run():
        return await run_pyload_candidate(url=SOURCE, api_url="http://127.0.0.1:8000",
            api_key="pl_fixture_only", shared_root=shared, workdir=work, on_progress=progress_callback,
            on_log=log, is_cancelled=cancelled, poll_interval=0,
            transport=httpx.MockTransport(fixture.handle), **kwargs)
    return fixture, work, logs, run


def test_single_owned_package_handoff(tmp_path):
    fixture, work, logs, run = exercise(tmp_path)
    assert asyncio.run(run()) == [work / "fixture.bin"]
    assert (work / "fixture.bin").read_bytes() == DATA
    assert fixture.deleted and fixture.calls.count("add_package") == 1
    assert fixture.calls.count("push_to_queue") == 1
    assert fixture.calls.count("delete_packages") == 1
    assert not list(work.glob("*.part"))
    assert not (fixture.root / fixture.label).exists()
    assert not any("pl_fixture" in message or SOURCE in message for message in logs)


@pytest.mark.parametrize("fault", ["size", "filename", "symlink", "failed", "wrong-fid", "multiple", "cleanup"])
def test_failed_package_never_publishes_files(tmp_path, fault):
    fixture, work, logs, run = exercise(tmp_path, fault)
    with pytest.raises(EngineFailure):
        asyncio.run(run())
    assert not list(work.iterdir())
    if fault != "cleanup":
        assert fixture.deleted
    if fault == "multiple":
        assert "push_to_queue" not in fixture.calls


def test_wrong_folder_never_starts_or_deletes_unowned_package(tmp_path):
    fixture, work, _, run = exercise(tmp_path, "folder")
    with pytest.raises(EngineFailure):
        asyncio.run(run())
    assert fixture.calls == ["add_package", "get_package_data"]
    assert not list(work.iterdir())


def test_cancellation_removes_owned_package(tmp_path):
    fixture, work, _, run = exercise(tmp_path, cancel=True)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run())
    assert fixture.deleted
    assert not list(work.iterdir())


def test_daemon_already_removed_source_is_valid(tmp_path):
    fixture, work, _, run = exercise(tmp_path, "already-removed")
    assert asyncio.run(run()) == [work / "fixture.bin"]
    assert not (fixture.root / fixture.label).exists()


@pytest.mark.parametrize("fault", ["extra-file", "source-replaced"])
def test_source_cleanup_refuses_unknown_entries(tmp_path, fault):
    fixture, work, _, run = exercise(tmp_path, fault)
    with pytest.raises(EngineFailure):
        asyncio.run(run())
    assert fixture.deleted
    assert not list(work.iterdir())
    assert (fixture.root / fixture.label / "fixture.bin").read_bytes() == DATA
    other = fixture.root / fixture.label / "unrelated.bin" if fault == "extra-file" else fixture.root / "original.bin"
    assert other.is_file()


def test_completed_source_cleanup_leaves_other_package_alone(tmp_path):
    fixture, work, _, run = exercise(tmp_path)
    foreign = fixture.root / "other-package"
    foreign.mkdir()
    (foreign / "other.bin").write_bytes(b"other")
    assert asyncio.run(run()) == [work / "fixture.bin"]
    assert (foreign / "other.bin").read_bytes() == b"other"
    assert not (fixture.root / fixture.label).exists()


def test_candidate_worker_never_admitted_by_production_env(monkeypatch, tmp_path):
    from app.config import Settings
    from app.engine_gate import pyload_isolated_worker_allowed
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYLOAD_ISOLATED_CANDIDATE_WORKER", "true")
    monkeypatch.setenv("PYLOAD_ISOLATED_FIXTURE_OWNER", "admin")
    monkeypatch.setenv("PYLOAD_API_KEY", "pl_fixture_only")
    monkeypatch.setenv("PYLOAD_SHARED_ROOT", str(tmp_path))
    monkeypatch.setenv("PYLOAD_COMMAND", '["pyload"]')
    settings = Settings.from_env()
    assert not settings.pyload_isolated_candidate_worker
    assert settings.pyload_isolated_fixture_owner is None
    assert not pyload_isolated_worker_allowed(settings)


def test_internal_dispatch_requires_explicit_mode_and_isolation(monkeypatch, tmp_path):
    from dataclasses import replace
    from app.config import Settings
    from app.db import EngineSetting, initialize_database, make_engine, make_session_factory
    from app.engine_gate import engine_permitted, pyload_candidate_permitted, pyload_isolated_worker_allowed
    settings = replace(Settings.from_env(), database_url=f"sqlite:///{tmp_path / 'gate.db'}",
                       pyload_isolated_candidate_worker=True, allow_private_targets=False,
                       pyload_api_key="pl_fixture_only", pyload_shared_root=tmp_path,
                       pyload_command='["pyload"]')
    # A configured candidate is insufficient on an ordinary network namespace.
    monkeypatch.setattr("socket.if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    assert not pyload_isolated_worker_allowed(settings)
    engine = make_engine(settings.database_url)
    initialize_database(engine)
    try:
        with make_session_factory(engine)() as session:
            assert not engine_permitted(session, "pyload")
            assert not pyload_candidate_permitted(session, settings)
            session.add(EngineSetting(engine="pyload", settings={"mode": "on-demand"}))
            session.commit()
            assert not pyload_candidate_permitted(session, settings)
            monkeypatch.setattr("app.engine_gate.pyload_isolated_worker_allowed", lambda _: True)
            assert pyload_candidate_permitted(session, settings)
            assert not engine_permitted(session, "pyload")
            session.get(EngineSetting, "pyload").settings = {"mode": "off"}
            session.commit()
            assert not pyload_candidate_permitted(session, settings)
    finally:
        engine.dispose()


@pytest.mark.parametrize("fault,cancel", [("failed", False), (None, True), ("size", False)])
def test_failed_or_cancelled_exact_owned_source_is_reclaimed(tmp_path, fault, cancel):
    fixture, work, logs, run = exercise(tmp_path, fault, cancel)
    foreign = fixture.root / "other-package"
    foreign.mkdir()
    (foreign / "other.bin").write_bytes(b"other")
    with pytest.raises(asyncio.CancelledError if cancel else EngineFailure):
        asyncio.run(run())
    assert fixture.deleted
    assert not (fixture.root / fixture.label).exists()
    assert (foreign / "other.bin").read_bytes() == b"other"
    assert not list(work.iterdir())


@pytest.mark.parametrize("fault", ["failed-extra", "failed-replaced", "failed-cleanup", "symlink", "wrong-fid"])
def test_failed_source_cleanup_preserves_unconfirmed_files(tmp_path, fault):
    fixture, work, logs, run = exercise(tmp_path, fault)
    with pytest.raises(EngineFailure):
        asyncio.run(run())
    assert not list(work.iterdir())
    assert (fixture.root / fixture.label / "fixture.bin").exists()
    assert any("cleanup could not be verified" in line or "retained residual files" in line for line in logs)
    if fault == "failed-extra":
        assert (fixture.root / fixture.label / "unknown.bin").read_bytes() == b"foreign fixture"
    elif fault == "failed-replaced":
        assert (fixture.root / "original.bin").read_bytes() == DATA
    elif fault == "symlink":
        assert (fixture.root / "outside").read_bytes() == DATA

@pytest.mark.parametrize("fault,cancel", [(None, False), ("failed", False), (None, True), ("multiple", False)])
def test_verified_identity_bound_before_queue_and_revoked_before_cleanup(tmp_path, fault, cancel):
    events = []
    async def binding(identity):
        if identity is not None:
            assert fixture.calls == ["add_package", "get_package_data"]
            assert identity == (7, 9, fixture.label)
        else:
            assert "delete_packages" not in fixture.calls
        events.append(identity)
    fixture, _, _, run = exercise(tmp_path, fault, cancel, on_owned_package=binding)
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(run())
    elif fault:
        with pytest.raises(EngineFailure):
            asyncio.run(run())
    else:
        asyncio.run(run())
    assert events == ([] if fault == "multiple" else [(7, 9, fixture.label), None])


@pytest.mark.parametrize("fail_at", ["register", "revoke"])
def test_binding_failure_does_not_skip_owned_cleanup(tmp_path, fail_at):
    events = []
    async def binding(identity):
        events.append(identity)
        if (identity is None) == (fail_at == "revoke"):
            raise RuntimeError("fixture binding failure")
    fixture, work, _, run = exercise(tmp_path, on_owned_package=binding)
    with pytest.raises(RuntimeError, match="fixture binding failure"):
        asyncio.run(run())
    assert events[0] == (7, 9, fixture.label)
    assert events[-1] is None
    assert fixture.deleted
    assert not list(work.iterdir())
    assert not (fixture.root / fixture.label).exists()
    if fail_at == "register":
        assert "push_to_queue" not in fixture.calls

@pytest.mark.parametrize("configured_owner,job_owner,webdav,source", [
    (None, "alice", True, "http://192.0.0.9:12345/fixture.bin"),
    ("alice", "bob", True, "http://192.0.0.9:12345/fixture.bin"),
    ("alice", None, True, "http://192.0.0.9:12345/fixture.bin"),
    ("alice", "alice", False, "http://192.0.0.9:12345/fixture.bin"),
    ("alice", "alice", True, "https://example.test/fixture.bin"),
])
def test_isolated_worker_rejects_nonfixture_owners_and_sources(
        client, settings, monkeypatch, configured_owner, job_owner, webdav, source):
    from dataclasses import replace
    from app.db import Job
    from app.worker import JobWorker
    # Exercise the actual early worker admission after simulating the
    # namespace gate. The real namespace is checked in Docker CI.
    monkeypatch.setattr("app.worker.pyload_candidate_permitted", lambda *_: True)
    async def forbidden(*args, **kwargs):
        pytest.fail("nonfixture job reached service acquisition")
    monkeypatch.setattr("app.background_services.BackgroundServices.acquire", forbidden)
    worker = JobWorker(client.app.state.session_factory, replace(
        settings, pyload_isolated_fixture_owner=configured_owner,
        allow_private_webdav_targets=webdav, allow_insecure_webdav=webdav,
    ))
    with worker.session_factory() as session:
        job = Job(engine="pyload", url=source, status="queued", owner_id=job_owner)
        session.add(job)
        session.commit()
        job_id = job.id
    async def run():
        try:
            await worker._execute(job_id)
            with worker.session_factory() as session:
                assert session.get(Job, job_id).status == "failed"
        finally:
            await worker.services.close()
    asyncio.run(run())


@pytest.mark.parametrize("expire", [False, True])
def test_manual_wait_progress_resume_or_expiry_cleans_owned_package(tmp_path, expire):
    from app.engine_failures import EngineFailureKind
    from app.user_failures import user_failure_reason
    observed = []
    polls = []
    async def progress(data):
        observed.append(data)
    async def wait(was_waiting):
        polls.append(was_waiting)
        if not was_waiting:
            return 2000000000.0
        if expire:
            raise EngineFailure(EngineFailureKind.CAPTCHA_TIMEOUT, "synthetic expiry")
        return None
    fixture, work, _, run = exercise(
        tmp_path, "manual-wait", on_manual_wait=wait, on_progress=progress)
    if expire:
        with pytest.raises(EngineFailure) as caught:
            asyncio.run(run())
        assert user_failure_reason(caught.value).value == "captcha_timeout"
        assert not list(work.iterdir())
    else:
        assert asyncio.run(run()) == [work / "fixture.bin"]
        assert observed[1]["state"] == "downloading"
        assert "verification_expires_at" not in observed[1]
    assert fixture.calls.index("attach") < fixture.calls.index("push_to_queue")
    assert polls == [False, True]
    assert observed[0]["state"] == "captcha-waiting"
    assert observed[0]["verification_expires_at"] == 2000000000.0
    assert fixture.deleted
    assert not (fixture.root / fixture.label).exists()


def test_owned_manual_attachment_failure_never_queues(tmp_path):
    async def wait(_):
        raise AssertionError("Must not poll a rejected attachment")
    fixture, _, _, run = exercise(tmp_path, "attach-denied", on_manual_wait=wait)
    with pytest.raises(EngineFailure):
        asyncio.run(run())
    assert fixture.calls.count("attach") == 1
    assert "push_to_queue" not in fixture.calls
    assert fixture.deleted
