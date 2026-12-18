import hashlib
import hmac
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app.core import auth
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.rewrite_worker import claim, complete, fail, heartbeat, progress, resume, retry
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["rewrite"])
require_retry = auth.require_permission("script.retry")

FailureReason = Literal[
    "generation_failed",
    "invalid_output",
    "version_conflict",
    "facts_missing",
    "local_review_failed",
    "local_review_unavailable",
    "review_evidence_invalid",
    "audit_failed",
    "save_failed",
]

Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-/]+$"),
]


class SegmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Identifier
    label: str = Field(min_length=1, max_length=120)
    mode: str = Field(min_length=1, max_length=120)
    speech: str = Field(max_length=12000)
    visual: str = Field(max_length=6000)


class RevisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scriptId: Identifier
    expectedVersion: int = Field(gt=0)
    segments: list[SegmentIn] = Field(min_length=1, max_length=80)
    changeSummary: str = Field(min_length=1, max_length=6000)
    reviewId: Identifier | None = None
    feedbackIds: list[Identifier] | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def unique_ids(self):
        if self.feedbackIds is not None and len(set(self.feedbackIds)) != len(self.feedbackIds):
            raise ValueError("反馈编号不能重复")
        return self


class ClaimIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["claim"]
    waitSeconds: int | None = Field(default=None, ge=0, le=20)


class ResumeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["resume"]
    scriptId: Identifier
    expectedVersion: int = Field(gt=0)
    feedbackIds: list[Identifier] = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=8, max_length=1000)


class ProgressIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["progress"]
    scriptId: Identifier
    leaseToken: Identifier
    phase: Literal["local_generation", "local_review", "local_revision", "local_audit", "codex_review", "saving"]


class HeartbeatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["heartbeat"]
    scriptId: Identifier
    leaseToken: Identifier


class CompleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["complete"]
    scriptId: Identifier
    leaseToken: Identifier
    revision: RevisionIn
    audit: dict


class FailIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["fail"]
    scriptId: Identifier
    leaseToken: Identifier
    reason: FailureReason
    detail: str | None = Field(default=None, max_length=2000)
    candidate: list[SegmentIn] | None = Field(default=None, max_length=80)
    expectedVersion: int | None = Field(default=None, gt=0)
    feedbackIds: list[Identifier] | None = Field(default=None, min_length=1, max_length=50)


class RetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(gt=0)


MODELS = {
    "claim": ClaimIn,
    "resume": ResumeIn,
    "progress": ProgressIn,
    "heartbeat": HeartbeatIn,
    "complete": CompleteIn,
    "fail": FailIn,
}


def _authorize_service(request: Request) -> None:
    expected = settings.rewrite_worker_token
    header = request.headers.get("authorization", "")
    supplied = header[7:] if header.startswith("Bearer ") else ""
    if not expected or not supplied or len(supplied) > 256:
        raise ApiError(401, "自动改稿连接未授权。")
    if not hmac.compare_digest(
        hashlib.sha256(supplied.encode("utf-8")).digest(),
        hashlib.sha256(expected.encode("utf-8")).digest(),
    ):
        raise ApiError(401, "自动改稿连接未授权。")


@router.post("/automatic-rewrite")
async def rewrite_worker(request: Request) -> dict:
    _authorize_service(request)
    payload = await read_json(request, 1_600_000)
    if not isinstance(payload, dict):
        raise ApiError(400, "请求内容格式不正确。")
    action = payload.get("action")
    model = MODELS.get(action) if isinstance(action, str) else None
    if model is None:
        raise ApiError(400, "请求内容格式不正确。")
    try:
        body = model.model_validate(payload)
    except ValidationError:
        raise ApiError(400, "请求内容格式不正确。")
    if isinstance(body, ClaimIn):
        return await claim(body.waitSeconds if body.waitSeconds is not None else 20)
    if isinstance(body, ResumeIn):
        return await resume(body.model_dump())
    if isinstance(body, ProgressIn):
        return await progress(body.model_dump())
    if isinstance(body, HeartbeatIn):
        return await heartbeat(body.model_dump())
    if isinstance(body, CompleteIn):
        return await complete(body.model_dump())
    return await fail(body.model_dump())


@router.post("/scripts/{script_id}/retry")
async def retry_script(
    script_id: str, request: Request, user: CurrentUser = Depends(require_retry)
) -> dict:
    check_origin(request)
    validate_id(script_id)
    try:
        body = RetryIn.model_validate(await read_json(request, 1000))
    except ValidationError:
        raise ApiError(400, "请求内容格式不正确。")
    return await retry(user, script_id, body.expectedVersion)