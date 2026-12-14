"""Translate only safely representable, owner-authorized cookie exports.

Cobalt's native JSON format is a flat Cookie header per provider, not a
browser cookie jar. Never widen a host-only or path-specific cookie. No
credential-bearing request uses the shared anonymous daemon.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import urlsplit

from app.cookies import (cookie_source_path, current_cookie_auth_fingerprint, provided_cookie_dir,
                         provided_cookie_for_url, read_cookie_file,
                         validate_owner_cookie_selection, validate_provided_cookie_export)

FAMILIES = {
    "instagram.com": ("instagram", "instagram.com"),
    "www.instagram.com": ("instagram", "instagram.com"),
    "youtube.com": ("youtube", "youtube.com"),
    "www.youtube.com": ("youtube", "youtube.com"),
    "m.youtube.com": ("youtube", "youtube.com"),
}
TOKEN = re.compile(r"[!#$%&'*+.^_\x60|~0-9A-Za-z-]+")
COOKIE_VALUE = re.compile(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]*")


def translate_cookie_export(url: str, content: bytes, *, now: float | None = None) -> dict:
    parts = urlsplit(url)
    family = FAMILIES.get(parts.hostname)
    if parts.scheme != "https" or family is None:
        raise ValueError("No compatible cobalt cookie provider")
    service, domain = family
    validate_provided_cookie_export(content, parts.hostname)
    selected = {}
    cutoff = time.time() if now is None else now
    for line in content.decode("utf-8").splitlines()[1:]:
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        host, subdomains, path, secure, expiry, name, value = line.split("\t")
        # Cobalt may use several hosts in the same service family. Only a
        # root-wide, explicitly domain-scoped secure cookie is representable.
        if (host.lower() != "." + domain or subdomains != "TRUE" or path != "/"
                or secure != "TRUE" or (int(expiry) and int(expiry) <= cutoff)):
            continue
        if (name in selected or name in {"__proto__", "constructor", "prototype"}
                or not TOKEN.fullmatch(name) or not COOKIE_VALUE.fullmatch(value)):
            raise ValueError("Cookie export cannot be represented safely")
        selected[name] = value
    header = "; ".join(name + "=" + value for name, value in selected.items())
    if not header or len(header) > 8192:
        raise ValueError("No safely representable cobalt cookie header")
    return {service: [header]}


def selected_cookie_payload(*, settings, owner_id: str, url: str,
                            directory: Path, filename: str) -> dict:
    """Reuse the vault's existing exact owner/hostname or provisioned scope."""
    if not owner_id or not settings.encryption_key:
        raise ValueError("An owner-scoped encrypted cookie vault is required")
    source = cookie_source_path(directory, filename)
    if directory == settings.data_dir / "cookies":
        validate_owner_cookie_selection(owner_id, url, filename)
    elif directory == provided_cookie_dir(settings.data_dir):
        if source != provided_cookie_for_url(settings.data_dir, url):
            raise ValueError("Invalid provisioned cookie selection")
    else:
        raise ValueError("Invalid cookie directory")
    if current_cookie_auth_fingerprint(source) is None:
        raise ValueError("An encrypted cookie export is required")
    return translate_cookie_export(url, read_cookie_file(source, settings.encryption_key))
