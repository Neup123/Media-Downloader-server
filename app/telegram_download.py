"""Internal guarded Telegram dispatch using the existing adapter and credential store."""
from __future__ import annotations

import asyncio

from app.adapters.telegram_candidate import run_telegram_candidate
from app.engine_failures import EngineFailure, EngineFailureKind
from app.telegram_identity import download_lease_current, select_download_lease

LEASE_CHECK_SECONDS = 1.0


async def run_scoped_telegram(*, session_factory, encryption_key, owner_id, url, workdir,
                              on_progress, on_log, is_cancelled, transport=None):
    """Use one exact credential generation; never switch accounts mid-transfer."""
    with session_factory() as session:
        try:
            lease = select_download_lease(session, owner_id, encryption_key, url)
        except ValueError:
            raise EngineFailure(EngineFailureKind.AUTH_REQUIRED, "Telegram connection is unavailable") from None
    if lease is None:
        raise EngineFailure(EngineFailureKind.AUTH_REQUIRED, "Telegram connection is required")

    async def check():
        if await is_cancelled():
            raise asyncio.CancelledError
        with session_factory() as session:
            if not download_lease_current(session, lease):
                raise EngineFailure(EngineFailureKind.AUTH_REQUIRED, "Telegram connection changed; retry")

    async def checked_cancelled():
        await check()
        return False

    async def checked_progress(data):
        await check()
        await on_progress(data)

    await check()
    task = asyncio.create_task((transport or run_telegram_candidate)(
        url=url, identity=lease.identity, workdir=workdir, on_progress=checked_progress,
        on_log=on_log, is_cancelled=checked_cancelled,
    ))
    try:
        # Revocation must also be observed while the provider makes no
        # progress. This watchdog exists only for this invocation.
        while not task.done():
            await asyncio.wait({task}, timeout=LEASE_CHECK_SECONDS)
            await check()
        return await task
    finally:
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
