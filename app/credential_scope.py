"""Shared scoped-credential primitives; never serialize a key or owner identifier."""
from __future__ import annotations

import hashlib

from cryptography.fernet import Fernet

ADMIN_SCOPE = "admin:instance"


def owner_scope(owner_id: str | None) -> str:
    if owner_id is None:
        return ADMIN_SCOPE
    if not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 255 or not owner_id.strip():
        raise ValueError("Invalid credential owner")
    return "user:" + hashlib.sha256(owner_id.encode("utf-8")).hexdigest()


def credential_cipher(key: str | None) -> Fernet:
    try:
        if not key:
            raise ValueError
        return Fernet(key.encode("ascii"))
    except (ValueError, TypeError, UnicodeError, AttributeError):
        raise ValueError("A valid credential encryption key is required") from None
