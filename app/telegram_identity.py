"""Internal Telegram connection storage. Not a login or public API.

The trusted caller must validate actual account authorization before storing.
Personal material takes precedence. Invalid personal material never silently
falls back to the administrator's account.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from cryptography.fernet import Fernet
from sqlalchemy.orm import Session

from app.adapters.telegram_candidate import TelegramIdentity, parse_telegram_post
from app.db import TelegramCredential

ADMIN_SCOPE = "admin:instance"


def _scope(owner_id: str | None) -> str:
    if owner_id is None:
        return ADMIN_SCOPE
    if not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 255 or not owner_id.strip():
        raise ValueError("Invalid Telegram owner")
    return "user:" + hashlib.sha256(owner_id.encode("utf-8")).hexdigest()


def _cipher(key: str | None) -> Fernet:
    try:
        if not key:
            raise ValueError
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError, UnicodeError, AttributeError):
        raise ValueError("A valid encryption key is required for Telegram") from None


def store_identity(session: Session, owner_id: str | None,
                   identity: TelegramIdentity, key: str | None) -> None:
    """Replace one scope atomically within the caller's transaction."""
    scope = _scope(owner_id)
    identity.validate()
    data = {"version": 1, "scope": scope, "api_id": identity.api_id,
            "api_hash": identity.api_hash, "session_string": identity.session_string}
    ciphertext = _cipher(key).encrypt(json.dumps(data).encode("utf-8")).decode("ascii")
    session.merge(TelegramCredential(scope=scope, ciphertext=ciphertext))
    session.flush()


def remove_identity(session: Session, owner_id: str | None) -> None:
    """Revoke this stored scope for future selection; never delete other scopes."""
    row = session.get(TelegramCredential, _scope(owner_id))
    if row is not None:
        session.delete(row)
        session.flush()


def has_own_identity(session: Session, owner_id: str | None) -> bool:
    """Presence only; not evidence of live authorization or shared coverage."""
    return session.get(TelegramCredential, _scope(owner_id)) is not None


def select_identity(session: Session, owner_id: str | None,
                    key: str | None) -> TelegramIdentity | None:
    """Internal storage lookup only. Downloads must use select_identity_for_url."""
    return _select_identity(session, owner_id, key, allow_shared=True)


def select_own_identity(session: Session, owner_id: str | None,
                        key: str | None) -> TelegramIdentity | None:
    """Exact scope lookup for account management; never use shared fallback."""
    return _select_identity(session, owner_id, key, allow_shared=False)


def select_identity_for_url(session: Session, owner_id: str | None,
                            key: str | None, url: str) -> TelegramIdentity | None:
    """Never use an administrator's shared account for another owner's private post.

    Personal connections retain precedence, including fail-closed invalid
    envelopes. A private channel without a personal connection is indistinguishable
    from one with no shared account. The instance administrator can use their
    own private posts through their explicitly trusted administrator scope.
    """
    lease = select_download_lease(session, owner_id, key, url)
    return lease.identity if lease else None


@dataclass(frozen=True, repr=False)
class TelegramDownloadLease:
    """Process-local connection generation; never persist or serialize."""
    identity: TelegramIdentity
    owner_id: str | None
    url: str
    scope: str
    fingerprint: str


def _selected_row(session: Session, owner_id: str | None, *, allow_shared: bool):
    row = session.get(TelegramCredential, _scope(owner_id))
    if row is None and owner_id is not None and allow_shared:
        row = session.get(TelegramCredential, ADMIN_SCOPE)
    return row


def _fingerprint(row):
    return hashlib.sha256(row.ciphertext.encode("utf-8")).hexdigest()


def select_download_lease(session: Session, owner_id: str | None,
                          key: str | None, url: str) -> TelegramDownloadLease | None:
    post = parse_telegram_post(url)
    row = _selected_row(session, owner_id, allow_shared=post.channel_id is None)
    if row is None:
        return None
    return TelegramDownloadLease(_decode_identity(row, key), owner_id, url,
                                 row.scope, _fingerprint(row))


def download_lease_current(session: Session, lease: TelegramDownloadLease) -> bool:
    """Check current precedence and exact stored generation without decrypting again."""
    post = parse_telegram_post(lease.url)
    row = _selected_row(session, lease.owner_id, allow_shared=post.channel_id is None)
    return (row is not None and row.scope == lease.scope
            and _fingerprint(row) == lease.fingerprint)


def _select_identity(session: Session, owner_id: str | None, key: str | None,
                     *, allow_shared: bool) -> TelegramIdentity | None:
    row = _selected_row(session, owner_id, allow_shared=allow_shared)
    return _decode_identity(row, key) if row is not None else None


def _decode_identity(row: TelegramCredential, key: str | None) -> TelegramIdentity:
    scope = row.scope
    try:
        data = json.loads(_cipher(key).decrypt(row.ciphertext.encode("ascii")))
        if (not isinstance(data, dict) or set(data) != {
                "version", "scope", "api_id", "api_hash", "session_string"}
                or type(data["version"]) is not int or data["version"] != 1
                or data["scope"] != scope):
            raise ValueError
        identity = TelegramIdentity(data["api_id"], data["api_hash"], data["session_string"])
        identity.validate()
        return identity
    except Exception:
        # Never pass corrupted ciphertext, key material or account details to logs.
        raise ValueError("Stored Telegram connection cannot be read; reconnect the account") from None
