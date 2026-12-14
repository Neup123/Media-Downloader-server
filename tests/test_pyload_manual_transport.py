import asyncio
import base64
import json

import httpx
import pytest

from app.adapters.pyload_candidate import attach_manual_client, read_manual_image, submit_manual_answer
from app.engine_failures import EngineFailure


IDENTITY = (7, 9, "core-" + "a" * 32)
ARGS = dict(api_url="http://127.0.0.1:8000", api_key="pl_fixture_only", identity=IDENTITY)
TASK = {"task_id": 2, "image_mime": "image/png",
        "image_base64": base64.b64encode(b"\x89PNG\r\n\x1a\nfixture").decode(),
        "seconds_remaining": 60}


def test_manual_private_transport():
    calls = []
    def handler(request):
        assert request.url.host == "127.0.0.1"
        assert request.headers["X-API-Key"] == "pl_fixture_only"
        body = json.loads(request.content)
        assert (body["package_id"], body["file_id"], body["label"]) == IDENTITY
        calls.append(request.url.path)
        if request.url.path.endswith("/attach"):
            return httpx.Response(200, json={"attached": True})
        if request.url.path.endswith("/image"):
            return httpx.Response(200, json={"task": TASK})
        assert body["task_id"] == 2 and body["answer"] == "human"
        return httpx.Response(200, json={"accepted": True})
    async def run():
        transport = httpx.MockTransport(handler)
        await attach_manual_client(**ARGS, transport=transport)
        assert await read_manual_image(**ARGS, transport=transport) == TASK
        assert await submit_manual_answer(**ARGS, transport=transport, task_id=2, answer="human")
    asyncio.run(run())
    assert calls == ["/core-candidate/manual/attach", "/core-candidate/manual/image", "/core-candidate/manual/answer"]


@pytest.mark.parametrize("patch", [{"task_id": True}, {"seconds_remaining": 0},
                                    {"image_base64": "invalid"}, {"image_mime": "text/html"},
                                    {"label": "secret"}, {"image_base64": "A" * 131076}])
def test_manual_response_rejects_malformed_tasks(patch):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"task": {**TASK, **patch}}))
    with pytest.raises(EngineFailure):
        asyncio.run(read_manual_image(**ARGS, transport=transport))


def test_manual_transport_does_not_follow_redirects():
    calls = []
    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://example.org/secret"})
    with pytest.raises(EngineFailure):
        asyncio.run(read_manual_image(**ARGS, transport=httpx.MockTransport(handler)))
    assert calls == ["127.0.0.1"]


@pytest.mark.parametrize("reply", [{"attached": False}, {"attached": 1}, {"attached": True, "extra": 0}])
def test_attach_requires_exact_positive_acknowledgement(reply):
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=reply))
    with pytest.raises(EngineFailure):
        asyncio.run(attach_manual_client(**ARGS, transport=transport))
