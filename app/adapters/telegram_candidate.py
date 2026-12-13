"""Isolated Telethon candidate for explicitly authorized Telegram channel posts.

No production engine admission, login flow, storage, or network policy is
introduced here. The caller must supply an owner-authorized session and a
guarded, private fresh workspace. Never fetch protected/ephemeral media.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from app.engine_failures import EngineFailure, EngineFailureKind
from app.security import validate_target_url


@dataclass(frozen=True)
class TelegramPost:
    username: str | None
    channel_id: int | None
    message_id: int


@dataclass(frozen=True, repr=False)
class TelegramIdentity:
    api_id: int
    api_hash: str = field(repr=False)
    session_string: str = field(repr=False)

    def validate(self) -> None:
        validate_api_credentials(self.api_id, self.api_hash)
        if (not isinstance(self.session_string, str)
                or not 2 <= len(self.session_string) <= 512
                or re.fullmatch(r"[A-Za-z0-9_=-]+", self.session_string) is None):
            raise ValueError("Invalid Telegram connection material")


def validate_api_credentials(api_id: int, api_hash: str) -> None:
    if (type(api_id) is not int or not 1 <= api_id <= 2**31 - 1
            or not isinstance(api_hash, str)
            or re.fullmatch(r"[a-fA-F0-9]{32}", api_hash) is None):
        raise ValueError("Invalid Telegram connection material")


def parse_telegram_post(url: str) -> TelegramPost:
    """One exact HTTPS channel post, never an invite, user chat or collection."""
    parsed = urlsplit(validate_target_url(url, "generic"))
    if (parsed.scheme != "https"
            or parsed.hostname not in {"t.me", "www.t.me", "telegram.me", "www.telegram.me"}
            or parsed.port not in (None, 443) or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise ValueError("Expected a single HTTPS Telegram channel post")
    public = re.fullmatch(r"/(?:s/)?([A-Za-z][A-Za-z0-9_]{2,31})/([1-9][0-9]{0,9})/?", parsed.path)
    private = re.fullmatch(r"/c/([1-9][0-9]{0,12})/([1-9][0-9]{0,9})/?", parsed.path)
    if private:
        channel, message = map(int, private.groups())
        if message <= 2**31 - 1 and channel <= 2**53 - 1:
            return TelegramPost(None, channel, message)
    if public:
        username, message = public.groups()
        if username.lower() not in {"joinchat", "addstickers", "addemoji", "proxy", "share", "iv", "login", "s"} and int(message) <= 2**31 - 1:
            return TelegramPost(username, None, int(message))
    raise ValueError("Expected a single HTTPS Telegram channel post")


def _make_client(identity: TelegramIdentity):
    # Lazy import: no production dependency or implicit connection.
    from telethon.sessions import StringSession

    identity.validate()
    session = StringSession(identity.session_string)
    # A StringSession carries a server address: do not dial a private/local
    # address supplied by a session export. Host-level egress remains required.
    if (not session.auth_key or not ipaddress.ip_address(session.server_address).is_global
            or session.port != 443 or not 1 <= session.dc_id <= 5):
        raise ValueError("Invalid Telegram session endpoint")
    return _client_from_session(session, identity.api_id, identity.api_hash)


def _client_from_session(session, api_id: int, api_hash: str):
    from telethon import TelegramClient

    validate_api_credentials(api_id, api_hash)
    return TelegramClient(
        session, api_id, api_hash, timeout=10,
        request_retries=0, connection_retries=0, auto_reconnect=False,
        flood_sleep_threshold=0,
    )


async def _resolve_channel(client, post: TelegramPost):
    if post.username is not None:
        entity = await client.get_entity(post.username)
    else:
        entity = None
        # A StringSession has no cached channel access hashes. Use only an
        # already accessible dialog; never join chats or guess access hashes.
        async for dialog in client.iter_dialogs(limit=200):
            if getattr(dialog, "is_channel", False) and getattr(dialog.entity, "id", None) == post.channel_id:
                entity = dialog.entity
                break
    if (entity is None or not (getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False))
            or getattr(entity, "noforwards", False)):
        raise EngineFailure(EngineFailureKind.ACCESS_DENIED, "Telegram channel is unavailable or protected")
    return entity


async def run_telegram_candidate(*, url: str, identity: TelegramIdentity,
                                 workdir: Path, on_progress, on_log, is_cancelled,
                                 client_factory=None) -> list[Path]:
    """Fetch one photo/document using an already authorized account.

    The caller owns job deadlines and the authorization boundary. Transport
    errors are redacted; one incomplete file is never handed to delivery.
    """
    post = parse_telegram_post(url)
    identity.validate()
    if workdir.is_symlink():
        raise ValueError("Telegram requires a real workspace")
    workdir.mkdir(parents=True, exist_ok=True)
    if any(workdir.iterdir()):
        raise ValueError("Telegram requires a fresh workspace")
    if await is_cancelled():
        raise asyncio.CancelledError
    client = None
    partial = None
    output = None
    complete = False
    try:
        try:
            client = (client_factory or _make_client)(identity)
            await client.connect()
            if not await client.is_user_authorized():
                raise EngineFailure(EngineFailureKind.AUTH_REQUIRED, "Telegram session is not authorized")
            entity = await _resolve_channel(client, post)
            message = await client.get_messages(entity, ids=post.message_id)
            if not message or getattr(message, "id", None) != post.message_id:
                raise EngineFailure(EngineFailureKind.NOT_FOUND, "Telegram post is unavailable")
            media = getattr(message, "media", None)
            if (getattr(message, "noforwards", False) or getattr(media, "ttl_seconds", None)):
                raise EngineFailure(EngineFailureKind.ACCESS_DENIED, "Telegram post is protected")
            document = getattr(media, "document", None)
            photo = getattr(media, "photo", None)
            if not (document or photo):
                raise EngineFailure(EngineFailureKind.UNSUPPORTED, "Telegram post has no supported media")
            expected = getattr(document, "size", None) if document else None
            if document and (type(expected) is not int or expected <= 0):
                raise EngineFailure(EngineFailureKind.NO_OUTPUT, "Invalid Telegram document size")
            suffix = getattr(getattr(message, "file", None), "ext", None)
            if not isinstance(suffix, str) or re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", suffix) is None:
                suffix = ".bin"
            output = workdir / f"telegram_{post.message_id}{suffix.lower()}"
            partial = workdir / (output.name + ".part")
            if await is_cancelled():
                raise asyncio.CancelledError
            async def progress(current, total):
                if await is_cancelled():
                    raise asyncio.CancelledError
                if type(current) is not int or current < 0:
                    return
                known = total if type(total) is int and total > 0 else None
                await on_progress({
                    "state": "downloading", "downloaded_bytes": current,
                    "total_bytes": known, "percent": min(100, 100 * current / known) if known else None,
                })
            await on_log("Downloading authorized Telegram post")
            # Passing a file object keeps remote filenames out of filesystem
            # path selection. Do not trust a path returned by the library.
            with partial.open("xb") as stream:
                result = await client.download_media(message, file=stream, progress_callback=progress)
                stream.flush()
                os.fsync(stream.fileno())
            size = partial.stat().st_size
            if result is None or size <= 0 or (expected is not None and size != expected):
                raise EngineFailure(EngineFailureKind.NO_OUTPUT, "Incomplete Telegram media")
            if await is_cancelled():
                raise asyncio.CancelledError
            output.hardlink_to(partial)
            partial.unlink()
            partial = None
        finally:
            if client is not None:
                await asyncio.wait_for(client.disconnect(), timeout=10)
        if await is_cancelled():
            raise asyncio.CancelledError
        complete = True
        return [output]
    except (asyncio.CancelledError, EngineFailure):
        raise
    except Exception:
        # MTProto exceptions can include account/peer data or endpoint details.
        raise EngineFailure(EngineFailureKind.UNKNOWN, "Telegram transport failed") from None
    finally:
        if partial is not None:
            partial.unlink(missing_ok=True)
        if output is not None and not complete:
            output.unlink(missing_ok=True)


async def revoke_telegram_identity(identity: TelegramIdentity, client_factory=None) -> bool:
    """Best-effort logout of exactly the supplied, already scoped session.

    Local removal is the caller's separate transaction. No provider
    diagnostics or account information are returned or logged.
    """
    client = None
    try:
        async with asyncio.timeout(20):
            client = (client_factory or _make_client)(identity)
            await client.connect()
            if not await client.is_user_authorized():
                return True
            return await client.log_out() is True
    except Exception:
        return False
    finally:
        if client is not None:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                pass
