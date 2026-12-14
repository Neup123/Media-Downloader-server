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
