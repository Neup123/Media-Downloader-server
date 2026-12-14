"""Real database and HTTP boundary; synthetic keys, no provider or payment."""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import OptionalSolverCredential, initialize_database, make_engine, TelegramCredential
from app.optional_solver_credentials import own_key_configured, remove_key, select_key, store_key
from app.telegram_identity import store_identity
from app.adapters.telegram_candidate import TelegramIdentity

PREFIX = "/api/v1/verification/connection"
ADMIN = "fixture-admin-00000000"
ALICE = "fixture-alice-00000000"
BOB = "fixture-bob-00000000"


def test_storage_precedence_restart_revoke_and_no_cross_scope(settings):
    engine = make_engine(settings.database_url)
    initialize_database(engine)
    key = settings.encryption_key
    try:
        with Session(engine) as session:
            assert select_key(session, "alice", key) is None
            store_key(session, None, ADMIN, key)
            store_key(session, "alice", ALICE, key)
            store_key(session, "bob", BOB, key)
            store_key(session, "admin:instance", ALICE, key)
            session.commit()
        with Session(engine) as session:
            assert select_key(session, "alice", key) == ALICE
            assert select_key(session, "bob", key) == BOB
            assert select_key(session, "charlie", key) == ADMIN
            assert select_key(session, "admin:instance", key) == ALICE
            assert select_key(session, None, key) == ADMIN
            assert not own_key_configured(session, "charlie")
            with pytest.raises(ValueError):
                store_key(session, "alice", BOB, "invalid-key")
            assert select_key(session, "alice", key) == ALICE
            remove_key(session, "alice")
            assert select_key(session, "alice", key) == ADMIN
            session.rollback()
            assert select_key(session, "alice", key) == ALICE
            remove_key(session, "alice")
            remove_key(session, "alice")
            remove_key(session, None)
            assert select_key(session, "alice", key) is None
            assert select_key(session, "bob", key) == BOB
            session.commit()
    finally:
        engine.dispose()


def test_envelope_scope_and_credential_kind_and_corrupt_personal_fail_closed(settings):
    engine = make_engine(settings.database_url)
    initialize_database(engine)
    key = settings.encryption_key
    try:
        with Session(engine) as session:
            store_key(session, None, ADMIN, key)
            store_key(session, "alice", ALICE, key)
            rows = list(session.scalars(select(OptionalSolverCredential)))
            assert len(rows) == 2
            admin = next(row for row in rows if row.scope == "admin:instance")
            personal = next(row for row in rows if row.scope.startswith("user:"))
            assert all("fixture" not in row.ciphertext for row in rows)
            personal.ciphertext = admin.ciphertext
            session.flush()
            with pytest.raises(ValueError, match="cannot be read") as caught:
                select_key(session, "alice", key)
            assert "fixture" not in str(caught.value)
            assert select_key(session, "bob", key) == ADMIN
            store_identity(session, "alice", TelegramIdentity(1, "a" * 32, "1fixture"), key)
            telegram = session.get(TelegramCredential, personal.scope)
            personal.ciphertext = telegram.ciphertext
            session.flush()
            with pytest.raises(ValueError, match="cannot be read"):
                select_key(session, "alice", key)
            personal.ciphertext = "plaintext-fixture"
            session.flush()
            with pytest.raises(ValueError, match="cannot be read"):
                select_key(session, "alice", key)
    finally:
        engine.dispose()


def test_gateway_is_disabled_by_default_and_requires_auth(client, auth_headers):
    for action, body in (("status", {"owner_id": None}),
                         ("store", {"owner_id": "alice", "api_key": ALICE}),
                         ("disconnect", {"owner_id": "alice"})):
        assert client.post(PREFIX + "/" + action, json=body).status_code == 401
        result = client.post(PREFIX + "/" + action, json=body, headers=auth_headers)
        assert result.status_code == 404 and result.headers["cache-control"] == "no-store"


def test_gateway_real_database_own_presence_only_and_redacted_failures(client, settings, auth_headers, monkeypatch):
    monkeypatch.setattr("app.optional_solver_gateway.pyload_isolated_worker_allowed", lambda _: True)
    def post(action, body, expected=200):
        result = client.post(PREFIX + "/" + action, json=body, headers=auth_headers)
        assert result.status_code == expected
        assert result.headers["cache-control"] == "no-store"
        assert "fixture" not in result.text
        return result.json()

    assert post("store", {"owner_id": None, "api_key": ADMIN}) == {"configured": True}
    assert post("status", {"owner_id": "alice"}) == {"configured": False}
    assert post("store", {"owner_id": "alice", "api_key": ALICE}) == {"configured": True}
    assert post("status", {"owner_id": "bob"}) == {"configured": False}
    for invalid in ({"owner_id": "", "api_key": ALICE},
                    {"owner_id": "alice", "api_key": "fixture secret"},
                    {"owner_id": "alice", "api_key": "fixture" * 100},
                    {"owner_id": "alice", "api_key": ALICE, "url": "https://fixture.invalid"},
                    {"api_key": ALICE}):
        post("store", invalid, 422)
    assert post("status", {"owner_id": "alice"}) == {"configured": True}
    with client.app.state.session_factory() as session:
        assert select_key(session, "alice", settings.encryption_key) == ALICE
        assert select_key(session, "bob", settings.encryption_key) == ADMIN
    assert post("disconnect", {"owner_id": "alice"}) == {"configured": False}
    assert post("disconnect", {"owner_id": "alice"}) == {"configured": False}
    assert post("status", {"owner_id": None}) == {"configured": True}
    with client.app.state.session_factory() as session:
        assert select_key(session, "alice", settings.encryption_key) == ADMIN


def test_storage_rejects_invalid_key_and_owner(settings):
    engine = make_engine(settings.database_url)
    initialize_database(engine)
    try:
        with Session(engine) as session:
            for owner, value, encryption_key in (("alice", "too-short"[:3], settings.encryption_key),
                                                   ("alice", "invalid key", settings.encryption_key),
                                                   ("alice", ALICE, None), ("\n", ALICE, settings.encryption_key)):
                with pytest.raises(ValueError):
                    store_key(session, owner, value, encryption_key)
            assert not list(session.scalars(select(OptionalSolverCredential)))
    finally:
        engine.dispose()
