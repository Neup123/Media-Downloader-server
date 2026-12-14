"""Trusted isolated-candidate credential management, not a provider connection.

Only a full-trust server may supply the owner scope; None is the instance
administrator scope. A signed user gateway must derive this value itself.
There is no network, billing or challenge-solving operation in this module.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from app.credential_scope import owner_scope
from app.engine_gate import pyload_isolated_worker_allowed
from app.optional_solver_credentials import own_key_configured, remove_key, store_key

PREFIX = "/api/v1/verification/connection"
NO_STORE = {"Cache-Control": "no-store"}


class VerificationScopeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    owner_id: str | None = Field(min_length=1, max_length=255)

    @field_validator("owner_id")
    @classmethod
    def validate_owner(cls, value):
        owner_scope(value)
        if value is not None and not value.isprintable():
            raise ValueError("Invalid owner")
        return value


class VerificationStoreIn(VerificationScopeIn):
    api_key: SecretStr = Field(min_length=8, max_length=256)


class VerificationConnectionOut(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    configured: bool


def optional_solver_router(settings, session_factory, authenticate):
    def require_candidate():
        if not pyload_isolated_worker_allowed(settings):
            raise HTTPException(404, "Verification configuration unavailable", headers=NO_STORE)

    router = APIRouter(prefix=PREFIX, tags=["engines"],
                       dependencies=[Depends(authenticate), Depends(require_candidate)])

    def operate(action, owner, value=None):
        try:
            with session_factory() as session:
                if action == "store":
                    store_key(session, owner, value, settings.encryption_key)
                elif action == "disconnect":
                    remove_key(session, owner)
                configured = own_key_configured(session, owner)
                session.commit()
                return {"configured": configured}
        except ValueError:
            raise HTTPException(422, "Invalid verification configuration or encryption key", headers=NO_STORE) from None
        except Exception:
            raise HTTPException(503, "Verification configuration unavailable", headers=NO_STORE) from None

    @router.post("/status", response_model=VerificationConnectionOut)
    def status(payload: VerificationScopeIn, response: Response):
        response.headers.update(NO_STORE)
        return operate("status", payload.owner_id)

    @router.post("/store", response_model=VerificationConnectionOut)
    def store(payload: VerificationStoreIn, response: Response):
        response.headers.update(NO_STORE)
        return operate("store", payload.owner_id, payload.api_key.get_secret_value())

    @router.post("/disconnect", response_model=VerificationConnectionOut)
    def disconnect(payload: VerificationScopeIn, response: Response):
        response.headers.update(NO_STORE)
        return operate("disconnect", payload.owner_id)

    return router
