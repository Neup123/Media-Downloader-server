"""Candidate contract tests; no actual account, network or login."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from app.adapters.telegram_candidate import TelegramIdentity, parse_telegram_post, run_telegram_candidate
from app.engine_failures import EngineFailure, EngineFailureKind

DATA = b"synthetic authorized document"
PUBLIC = "https://t.me/fixture_channel/123"
PRIVATE = "https://t.me/c/123456789/123"
IDENTITY = TelegramIdentity(1, "0" * 32, "1fixture")


class Client:
    def __init__(self, fault=None):
        self.fault = fault
        self.entity = NS(id=123456789, broadcast=True, noforwards=fault == "protected-channel")
        self.disconnected = False
        self.downloaded = False

    async def connect(self):
        if self.fault == "network":
            raise RuntimeError("private account diagnostic")
    async def is_user_authorized(self):
        return self.fault != "unauthorized"
    async def get_entity(self, username):
        assert username == "fixture_channel"
        return self.entity
    async def iter_dialogs(self, *, limit):
        assert limit == 200
        yield NS(is_channel=True, entity=NS(id=12))
        if self.fault != "no-dialog":
            yield NS(is_channel=True, entity=self.entity)
    async def get_messages(self, entity, *, ids):
        assert entity is self.entity and ids == 123
        return NS(id=124 if self.fault == "wrong-message" else 123,
                  noforwards=self.fault == "protected-message",
                  media=NS(document=NS(size=len(DATA)),
                           ttl_seconds=1 if self.fault == "ephemeral" else None),
                  file=NS(ext="../outside" if self.fault == "extension" else ".PDF"))
    async def download_media(self, message, *, file, progress_callback):
        self.downloaded = True
        file.write(DATA[:1] if self.fault == "truncated" else DATA)
        await progress_callback(file.tell(), len(DATA))
        return file
    async def disconnect(self):
        self.disconnected = True
        if self.fault == "disconnect":
            raise RuntimeError("private account diagnostic")


def execute(tmp_path, fault=None, url=PUBLIC, cancel=False):
    client = Client(fault)
    logs, progress = [], []
    async def log(value):
        logs.append(value)
    async def update(value):
        progress.append(value)
    async def cancelled():
        return cancel and client.downloaded
    work = tmp_path / "work"
    async def run():
        return await run_telegram_candidate(
            url=url, identity=IDENTITY, workdir=work, on_progress=update,
            on_log=log, is_cancelled=cancelled, client_factory=lambda _: client,
        )
    return client, work, logs, progress, run


@pytest.mark.parametrize("url", [PUBLIC, PRIVATE, "https://t.me/s/fixture_channel/123"])
def test_one_exact_authorized_message(tmp_path, url):
    client, work, logs, progress, run = execute(tmp_path, url=url)
    output, = asyncio.run(run())
    assert output.name == "telegram_123.pdf"
    assert output.read_bytes() == DATA
    assert list(work.iterdir()) == [output]
    assert client.disconnected
    assert progress[-1]["percent"] == 100
    assert "fixture_channel" not in repr(logs)


@pytest.mark.parametrize("url", [
    "https://t.me.evil.example/fixture_channel/123", "http://t.me/fixture_channel/123",
    "https://t.me:444/fixture_channel/123", "https://user@t.me/fixture_channel/123",
    "https://t.me/fixture_channel/123?single", "https://t.me/joinchat/123",
    "https://t.me/c/001/123", "https://t.me/c/123/0",
    "https://t.me/fixture_channel/2147483648", "https://t.me/fixture_channel",
    "https://t.me/fixture_channel/123/456", "https://t.me/fixture_channel/123#x",
])
def test_reject_ambiguous_or_unapproved_source(url):
    with pytest.raises(ValueError):
        parse_telegram_post(url)


@pytest.mark.parametrize("fault,kind", [
    ("unauthorized", EngineFailureKind.AUTH_REQUIRED),
    ("protected-channel", EngineFailureKind.ACCESS_DENIED),
    ("protected-message", EngineFailureKind.ACCESS_DENIED),
    ("ephemeral", EngineFailureKind.ACCESS_DENIED),
    ("wrong-message", EngineFailureKind.NOT_FOUND),
    ("no-dialog", EngineFailureKind.ACCESS_DENIED),
    ("truncated", EngineFailureKind.NO_OUTPUT),
    ("network", EngineFailureKind.UNKNOWN),
    ("disconnect", EngineFailureKind.UNKNOWN),
])
def test_no_failed_output_or_raw_diagnostics(tmp_path, fault, kind):
    client, work, logs, _, run = execute(tmp_path, fault, PRIVATE if fault == "no-dialog" else PUBLIC)
    with pytest.raises(EngineFailure) as exc:
        asyncio.run(run())
    assert exc.value.kind == kind
    assert "private account diagnostic" not in str(exc.value)
    assert "private account diagnostic" not in repr(logs)
    assert client.disconnected
    assert not list(work.iterdir())


def test_cancellation_and_filename_boundary(tmp_path):
    client, work, _, _, run = execute(tmp_path, cancel=True)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run())
    assert client.disconnected and not list(work.iterdir())
    _, _, _, _, run = execute(tmp_path, "extension")
    output, = asyncio.run(run())
    assert output.name == "telegram_123.bin"
    assert output.read_bytes() == DATA


def test_reject_invalid_credential_shape_without_rendering_secrets():
    identity = TelegramIdentity(0, "private-fixture", "private-fixture")
    with pytest.raises(ValueError) as exc:
        identity.validate()
    assert "private-fixture" not in repr(identity)
    assert "private-fixture" not in str(exc.value)
