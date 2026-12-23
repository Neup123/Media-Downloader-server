"""Candidate-only trusted API; real owner/lease checks are in BackgroundServices."""
import base64
from uuid import uuid4

import pytest

from app.background_services import BackgroundServices


PREFIX = "/api/v1/pyload/manual"
JOB = str(uuid4())
TOKEN = "a" * 32
SCOPE = {"job_id": JOB, "owner_id": "alice"}
VIEW = {"verification_id": TOKEN, "image_mime": "image/png",
        "image_base64": base64.b64encode(b"\x89PNG\r\n\x1a\nfixture").decode(),
        "seconds_remaining": 60}


def test_default_and_unauthenticated_denied(client, auth_headers, monkeypatch):
    async def never(*args, **kwargs):
        pytest.fail("disabled or unauthenticated route reached manager")
    monkeypatch.setattr(BackgroundServices, "read_pyload_manual_task", never)
    monkeypatch.setattr(BackgroundServices, "answer_pyload_manual_task", never)
    monkeypatch.setattr(BackgroundServices, "list_pyload_manual_waiting", never)
    assert client.post(PREFIX + "/waiting", json={"owner_id": "alice"}).status_code == 401
    assert client.post(PREFIX + "/waiting", json={"owner_id": "alice"}, headers=auth_headers).status_code == 404
    body = {**SCOPE, "verification_id": TOKEN, "answer": "human"}
    assert client.post(PREFIX + "/task", json=SCOPE).status_code == 401
    assert client.post(PREFIX + "/answer", json=body).status_code == 401
    assert client.post(PREFIX + "/task", json=SCOPE, headers=auth_headers).status_code == 404
    assert client.post(PREFIX + "/answer", json=body, headers=auth_headers).status_code == 404


def test_candidate_scoped_and_one_use(client, auth_headers, monkeypatch):
    monkeypatch.setattr("app.pyload_manual_gateway.pyload_isolated_worker_allowed", lambda _: True)
    calls = []
    consumed = False

    async def task(self, job, owner):
        calls.append(("task", job, owner))
        return VIEW if (job, owner) == (JOB, "alice") and not consumed else None

    async def answer(self, job, owner, token, value):
        nonlocal consumed
        calls.append(("answer", job, owner, token, value))
        if (job, owner, token) != (JOB, "alice", TOKEN) or consumed:
            return False
        consumed = True
        return True

    monkeypatch.setattr(BackgroundServices, "read_pyload_manual_task", task)
    monkeypatch.setattr(BackgroundServices, "answer_pyload_manual_task", answer)

    def send(route, data):
        result = client.post(PREFIX + route, json=data, headers=auth_headers)
        assert result.headers["cache-control"] == "no-store"
        return result

    assert send("/task", {**SCOPE, "owner_id": "bob"}).status_code == 404
    assert send("/task", SCOPE).json() == VIEW
    assert send("/answer", {**SCOPE, "owner_id": "bob", "verification_id": TOKEN, "answer": "human"}).status_code == 404
    assert send("/answer", {**SCOPE, "verification_id": "b" * 32, "answer": "human"}).status_code == 404
    body = {**SCOPE, "verification_id": TOKEN, "answer": "human"}
    assert send("/answer", body).json() == {"accepted": True}
    assert send("/answer", body).status_code == 404
    assert send("/task", SCOPE).status_code == 404
    assert ("answer", JOB, "alice", TOKEN, "human") in calls


def test_invalid_or_failed_operation_never_echoes_answer(client, auth_headers, monkeypatch):
    monkeypatch.setattr("app.pyload_manual_gateway.pyload_isolated_worker_allowed", lambda _: True)
    async def error(*args, **kwargs):
        raise RuntimeError("sensitive-fixture-detail")
    monkeypatch.setattr(BackgroundServices, "answer_pyload_manual_task", error)
    for patch, status in [({"answer": "secret-fixture" * 20}, 422),
                          ({"owner_id": None}, 422),
                          ({"package_id": 7}, 422),
                          ({"answer": " "}, 422),
                          ({}, 503)]:
        result = client.post(PREFIX + "/answer", headers=auth_headers,
                             json={**SCOPE, "verification_id": TOKEN, "answer": "secret-fixture", **patch})
        assert result.status_code == status
        assert result.headers["cache-control"] == "no-store"
        assert "secret-fixture" not in result.text
        assert "sensitive-fixture-detail" not in result.text

