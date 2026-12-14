"""Trusted Core connection API for an explicitly guarded candidate runtime.

The API key is a full-trust server credential, not an end-user identity.
A signed Nextcloud gateway must derive the owner ID itself.
"""
from __future__ import annotations

import os
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator

from app.telegram_identity import _cipher, _scope
from app.telegram_login_candidate import LoginError, LoginPhase, TelegramLoginCoordinator

PREFIX = "/api/v1/telegram/connection"
TELETHON_VERSION = "1.45.0"


def candidate_runtime_ready(settings) -> bool:
    """Fail closed; the operator must also have verified the shared egress namespace."""
    if (not settings.telegram_guarded_runtime or settings.allow_private_targets
            or settings.allow_private_webdav_targets or settings.allow_insecure_webdav
            or not settings.api_token):
        return False
    try:
        _cipher(settings.encryption_key)
        status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
        return (os.geteuid() == 10001 and version("telethon") == TELETHON_VERSION
                and all(int(status[name].strip(), 16) == 0 for name in ("CapEff", "CapPrm", "CapBnd"))
                and status["NoNewPrivs"].strip() == "1")
    except Exception:
        return False


def create_telegram_coordinator(settings, session_factory):
    if not settings.telegram_guarded_runtime:
        return None
    if not candidate_runtime_ready(settings):
        raise RuntimeError("Telegram candidate requires the reviewed guarded runtime and encryption configuration")
    return TelegramLoginCoordinator(session_factory, settings.encryption_key)


class ScopeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    owner_id: str | None = Field(min_length=1, max_length=255)

    @field_validator("owner_id")
    @classmethod
    def validate_owner(cls, value):
        _scope(value)
        if value is not None and any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Invalid owner")
        return value


class EligibilityIn(ScopeIn):
    url: str = Field(min_length=8, max_length=4096)


class EligibilityOut(BaseModel):
    required: bool


class StartIn(ScopeIn):
    api_id: int = Field(ge=1, le=2**31 - 1)
    api_hash: SecretStr = Field(min_length=32, max_length=32)
    phone: SecretStr = Field(min_length=8, max_length=16)


class CompleteIn(ScopeIn):
    code: SecretStr | None = Field(default=None, min_length=4, max_length=10)
    password: SecretStr | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def one_challenge(self):
        if (self.code is None) == (self.password is None):
            raise ValueError("Exactly one challenge response required")
        return self


class ConnectionView(BaseModel):
    configured: bool
    pending: Literal[LoginPhase.CODE, LoginPhase.PASSWORD] | None


class PhaseOut(BaseModel):
    phase: LoginPhase


class CancelOut(BaseModel):
    cancelled: bool


class DisconnectOut(BaseModel):
    removed: bool
    remote_revoked: bool | None


def telegram_router(coordinator, authenticate):
    def require_candidate():
        if coordinator is None:
            raise HTTPException(404, detail="Telegram connection unavailable")

    router = APIRouter(prefix=PREFIX, tags=["engines"],
                       dependencies=[Depends(authenticate), Depends(require_candidate)])

    async def invoke(operation):
        try:
            return await operation
        except LoginError as exc:
            # LoginError is the coordinator's fixed, provider-independent user wording.
            raise HTTPException(422, detail=str(exc)) from None
        except ValueError:
            raise HTTPException(422, detail="Invalid Telegram connection request") from None
        except Exception:
            raise HTTPException(503, detail="Telegram connection operation unavailable") from None

    @router.post("/status", response_model=ConnectionView)
    async def status(payload: ScopeIn, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await invoke(coordinator.view(payload.owner_id))

    @router.post("/eligibility", response_model=EligibilityOut)
    async def eligibility(payload: EligibilityIn, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await invoke(coordinator.eligibility(payload.owner_id, payload.url))

    @router.post("/start", response_model=PhaseOut)
    async def start(payload: StartIn, response: Response):
        response.headers["Cache-Control"] = "no-store"
        phase = await invoke(coordinator.start(payload.owner_id, payload.api_id,
                                               payload.api_hash.get_secret_value(),
                                               payload.phone.get_secret_value()))
        return {"phase": phase}

    @router.post("/complete", response_model=PhaseOut)
    async def complete(payload: CompleteIn, response: Response):
        response.headers["Cache-Control"] = "no-store"
        phase = await invoke(coordinator.complete(
            payload.owner_id,
            code=payload.code.get_secret_value() if payload.code else None,
            password=payload.password.get_secret_value() if payload.password else None,
        ))
        return {"phase": phase}

    @router.post("/cancel", response_model=CancelOut)
    async def cancel(payload: ScopeIn, response: Response):
        response.headers["Cache-Control"] = "no-store"
        await invoke(coordinator.cancel(payload.owner_id))
        return {"cancelled": True}

    @router.post("/disconnect", response_model=DisconnectOut)
    async def disconnect(payload: ScopeIn, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await invoke(coordinator.disconnect(payload.owner_id))

    return router
