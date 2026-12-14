"""Storage only. No provider traffic, billing, challenge processing or key validation.

The authenticated gateway owns scope derivation. Personal configuration takes
precedence; corrupt personal material does not silently select a billed
administrator account. Scope and credential kind are bound inside the envelope.
"""
from __future__ import annotations

import json

from sqlalchemy.orm import Session

from app.credential_scope import ADMIN_SCOPE, credential_cipher, owner_scope
from app.db import OptionalSolverCredential

_KIND = "optional-verification-service"


def _scope(owner_id: str | None) -> str:
    if owner_id is not None and (not isinstance(owner_id, str) or not owner_id.isprintable()):
        raise ValueError("Invalid credential owner")
    return owner_scope(owner_id)


def _valid_key(value: str) -> bool:
    return isinstance(value, str) and 8 <= len(value) <= 256 and all(33 <= ord(c) <= 126 for c in value)


def store_key(session: Session, owner_id: str | None, value: str, encryption_key: str | None) -> None:
    scope = _scope(owner_id)
    if not _valid_key(value):
        raise ValueError("Invalid optional verification credential")
    data = {"version": 1, "kind": _KIND, "scope": scope, "key": value}
    encrypted = credential_cipher(encryption_key).encrypt(json.dumps(data).encode("utf-8")).decode("ascii")
    session.merge(OptionalSolverCredential(scope=scope, ciphertext=encrypted))
    session.flush()


def remove_key(session: Session, owner_id: str | None) -> None:
    row = session.get(OptionalSolverCredential, _scope(owner_id))
    if row is not None:
        session.delete(row)
        session.flush()


def own_key_configured(session: Session, owner_id: str | None) -> bool:
    """Presence only; does not expose a shared configuration or validate the key."""
    return session.get(OptionalSolverCredential, _scope(owner_id)) is not None


def select_key(session: Session, owner_id: str | None, encryption_key: str | None) -> str | None:
    """Internal selection only; no external request or automatic payment."""
    row = session.get(OptionalSolverCredential, _scope(owner_id))
    if row is None and owner_id is not None:
        row = session.get(OptionalSolverCredential, ADMIN_SCOPE)
    if row is None:
        return None
    try:
        data = json.loads(credential_cipher(encryption_key).decrypt(row.ciphertext.encode("ascii")))
        if (not isinstance(data, dict) or set(data) != {"version", "kind", "scope", "key"}
                or type(data["version"]) is not int or data["version"] != 1
                or data["kind"] != _KIND or data["scope"] != row.scope or not _valid_key(data["key"])):
            raise ValueError
        return data["key"]
    except Exception:
        raise ValueError("Stored verification credential cannot be read; replace or remove it") from None
