"""Candidate-only explicit Telegram account connection, scoped to a trusted caller.

Never pass codes, passwords
or pending objects to logs or response serializers.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from enum import StrEnum

from app.adapters.telegram_candidate import (
    TelegramIdentity, _client_from_session, _make_client, validate_api_credentials,
    revoke_telegram_identity,
)
from app.telegram_identity import _scope, has_own_identity, remove_identity, select_own_identity, select_identity_for_url, store_identity


LOGGER = logging.getLogger(__name__)


class LoginPhase(StrEnum):
    CODE = "code_required"
    PASSWORD = "password_required"
    CONNECTED = "connected"


class LoginError(ValueError):
    """Fixed, safe explanation; never contains a provider diagnostic."""


@dataclass(frozen=True, repr=False)
class _Pending:
    identity: TelegramIdentity
    phone: str
    code_hash: str
    phase: LoginPhase
    expires: float


def _new_client(api_id, api_hash):
    from telethon.sessions import StringSession
    return _client_from_session(StringSession(), api_id, api_hash)


def _needs_password(error):
    from telethon.errors import SessionPasswordNeededError
    return isinstance(error, SessionPasswordNeededError)


class TelegramLoginCoordinator:
    """One bounded, process-local writer for explicit owner-bound login attempts.

    No sockets are intentionally kept open between steps. One attempted code
    and, if requested by Telegram, one attempted second-factor password. On
    error, expiry or cancel the pending attempt is discarded; never resend
    automatically. Existing stored connections survive unsuccessful replacement.
    """

    TTL_SECONDS = 300
    COOLDOWN_SECONDS = 60
    MAX_PENDING = 32
    TIMEOUT_SECONDS = 20

    def __init__(self, session_factory, encryption_key, *,
                 new_client=_new_client, resume_client=_make_client,
                 needs_password=_needs_password, clock=time.monotonic,
                 revoker=revoke_telegram_identity):
        self._session_factory = session_factory
        self._key = encryption_key
        self._new_client = new_client
        self._resume_client = resume_client
        self._needs_password = needs_password
        self._clock = clock
        self._revoker = revoker
        self._pending = {}
        self._recent = {}
        self._lock = asyncio.Lock()

    def _prune(self, now):
        for scope, pending in list(self._pending.items()):
            if pending.expires <= now:
                self._pending.pop(scope)
        for scope, started in list(self._recent.items()):
            if started + self.COOLDOWN_SECONDS <= now:
                self._recent.pop(scope)

    async def _disconnect(self, client):
        if client is not None:
            await asyncio.wait_for(client.disconnect(), timeout=5)

    async def start(self, owner_id, api_id, api_hash, phone):
        scope = _scope(owner_id)
        validate_api_credentials(api_id, api_hash)
        if not isinstance(phone, str) or re.fullmatch(r"\+[1-9][0-9]{6,14}", phone) is None:
            raise LoginError("Enter the international phone number")
        # No provider request unless the session can be stored securely.
        from app.telegram_identity import _cipher
        _cipher(self._key)
        async with self._lock:
            now = self._clock()
            self._prune(now)
            if scope in self._pending:
                raise LoginError("A connection attempt is already pending")
            if (scope in self._recent or len(self._recent) >= self.MAX_PENDING
                    or len(self._pending) >= self.MAX_PENDING):
                raise LoginError("Connection attempts are temporarily limited")
            self._recent[scope] = now
            client = None
            try:
                try:
                    async with asyncio.timeout(self.TIMEOUT_SECONDS):
                        client = self._new_client(api_id, api_hash)
                        await client.connect()
                        if await client.is_user_authorized():
                            raise LoginError("Expected a fresh connection attempt")
                        sent = await client.send_code_request(phone)
                        code_hash = getattr(sent, "phone_code_hash", None)
                        if not isinstance(code_hash, str) or not 1 <= len(code_hash) <= 512:
                            raise LoginError("Telegram did not provide a login challenge")
                        identity = TelegramIdentity(api_id, api_hash, client.session.save())
                        identity.validate()
                finally:
                    await self._disconnect(client)
                if self._clock() >= now + self.TTL_SECONDS:
                    raise LoginError("Connection attempt expired")
                self._pending[scope] = _Pending(
                    identity, phone, code_hash, LoginPhase.CODE, now + self.TTL_SECONDS,
                )
                return LoginPhase.CODE
            except asyncio.CancelledError:
                raise
            except LoginError:
                raise
            except Exception:
                raise LoginError("Telegram could not start the connection; try again later") from None

    async def complete(self, owner_id, *, code=None, password=None):
        scope = _scope(owner_id)
        async with self._lock:
            self._prune(self._clock())
            pending = self._pending.get(scope)
            if pending is None:
                raise LoginError("No current connection attempt")
            if pending.phase == LoginPhase.CODE:
                if (password is not None or not isinstance(code, str)
                        or re.fullmatch(r"[0-9]{4,10}", code) is None):
                    raise LoginError("Enter the Telegram login code")
            elif pending.phase == LoginPhase.PASSWORD:
                if code is not None or not isinstance(password, str) or not 1 <= len(password) <= 256:
                    raise LoginError("Enter the Telegram second-factor password")
            else:
                raise LoginError("No current connection attempt")
            # Consume before contacting Telegram. An error cannot replay it.
            self._pending.pop(scope)
            client = None
            next_pending = None
            newly_authorized = False
            stored = False
            try:
                try:
                    async with asyncio.timeout(self.TIMEOUT_SECONDS):
                        client = self._resume_client(pending.identity)
                        await client.connect()
                        if await client.is_user_authorized():
                            raise LoginError("Unexpected already-authorized login attempt")
                        try:
                            if pending.phase == LoginPhase.CODE:
                                await client.sign_in(
                                    phone=pending.phone, code=code, phone_code_hash=pending.code_hash,
                                )
                            else:
                                await client.sign_in(password=password)
                        except Exception as error:
                            if pending.phase != LoginPhase.CODE or not self._needs_password(error):
                                raise
                            identity = TelegramIdentity(
                                pending.identity.api_id, pending.identity.api_hash, client.session.save(),
                            )
                            identity.validate()
                            next_pending = _Pending(
                                identity, pending.phone, pending.code_hash,
                                LoginPhase.PASSWORD, pending.expires,
                            )
                        if next_pending is None:
                            newly_authorized = await client.is_user_authorized()
                            if not newly_authorized:
                                raise LoginError("Telegram did not authorize the connection")
                        if self._clock() >= pending.expires:
                            raise LoginError("Connection attempt expired")
                        if next_pending is None:
                            account = await client.get_me()
                            if account is None or getattr(account, "bot", False):
                                raise LoginError("A personal Telegram account is required")
                            connected_identity = TelegramIdentity(
                                pending.identity.api_id, pending.identity.api_hash, client.session.save(),
                            )
                            connected_identity.validate()
                            try:
                                with self._session_factory() as session:
                                    store_identity(session, owner_id, connected_identity, self._key)
                                    session.commit()
                                stored = True
                            except Exception:
                                raise LoginError("Could not save the connection securely") from None
                finally:
                    # Revoke only a session newly authorized by this attempt
                    # if it was not stored. Never touch an old saved account.
                    if newly_authorized and not stored:
                        try:
                            await asyncio.wait_for(client.log_out(), timeout=5)
                        except Exception:
                            pass
                    try:
                        await self._disconnect(client)
                    except Exception:
                        if not stored:
                            raise
                        # The durable transaction already committed. Do not
                        # tell the caller to repeat a completed login. Report
                        # only a fixed cleanup diagnostic, never provider data.
                        LOGGER.warning("telegram_candidate_committed_disconnect_failed")
                if next_pending is not None:
                    self._pending[scope] = next_pending
                    return LoginPhase.PASSWORD
                return LoginPhase.CONNECTED
            except asyncio.CancelledError:
                raise
            except LoginError:
                raise
            except Exception:
                raise LoginError("Telegram could not complete the connection; start again") from None

    async def view(self, owner_id):
        """Own configuration and current attempt only; never disclose shared coverage."""
        scope = _scope(owner_id)
        async with self._lock:
            self._prune(self._clock())
            pending = self._pending.get(scope)
            with self._session_factory() as session:
                configured = has_own_identity(session, owner_id)
            return {"configured": configured, "pending": pending.phase if pending else None}

    async def eligibility(self, owner_id, url):
        """Read only: same selection as job admission; never contact Telegram."""
        from app.adapters.telegram_candidate import parse_telegram_post
        parse_telegram_post(url)
        with self._session_factory() as session:
            try:
                eligible = select_identity_for_url(session, owner_id, self._key, url) is not None
            except ValueError:
                # A corrupt selected generation is not usable. Never reveal
                # whether an unavailable generation was personal or shared.
                eligible = False
        return {"required": not eligible}

    async def disconnect(self, owner_id):
        """Commit exact-scope removal, then attempt logout of that session alone."""
        scope = _scope(owner_id)
        async with self._lock:
            self._prune(self._clock())
            self._pending.pop(scope, None)
            identity = None
            try:
                with self._session_factory() as session:
                    existed = has_own_identity(session, owner_id)
                    if existed:
                        try:
                            identity = select_own_identity(session, owner_id, self._key)
                        except ValueError:
                            # A corrupt envelope must not prevent local removal.
                            pass
                        remove_identity(session, owner_id)
                        session.commit()
            except Exception:
                raise LoginError("Could not remove the stored connection") from None
            if not existed:
                return {"removed": False, "remote_revoked": None}
            revoked = False
            if identity is not None:
                try:
                    revoked = await self._revoker(identity) is True
                except Exception:
                    pass
            return {"removed": True, "remote_revoked": revoked}

    async def cancel(self, owner_id):
        scope = _scope(owner_id)
        async with self._lock:
            self._prune(self._clock())
            self._pending.pop(scope, None)

    async def close(self):
        async with self._lock:
            self._pending.clear()
            self._recent.clear()
