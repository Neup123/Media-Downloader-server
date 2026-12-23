"""Trusted server-side manual challenge API, candidate-only.

The gateway derives owner_id from its signed identity, never from browser
input. The API key authenticates a trusted server, not an end user.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, TypeAdapter, field_validator, model_validator

from app.adapters.pyload_candidate import valid_manual_answer
from app.engine_gate import pyload_isolated_worker_allowed
from app.pyload_manual_choice import interactive_choice

PREFIX = "/api/v1/pyload/manual"
_NO_STORE = {"Cache-Control": "no-store"}


JOB_ID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"


class ManualOwnerIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    owner_id: str = Field(min_length=1, max_length=255)

    @field_validator("owner_id")
    @classmethod
    def validate_owner(cls, value):
        if not value.strip() or not value.isprintable():
            raise ValueError("Invalid owner")
        return value


class ManualScopeIn(ManualOwnerIn):
    job_id: str = Field(pattern=JOB_ID_PATTERN)


class ManualWaitingOut(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    job_id: str = Field(pattern=JOB_ID_PATTERN)
    seconds_remaining: int = Field(ge=1, le=3600)


class ManualAnswerIn(ManualScopeIn):
    verification_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    answer: SecretStr = Field(min_length=1, max_length=128)


class ManualTaskBase(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    verification_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    seconds_remaining: int = Field(ge=1, le=3600)


class ManualImageOut(ManualTaskBase):
    image_mime: Literal["image/png", "image/jpeg"]
    image_base64: str = Field(min_length=1, max_length=131072)


class ManualChoiceOut(ManualTaskBase):
    kind: Literal["interactive"]
    prompt: str = Field(min_length=1, max_length=240)
    choices: list[str] = Field(min_length=2, max_length=6)

    @model_validator(mode="after")
    def validate_choice(self):
        if interactive_choice({"prompt": self.prompt, "choices": self.choices}) is None:
            raise ValueError("Invalid interactive task")
        return self


ManualTaskOut = ManualImageOut | ManualChoiceOut
_TASK_MODEL = TypeAdapter(ManualTaskOut)


class ManualAnswerOut(BaseModel):
    accepted: bool


def pyload_manual_router(settings, manager, authenticate):
    def require_candidate():
        if not pyload_isolated_worker_allowed(settings):
            raise HTTPException(404, "Manual challenge unavailable", headers=_NO_STORE)

    router = APIRouter(prefix=PREFIX, tags=["engines"],
                       dependencies=[Depends(authenticate), Depends(require_candidate)])

    @router.post("/waiting", response_model=list[ManualWaitingOut])
    async def waiting(payload: ManualOwnerIn, response: Response):
        response.headers.update(_NO_STORE)
        try:
            rows = await manager().list_pyload_manual_waiting(payload.owner_id)
            return [ManualWaitingOut.model_validate(row) for row in rows]
        except Exception:
            raise HTTPException(503, "Manual challenge unavailable", headers=_NO_STORE) from None

    @router.post("/task", response_model=ManualTaskOut)
    async def task(payload: ManualScopeIn, response: Response):
        response.headers.update(_NO_STORE)
        try:
            result = await manager().read_pyload_manual_task(payload.job_id, payload.owner_id)
            view = _TASK_MODEL.validate_python(result) if result and result["seconds_remaining"] > 0 else None
        except Exception:
            raise HTTPException(503, "Manual challenge unavailable", headers=_NO_STORE) from None
        if view is None:
            raise HTTPException(404, "Manual challenge unavailable", headers=_NO_STORE)
        return view

    @router.post("/answer", response_model=ManualAnswerOut)
    async def answer(payload: ManualAnswerIn, response: Response):
        response.headers.update(_NO_STORE)
        value = payload.answer.get_secret_value()
        if not valid_manual_answer(value):
            raise HTTPException(422, "Invalid manual answer", headers=_NO_STORE)
        try:
            accepted = await manager().answer_pyload_manual_task(
                payload.job_id, payload.owner_id, payload.verification_id, value)
        except Exception:
            raise HTTPException(503, "Manual challenge unavailable", headers=_NO_STORE) from None
        # The acknowledgement is only that the one-use human response was
        # forwarded. It is not a provider-success or completed-job claim.
        if accepted is not True:
            raise HTTPException(404, "Manual challenge unavailable", headers=_NO_STORE)
        return {"accepted": True}

    return router
