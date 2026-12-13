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
            if self.fault == "failed" and self.dest:
                row["status"] = 8
            if self.fault == "wrong-fid" and self.dest:
                row["fid"] = 10
            return httpx.Response(200, json={"pid": 7, "name": self.label,
                "folder": "some-other-package" if self.fault == "folder" else self.label,
                "dest": self.dest, "links": [row, row] if self.fault == "multiple" else [row]})
        if route == "push_to_queue":
            assert json.loads(request.content) == {"package_id": 7}
            self.dest = 1
            if self.fault == "symlink":
                target = self.root / self.label / "fixture.bin"
                target.unlink()
                target.symlink_to(self.root / "outside")
                (self.root / "outside").write_bytes(DATA)
            return httpx.Response(200, content=b"null", headers={"Content-Type": "application/json"})
        if route == "delete_packages":
            assert json.loads(request.content) == {"package_ids": [7]}
            self.deleted = self.fault != "cleanup"
            if self.deleted:
                folder = self.root / self.label
                if self.fault == "already-removed":
                    (folder / "fixture.bin").unlink()
                    folder.rmdir()
                elif self.fault == "source-replaced":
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
    async def cancelled():
        return cancel and fixture.dest == 1
    async def run():
        return await run_pyload_candidate(url=SOURCE, api_url="http://127.0.0.1:8000",
            api_key="pl_fixture_only", shared_root=shared, workdir=work, on_progress=progress,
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
