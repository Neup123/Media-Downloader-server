"""One admission policy for registry, submission and scheduler.

Extracted from #173, adapted to the canonical registry on main. A missing
row uses the canonical registry default (enabled for existing engines). A disabled engine is not
admitted; already running transfers finish normally, and queued work remains
queued until enabled or explicitly cancelled. No new job statuses.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import EnginePolicy
from app.engine_registry import ENGINE_NAMES, ENGINE_REGISTRY


def disabled_engines(session: Session) -> set[str]:
    saved = {row.engine: row.enabled for row in session.scalars(select(EnginePolicy)).all()}
    return {name for name in ENGINE_NAMES if not saved.get(
        name, ENGINE_REGISTRY[name].get("default_enabled", True))}


def engine_permitted(session: Session, engine: str) -> bool:
    if engine not in ENGINE_NAMES:
        return False
    row = session.get(EnginePolicy, engine)
    return row.enabled if row is not None else ENGINE_REGISTRY[engine].get("default_enabled", True)


def set_engine_enabled(session: Session, engine: str, enabled: bool) -> bool:
    if engine not in ENGINE_NAMES or type(enabled) is not bool:
        raise ValueError("Invalid engine policy")
    row = session.get(EnginePolicy, engine)
    if row is None:
        row = EnginePolicy(engine=engine, enabled=enabled)
        session.add(row)
    else:
        row.enabled = enabled
    session.commit()
    session.refresh(row)
    return row.enabled


def pyload_isolated_worker_allowed(settings) -> bool:
    """Candidate-only dispatch; no production or public registry admission."""
    if (not settings.pyload_isolated_candidate_worker
            or settings.allow_private_targets
            or settings.pyload_api_url != "http://127.0.0.1:8000"
            or not settings.pyload_api_key
            or not settings.pyload_shared_root
            or not settings.pyload_command):
        return False
    import os
    import socket
    from pathlib import Path
    try:
        if os.geteuid() != 10001 or set(name for _, name in socket.if_nameindex()) != {"lo"}:
            return False
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
        return (all(int(status[name].strip(), 16) == 0 for name in ("CapEff", "CapPrm", "CapBnd"))
                and all(line.split()[1] != "00000000" for line in Path("/proc/net/route").read_text().splitlines()[1:]))
    except (OSError, ValueError, KeyError, IndexError, AttributeError):
        return False


def pyload_candidate_permitted(session: Session, settings) -> bool:
    from app.background_services import service_mode, ServiceMode
    return pyload_isolated_worker_allowed(settings) and service_mode(session, "pyload") != ServiceMode.OFF


def telegram_candidate_permitted(settings) -> bool:
    """Internal candidate jobs only; no public engine registry admission."""
    from app.telegram_gateway import candidate_runtime_ready
    return candidate_runtime_ready(settings)