@pytest.mark.parametrize("interactive", [False, True])
def test_http_gateway_reaches_real_owner_binding_and_private_transport(settings, monkeypatch, interactive):
    """Use the actual app, database, manager and adapter; only native wire is synthetic."""
    import asyncio
    import json
    from dataclasses import replace
    from functools import partial
    from types import SimpleNamespace

    import httpx

    from app.adapters import pyload_candidate
    from app.background_services import ServiceState
    from app.db import EngineSetting, Job
    from app.main import create_app

    # Actual namespace/process enforcement is exercised by isolated Docker CI.
    monkeypatch.setattr("app.engine_gate.pyload_isolated_worker_allowed", lambda _: True)
    monkeypatch.setattr("app.pyload_manual_gateway.pyload_isolated_worker_allowed", lambda _: True)
    identity = (7, 9, "core-" + "c" * 32)
    private_key = "pl_synthetic_fixture"
    calls = []
    challenge = ({"kind": "interactive", "prompt": "Choose the fixture label.",
                  "choices": ["First label", "Second label"]} if interactive else
                 {key: VIEW[key] for key in ("image_mime", "image_base64")})
    native_task = {"task_id": 41, **challenge, "seconds_remaining": 60}
    human_answer = "2" if interactive else "human"

    def native_wire(request):
        assert request.url.host == "127.0.0.1" and request.url.port == 8000
        assert request.headers["X-API-Key"] == private_key
        body = json.loads(request.content)
        assert tuple(body[key] for key in ("package_id", "file_id", "label")) == identity
        calls.append(request.url.path)
        if request.url.path == "/core-candidate/manual/task":
            return httpx.Response(200, json={"task": native_task})
        assert request.url.path == "/core-candidate/manual/answer"
        assert body["task_id"] == 41 and body["answer"] == human_answer
        return httpx.Response(200, json={"accepted": True})

    wire = httpx.MockTransport(native_wire)
    monkeypatch.setattr(pyload_candidate, "read_manual_task",
                        partial(pyload_candidate.read_manual_task, transport=wire))
    monkeypatch.setattr(pyload_candidate, "submit_manual_answer",
                        partial(pyload_candidate.submit_manual_answer, transport=wire))

    async def run():
        app = create_app(replace(settings, pyload_api_key=private_key), start_worker=True)
        manager = app.state.worker.services
        service = manager.services["pyload"]
        # No worker lifespan, subprocess, provider or external network is started.
        try:
            with manager.sessions() as session:
                session.add(EngineSetting(engine="pyload", settings={"mode": "always"}))
                job = Job(engine="pyload", url="https://example.test/fixture.bin",
                          status="starting", owner_id="alice")
                session.add(job)
                session.commit()
                job_id = job.id
            service.transition(ServiceState.STARTING)
            service.transition(ServiceState.RUNNING)
            service.process = SimpleNamespace(returncode=None)
            service.users.add(job_id)
            await manager.bind_pyload_package(job_id, identity)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://core.test") as http:
                scope = {"job_id": job_id, "owner_id": "alice"}
                headers = {"X-API-Key": settings.api_token}

                async def post(action, body, supplied=headers):
                    return await http.post(PREFIX + "/" + action, json=body, headers=supplied)

                assert (await post("task", scope, {})).status_code == 401
                assert (await post("task", {**scope, "owner_id": "bob"})).status_code == 404
                assert (await post("waiting", {"owner_id": "bob"})).json() == []
                assert (await post("waiting", scope)).status_code == 422
                assert not calls
                pending = await post("waiting", {"owner_id": "alice"})
                assert pending.status_code == 200 and pending.headers["cache-control"] == "no-store"
                row, = pending.json()
                assert set(row) == {"job_id", "seconds_remaining"}
                assert row["job_id"] == job_id and 1 <= row["seconds_remaining"] <= 60
                assert await manager.pyload_wait_deadline(job_id, "bob") is None
                assert await manager.pyload_wait_deadline(job_id, "alice") is not None
                first = await post("task", scope)
                assert first.status_code == 200 and first.headers["cache-control"] == "no-store"
                view = first.json()
                assert set(view) == {*challenge, "verification_id", "seconds_remaining"}
                assert {key: view[key] for key in challenge} == challenge
                assert 1 <= view["seconds_remaining"] <= 60
                assert (await post("task", scope)).json()["verification_id"] == view["verification_id"]
                answer = {**scope, "verification_id": view["verification_id"], "answer": human_answer}
                assert (await post("answer", {**answer, "owner_id": "bob"})).status_code == 404
                if interactive:
                    assert (await post("answer", {**answer, "answer": "9"})).status_code == 404
                results = await asyncio.gather(post("answer", answer), post("answer", answer))
                assert sorted(result.status_code for result in results) == [200, 404]
                assert next(result for result in results if result.status_code == 200).json() == {"accepted": True}
                assert calls.count("/core-candidate/manual/answer") == 1
                assert (await post("task", scope)).status_code == 404
                assert (await post("waiting", {"owner_id": "alice"})).json() == []
                assert await manager.pyload_wait_deadline(job_id, "alice", was_waiting=True) is None
                native_task["task_id"] += 1
                assert await manager.pyload_wait_deadline(job_id, "alice") is not None
                service.pyload_manual_tasks[job_id].deadline = 0
                from app.engine_failures import EngineFailure, EngineFailureKind
                try:
                    await manager.pyload_wait_deadline(job_id, "alice", was_waiting=True)
                except EngineFailure as exc:
                    assert exc.kind == EngineFailureKind.CAPTCHA_TIMEOUT
                else:
                    raise AssertionError("Observed unconsumed expiry was not classified")
                await manager.bind_pyload_package(job_id, None)
                before = len(calls)
                assert (await post("task", scope)).status_code == 404
                assert (await post("answer", answer)).status_code == 404
                assert (await post("waiting", {"owner_id": "alice"})).json() == []
                assert len(calls) == before
        finally:
            service.process = None
            await manager.close()
            app.state.engine.dispose()

    asyncio.run(run())
