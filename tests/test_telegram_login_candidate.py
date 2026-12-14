"""Synthetic owner-scoped login contract; never contacts Telegram."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from app.db import initialize_database, make_engine, make_session_factory
from app.telegram_identity import has_own_identity, select_identity
from app.telegram_login_candidate import LoginError, LoginPhase, TelegramLoginCoordinator

API_HASH = "0" * 32
PHONE = "+10000000000"
CODE = "00000"


class PasswordRequired(Exception):
    pass


class Provider:
    def __init__(self):
        self.clients = []
        self.calls = []
        self.require_password = False
        self.failure = None

    def new(self, api_id, api_hash):
        assert api_id == 1 and api_hash == API_HASH
        return self.client("fresh")

    def resume(self, identity):
        assert identity.api_id == 1 and identity.api_hash == API_HASH
        return self.client(identity.session_string)

    def client(self, stage):
        provider = self
        class Client:
            def __init__(self):
                self.stage = stage
                self.session = NS(save=lambda: self.stage)
                self.authorized = False
                self.disconnected = False
                self.logged_out = False

            async def connect(self):
                provider.calls.append("connect")

            async def is_user_authorized(self):
                return self.authorized

            async def send_code_request(self, phone):
                assert phone == PHONE and self.stage == "fresh"
                provider.calls.append("challenge")
                self.stage = "1pending"
                return NS(phone_code_hash="synthetic-hash")

            async def sign_in(self, **kwargs):
                if self.stage == "1pending":
                    assert kwargs == {"phone": PHONE, "code": CODE,
                                      "phone_code_hash": "synthetic-hash"}
                    provider.calls.append("code")
                    if provider.failure == "code":
                        raise RuntimeError("private-provider-diagnostic")
                    if provider.require_password:
                        self.stage = "1password"
                        raise PasswordRequired("private-provider-diagnostic")
                else:
                    assert self.stage == "1password" and kwargs == {"password": "fixture-password"}
                    provider.calls.append("password")
                self.authorized = True
                self.stage = "1authorized"

            async def get_me(self):
                return NS(bot=provider.failure == "bot")

            async def log_out(self):
                self.logged_out = True
                self.authorized = False

            async def disconnect(self):
                self.disconnected = True
                if provider.failure == "disconnect" and self.authorized:
                    raise RuntimeError("private-provider-diagnostic")

        client = Client()
        self.clients.append(client)
        return client


@pytest.fixture
def fixture(settings):
    engine = make_engine(settings.database_url)
    initialize_database(engine)
    factory = make_session_factory(engine)
    provider = Provider()
    now = [1000.0]
    coordinator = TelegramLoginCoordinator(
        factory, settings.encryption_key, new_client=provider.new,
        resume_client=provider.resume, needs_password=lambda e: isinstance(e, PasswordRequired),
        clock=lambda: now[0],
    )
    try:
        yield coordinator, factory, provider, now, settings.encryption_key
    finally:
        asyncio.run(coordinator.close())
        engine.dispose()


def test_explicit_code_login_and_owner_isolation(fixture):
    coordinator, factory, provider, now, key = fixture

    async def exercise():
        assert await coordinator.start("alice", 1, API_HASH, PHONE) == LoginPhase.CODE
        with pytest.raises(LoginError, match="already pending"):
            await coordinator.start("alice", 1, API_HASH, PHONE)
        for other in ("bob", None):
            with pytest.raises(LoginError, match="No current"):
                await coordinator.complete(other, code=CODE)
        with factory() as session:
            assert not has_own_identity(session, "alice")
        assert await coordinator.complete("alice", code=CODE) == LoginPhase.CONNECTED
        with pytest.raises(LoginError, match="No current"):
            await coordinator.complete("alice", code=CODE)
        with pytest.raises(LoginError, match="temporarily limited"):
            await coordinator.start("alice", 1, API_HASH, PHONE)
        with factory() as session:
            identity = select_identity(session, "alice", key)
            assert identity.session_string == "1authorized"
            assert select_identity(session, "bob", key) is None
            assert select_identity(session, None, key) is None

    asyncio.run(exercise())
    assert provider.calls == ["connect", "challenge", "connect", "code"]
    assert all(client.disconnected for client in provider.clients)


def test_second_factor_and_shared_instance_scope(fixture):
    coordinator, factory, provider, now, key = fixture
    provider.require_password = True

    async def exercise():
        assert await coordinator.start(None, 1, API_HASH, PHONE) == LoginPhase.CODE
        assert await coordinator.complete(None, code=CODE) == LoginPhase.PASSWORD
        with factory() as session:
            assert not has_own_identity(session, None)
        with pytest.raises(LoginError, match="second-factor"):
            await coordinator.complete(None, code=CODE)
        with pytest.raises(LoginError, match="No current"):
            await coordinator.complete("admin:instance", password="fixture-password")
        assert await coordinator.complete(None, password="fixture-password") == LoginPhase.CONNECTED
        with factory() as session:
            assert has_own_identity(session, None)
            assert not has_own_identity(session, "alice")
            assert select_identity(session, "alice", key).session_string == "1authorized"

    asyncio.run(exercise())
    assert provider.calls == ["connect", "challenge", "connect", "code", "connect", "password"]
    assert all(client.disconnected for client in provider.clients)


def test_expiry_cancel_and_no_implicit_retry(fixture):
    coordinator, factory, provider, now, key = fixture

    async def exercise():
        await coordinator.start("alice", 1, API_HASH, PHONE)
        await coordinator.cancel("bob")
        now[0] += 301
        with pytest.raises(LoginError, match="No current"):
            await coordinator.complete("alice", code=CODE)
        assert provider.calls == ["connect", "challenge"]
        await coordinator.start("alice", 1, API_HASH, PHONE)
        await coordinator.cancel("alice")
        with pytest.raises(LoginError, match="No current"):
            await coordinator.complete("alice", code=CODE)
        with pytest.raises(LoginError, match="temporarily limited"):
            await coordinator.start("alice", 1, API_HASH, PHONE)
        now[0] += 61
        await coordinator.start("alice", 1, API_HASH, PHONE)
        provider.failure = "code"
        with pytest.raises(LoginError, match="start again") as error:
            await coordinator.complete("alice", code=CODE)
        assert "private-provider-diagnostic" not in str(error.value)
        with pytest.raises(LoginError, match="No current"):
            await coordinator.complete("alice", code=CODE)
        with factory() as session:
            assert not has_own_identity(session, "alice")

    asyncio.run(exercise())
    assert provider.calls.count("challenge") == 3
    assert provider.calls.count("code") == 1
    assert all(client.disconnected for client in provider.clients)


def test_storage_failure_revokes_only_new_session(fixture, monkeypatch):
    coordinator, factory, provider, now, key = fixture
    from app.adapters.telegram_candidate import TelegramIdentity
    from app.telegram_identity import store_identity
    old = TelegramIdentity(1, API_HASH, "1old")
    with factory() as session:
        store_identity(session, "alice", old, key)
        session.commit()

    def failure(*args):
        raise RuntimeError("private-provider-diagnostic")

    monkeypatch.setattr("app.telegram_login_candidate.store_identity", failure)

    async def exercise():
        await coordinator.start("alice", 1, API_HASH, PHONE)
        with pytest.raises(LoginError, match="save the connection securely") as error:
            await coordinator.complete("alice", code=CODE)
        assert "private-provider-diagnostic" not in str(error.value)
        assert provider.clients[-1].logged_out
        with factory() as session:
            assert select_identity(session, "alice", key) == old

    asyncio.run(exercise())
    assert all(client.disconnected for client in provider.clients)


def test_rejected_new_account_is_not_saved(fixture):
    coordinator, factory, provider, now, key = fixture
    provider.failure = "bot"

    async def exercise():
        await coordinator.start("alice", 1, API_HASH, PHONE)
        with pytest.raises(LoginError, match="personal Telegram account"):
            await coordinator.complete("alice", code=CODE)
        assert provider.clients[-1].logged_out
        with factory() as session:
            assert not has_own_identity(session, "alice")

    asyncio.run(exercise())
    assert all(client.disconnected for client in provider.clients)


def test_committed_connection_remains_connected_after_teardown_error(fixture, caplog):
    coordinator, factory, provider, now, key = fixture

    async def exercise():
        await coordinator.start("alice", 1, API_HASH, PHONE)
        provider.failure = "disconnect"
        assert await coordinator.complete("alice", code=CODE) == LoginPhase.CONNECTED
        with factory() as session:
            assert select_identity(session, "alice", key).session_string == "1authorized"
        with pytest.raises(LoginError, match="No current"):
            await coordinator.complete("alice", code=CODE)

    asyncio.run(exercise())
    assert "telegram_candidate_committed_disconnect_failed" in caplog.text
    assert "private-provider-diagnostic" not in caplog.text


def test_guarded_connection_http_contract(settings, auth_headers, monkeypatch):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from app.main import create_app
    from app.telegram_gateway import PREFIX

    provider = Provider()
    revoked = []

    async def revoker(identity):
        revoked.append(identity)
        return True

    def coordinator_factory(factory, key):
        return TelegramLoginCoordinator(
            factory, key, new_client=provider.new, resume_client=provider.resume,
            needs_password=lambda e: isinstance(e, PasswordRequired), revoker=revoker,
        )

    # Default production never registers the connection API.
    with TestClient(create_app(settings, start_worker=False)) as disabled:
        assert disabled.post(PREFIX + "/status", headers=auth_headers,
                             json={"owner_id": "alice"}).status_code == 404
    enabled = replace(settings, telegram_guarded_runtime=True)
    monkeypatch.setattr("app.telegram_gateway.candidate_runtime_ready", lambda _: False)
    with pytest.raises(RuntimeError, match="reviewed guarded runtime"):
        create_app(enabled, start_worker=False)

    monkeypatch.setattr("app.telegram_gateway.candidate_runtime_ready", lambda _: True)
    monkeypatch.setattr("app.telegram_gateway.TelegramLoginCoordinator", coordinator_factory)
    with TestClient(create_app(enabled, start_worker=False)) as client:
        def post(path, body, headers=auth_headers):
            return client.post(PREFIX + "/" + path, headers=headers, json=body)

        alice = {"owner_id": "alice"}
        bob = {"owner_id": "bob"}
        admin = {"owner_id": None}
        assert post("status", alice, {}).status_code == 401
        assert post("status", {}).status_code == 422
        assert post("status", alice).json() == {"configured": False, "pending": None}
        invalid = post("start", {**alice, "api_id": 1, "api_hash": "private-sentinel",
                                 "phone": PHONE, "extra": "another-secret"})
        assert invalid.status_code == 422
        assert invalid.json() == {"detail": "Invalid Telegram connection request"}
        assert "private-sentinel" not in invalid.text and "another-secret" not in invalid.text
        assert provider.calls == []
        provider.require_password = True
        assert post("start", {**admin, "api_id": 1, "api_hash": API_HASH,
                              "phone": PHONE}).json() == {"phase": "code_required"}
        assert post("status", admin).json() == {"configured": False, "pending": "code_required"}
        assert post("status", alice).json() == {"configured": False, "pending": None}
        assert post("complete", {**alice, "code": CODE}).status_code == 422
        assert post("complete", {**admin, "code": CODE, "password": "do-not-echo"}).status_code == 422
        assert post("complete", {**admin, "code": CODE}).json() == {"phase": "password_required"}
        assert post("complete", {**admin, "password": "fixture-password"}).json() == {"phase": "connected"}
        assert post("status", admin).json() == {"configured": True, "pending": None}
        assert post("status", bob).json() == {"configured": False, "pending": None}
        public = "https://t.me/fixture_channel/123"
        private = "https://t.me/c/123456789/123"
        assert post("eligibility", {**bob, "url": public}).json() == {"required": False}
        assert post("eligibility", {**bob, "url": private}).json() == {"required": True}
        assert post("eligibility", {**admin, "url": private}).json() == {"required": False}
        assert post("eligibility", {**bob, "url": "https://example.test/other"}).status_code == 422
        assert post("eligibility", {**bob, "url": public}, {}).status_code == 401

        assert post("disconnect", bob).json() == {"removed": False, "remote_revoked": None}
        assert revoked == []
        assert post("status", admin).json()["configured"]

        provider.require_password = False
        assert post("start", {**alice, "api_id": 1, "api_hash": API_HASH,
                              "phone": PHONE}).json() == {"phase": "code_required"}
        assert post("complete", {**alice, "code": CODE}).json() == {"phase": "connected"}
        assert post("eligibility", {**alice, "url": private}).json() == {"required": False}
        assert post("disconnect", alice).json() == {"removed": True, "remote_revoked": True}
        assert post("eligibility", {**alice, "url": private}).json() == {"required": True}
        assert post("eligibility", {**alice, "url": public}).json() == {"required": False}
        assert len(revoked) == 1
        assert post("status", admin).json()["configured"]
        assert post("status", alice).json() == {"configured": False, "pending": None}
        assert post("cancel", bob).json() == {"cancelled": True}
        assert post("disconnect", admin).json() == {"removed": True, "remote_revoked": True}
        assert len(revoked) == 2
