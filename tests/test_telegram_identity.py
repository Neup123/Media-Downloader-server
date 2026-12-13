"""Encrypted identity scope contract; no real Telegram session or network."""
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.telegram_candidate import TelegramIdentity
from app.db import TelegramCredential, initialize_database, make_engine
from app.telegram_identity import (download_lease_current, has_own_identity, remove_identity,
                                   select_download_lease, select_identity, select_identity_for_url, store_identity)

ADMIN = TelegramIdentity(1, "a" * 32, "1fixture_admin")
ALICE = TelegramIdentity(2, "b" * 32, "1fixture_alice")
BOB = TelegramIdentity(3, "c" * 32, "1fixture_bob")


@pytest.fixture
def database(settings):
    engine = make_engine(settings.database_url)
    initialize_database(engine)
    try:
        yield engine, settings.encryption_key
    finally:
        engine.dispose()


def test_personal_precedence_and_revocation_survive_restart(database):
    engine, key = database
    with Session(engine) as session:
        assert select_identity(session, "alice", key) is None
        store_identity(session, None, ADMIN, key)
        store_identity(session, "alice", ALICE, key)
        store_identity(session, "bob", BOB, key)
        session.commit()
    with Session(engine) as session:
        assert select_identity(session, "alice", key) == ALICE
        assert select_identity(session, "bob", key) == BOB
        assert select_identity(session, "charlie", key) == ADMIN
        assert not has_own_identity(session, "charlie")
        assert has_own_identity(session, "alice")
        remove_identity(session, "alice")
        remove_identity(session, "alice")
        assert select_identity(session, "alice", key) == ADMIN
        assert select_identity(session, "bob", key) == BOB
        remove_identity(session, None)
        assert select_identity(session, "alice", key) is None
        assert select_identity(session, "bob", key) == BOB
        session.commit()
    with Session(engine) as session:
        assert select_identity(session, "alice", key) is None
        assert select_identity(session, "bob", key) == BOB


def test_ciphertext_never_reuses_other_scope_or_falls_back(database):
    engine, key = database
    with Session(engine) as session:
        store_identity(session, None, ADMIN, key)
        store_identity(session, "alice", ALICE, key)
        rows = list(session.scalars(select(TelegramCredential)))
        assert len(rows) == 2
        for row in rows:
            assert "fixture" not in row.ciphertext
            assert ALICE.api_hash not in row.ciphertext
            assert ADMIN.api_hash not in row.ciphertext
        admin = next(row for row in rows if row.scope == "admin:instance")
        personal = next(row for row in rows if row.scope.startswith("user:"))
        personal.ciphertext = admin.ciphertext
        session.flush()
        with pytest.raises(ValueError, match="cannot be read") as exc:
            select_identity(session, "alice", key)
        assert "fixture" not in str(exc.value)
        assert select_identity(session, "bob", key) == ADMIN
        personal.ciphertext = "plaintext-not-accepted"
        session.flush()
        with pytest.raises(ValueError, match="cannot be read"):
            select_identity(session, "alice", key)


def test_failed_replacement_preserves_existing_connection(database):
    engine, key = database
    with Session(engine) as session:
        store_identity(session, "alice", ALICE, key)
        with pytest.raises(ValueError):
            store_identity(session, "alice", BOB, "invalid-key")
        with pytest.raises(ValueError):
            store_identity(session, "alice", TelegramIdentity(0, "x", "x"), key)
        with pytest.raises(ValueError):
            store_identity(session, "", BOB, key)
        with pytest.raises(ValueError, match="cannot be read"):
            select_identity(session, "alice", None)
        assert select_identity(session, "alice", key) == ALICE
        store_identity(session, "alice", BOB, key)
        assert select_identity(session, "alice", key) == BOB


def test_admin_named_owner_never_aliases_instance_scope_and_rollback(database):
    engine, key = database
    with Session(engine) as session:
        store_identity(session, None, ADMIN, key)
        store_identity(session, "admin:instance", ALICE, key)
        session.commit()
        assert select_identity(session, "admin:instance", key) == ALICE
        assert select_identity(session, None, key) == ADMIN
        remove_identity(session, "admin:instance")
        assert select_identity(session, "admin:instance", key) == ADMIN
        session.rollback()
        assert select_identity(session, "admin:instance", key) == ALICE
        assert select_identity(session, None, key) == ADMIN


def test_shared_identity_never_grants_private_channel_access(database):
    engine, key = database
    public = "https://t.me/fixture_channel/123"
    private = "https://t.me/c/123456789/123"
    with Session(engine) as session:
        store_identity(session, None, ADMIN, key)
        store_identity(session, "alice", ALICE, key)
        assert select_identity_for_url(session, "alice", key, public) == ALICE
        assert select_identity_for_url(session, "alice", key, private) == ALICE
        assert select_identity_for_url(session, "bob", key, public) == ADMIN
        assert select_identity_for_url(session, "bob", key, private) is None
        assert select_identity_for_url(session, None, key, private) == ADMIN
        remove_identity(session, "alice")
        assert select_identity_for_url(session, "alice", key, private) is None
        assert select_identity_for_url(session, "alice", key, public) == ADMIN
        remove_identity(session, None)
        assert select_identity_for_url(session, "bob", key, public) is None


def test_private_boundary_does_not_weaken_invalid_personal_fail_closed(database):
    engine, key = database
    with Session(engine) as session:
        store_identity(session, None, ADMIN, key)
        store_identity(session, "alice", ALICE, key)
        personal = next(row for row in session.scalars(select(TelegramCredential))
                        if row.scope.startswith("user:"))
        personal.ciphertext = "invalid"
        session.flush()
        for url in ("https://t.me/fixture_channel/123", "https://t.me/c/123456789/123"):
            with pytest.raises(ValueError, match="cannot be read"):
                select_identity_for_url(session, "alice", key, url)
        with pytest.raises(ValueError):
            select_identity_for_url(session, "bob", key, "https://t.me.example.org/fixture_channel/123")


def test_download_lease_tracks_exact_generation_and_precedence(database):
    engine, key = database
    public = "https://t.me/fixture_channel/123"
    private = "https://t.me/c/123456789/123"
    with Session(engine) as session:
        store_identity(session, None, ADMIN, key)
        store_identity(session, "alice", ALICE, key)
        personal = select_download_lease(session, "alice", key, private)
        shared = select_download_lease(session, "bob", key, public)
        assert personal.identity == ALICE and shared.identity == ADMIN
        assert select_download_lease(session, "bob", key, private) is None
        assert download_lease_current(session, personal)
        assert download_lease_current(session, shared)
        assert "fixture" not in repr(shared)
        store_identity(session, "bob", BOB, key)
        assert not download_lease_current(session, shared)
        assert download_lease_current(session, personal)
        new = select_download_lease(session, "bob", key, public)
        assert new.identity == BOB
        store_identity(session, "bob", BOB, key)
        assert not download_lease_current(session, new)
        remove_identity(session, None)
        assert download_lease_current(session, personal)
        remove_identity(session, "alice")
        assert not download_lease_current(session, personal)
