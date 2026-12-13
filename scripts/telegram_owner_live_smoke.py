"""Operator-only Telegram live candidate smoke.

Run in a private local terminal, never CI or a shared terminal transcript.
No credentials, account identifiers, URLs or content appear in the report.
"""
from __future__ import annotations

import asyncio
import getpass
import hashlib
import logging
import re
import sys
import tempfile
import warnings
from importlib.metadata import version
from pathlib import Path

from cryptography.fernet import Fernet

from app.adapters.telegram_candidate import _make_client, parse_telegram_post, run_telegram_candidate
from app.db import initialize_database, make_engine, make_session_factory
from app.telegram_identity import remove_identity, select_identity
from app.telegram_login_candidate import LoginPhase, TelegramLoginCoordinator

OWNER = "operator-smoke"
MAX_BYTES = 16 * 1024 * 1024


def secret(prompt):
    # getpass must not fall back to echoing input.
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


async def revoke(identity, factory=_make_client):
    client = None
    try:
        async with asyncio.timeout(20):
            client = factory(identity)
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


async def exercise(root, *, prompt=secret, coordinator_factory=TelegramLoginCoordinator,
                   download=run_telegram_candidate, revoke_session=revoke, report=print):
    key = Fernet.generate_key().decode("ascii")
    engine = make_engine("sqlite:///" + str(root / "identity.db"))
    coordinator = None
    sessions = None
    successful = False
    revoked = False
    phase = "prepare"
    try:
        initialize_database(engine)
        sessions = make_session_factory(engine)
        # Review and validate the specific source before requesting a login.
        url = prompt("Authorized single Telegram post URL: ")
        parse_telegram_post(url)
        expected = prompt("SHA-256 of your original uploaded test document: ").lower()
        if re.fullmatch(r"[a-f0-9]{64}", expected) is None:
            raise ValueError("Invalid checksum")
        api_id = int(prompt("Telegram application API ID: "))
        api_hash = prompt("Telegram application API hash: ")
        phone = prompt("Telegram account phone in international format: ")
        coordinator = coordinator_factory(sessions, key)
        phase = "login"
        challenge = await coordinator.start(OWNER, api_id, api_hash, phone)
        if challenge != LoginPhase.CODE:
            raise RuntimeError("Unexpected challenge")
        result = await coordinator.complete(OWNER, code=prompt("Telegram login code: "))
        if result == LoginPhase.PASSWORD:
            result = await coordinator.complete(OWNER, password=prompt("Telegram 2FA password: "))
        if result != LoginPhase.CONNECTED:
            raise RuntimeError("Connection failed")
        phase = "encrypted_storage"
        with sessions() as session:
            identity = select_identity(session, OWNER, key)
            if identity is None or select_identity(session, "other-owner", key) is not None:
                raise RuntimeError("Scope verification failed")
        report("TELEGRAM_LOGIN_AND_ENCRYPTED_SCOPE=PASS")
        phase = "download"

        async def progress(data):
            if (data.get("downloaded_bytes", 0) > MAX_BYTES
                    or (data.get("total_bytes") or 0) > MAX_BYTES):
                raise ValueError("Test document exceeds limit")

        async def log(_):
            pass

        async def cancelled():
            return False

        work = root / "work"
        async with asyncio.timeout(120):
            paths = await download(url=url, identity=identity, workdir=work,
                                   on_progress=progress, on_log=log, is_cancelled=cancelled)
        if len(paths) != 1 or paths[0].parent != work or paths[0].is_symlink():
            raise RuntimeError("Unexpected output")
        if not 0 < paths[0].stat().st_size <= MAX_BYTES:
            raise RuntimeError("Unexpected output size")
        with paths[0].open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise RuntimeError("Checksum mismatch")
        if list(work.iterdir()) != paths:
            raise RuntimeError("Unexpected residual output")
        report("TELEGRAM_AUTHORIZED_DOCUMENT_SHA256=PASS")
        successful = True
    except (Exception, asyncio.CancelledError):
        report("TELEGRAM_OWNER_SMOKE_FAILED_STAGE=" + phase)
    finally:
        # A committed session may exist even if a later stage fails.
        try:
            if coordinator is not None:
                await coordinator.close()
            if sessions is not None:
                with sessions() as session:
                    saved = select_identity(session, OWNER, key)
                if saved is not None:
                    revoked = await revoke_session(saved)
                    with sessions() as session:
                        remove_identity(session, OWNER)
                        session.commit()
                    report("TELEGRAM_TEMP_SESSION_REMOTE_LOGOUT=" + ("PASS" if revoked else "UNCONFIRMED"))
                elif phase == "prepare":
                    revoked = True
        except (Exception, asyncio.CancelledError):
            report("TELEGRAM_TEMP_SESSION_REMOTE_LOGOUT=UNCONFIRMED")
            revoked = False
        finally:
            engine.dispose()
    return successful and revoked


def main():
    if len(sys.argv) != 1 or not sys.stdin.isatty() or not sys.stderr.isatty():
        print("Run only in a private interactive terminal; no arguments or piped secrets.")
        return 2
    if version("telethon") != "1.45.0":
        print("Install the reviewed candidate dependency lock first.")
        return 2
    if input("Test only your own authorized small document and revoke the new session afterward. Type YES: ") != "YES":
        return 2
    # Prevent provider exceptions or log records leaking account details.
    logging.disable(logging.CRITICAL)
    try:
        with tempfile.TemporaryDirectory(prefix="telegram-owner-smoke-") as directory:
            passed = asyncio.run(exercise(Path(directory)))
    except (Exception, KeyboardInterrupt):
        passed = False
    if not passed:
        print("Review Telegram Settings > Devices and terminate the temporary test session if present.")
    print("TELEGRAM_OWNER_LIVE_SMOKE=" + ("PASS" if passed else "FAIL"))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
