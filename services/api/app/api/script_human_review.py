"""Employee-facing script decisions and versioned, resumable AI rewrites."""
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sse_starlette.sse import EventSourceResponse

from app.core import auth, rbac
from app.core.scripts import human_review as review, review_runs as runs
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.request import check_origin
from app.core.scripts.repo import validate_id

router = APIRouter(prefix="/scripts", tags=["business script review"])
reviewer = Depends(auth.require_permission("script.business_review"))


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(gt=0)
    decision: Literal["approve", "reject"]
    reason: str = Field(default="", max_length=4000)


class Rewrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(gt=0)
    instructions: str = Field(default="", max_length=4000)
    segmentIds: list[str] | None = Field(default=None, min_length=1, max_length=100)


@router.get("/{sid}/human-review")
async def human_review(sid: str, user: CurrentUser = reviewer):
    async with session_factory.begin() as session:
        await review.check_access(session, user)
        return await review.describe(session, validate_id(sid))


@router.post("/{sid}/human-review")
async def verdict(sid: str, args: Verdict, request: Request, user: CurrentUser = reviewer):
    check_origin(request)
    return await review.decide(validate_id(sid), args.expectedVersion, user, args.decision, args.reason)


def stream(sid, run_id, cursor, request, user):
    async def still_allowed():
        current = await auth.current_user(request)
        return bool(current and current.id == user.id and {"script.read", "script.business_review"}.issubset(
            await rbac.permissions_for(current.id)))
    return EventSourceResponse(runs.events(sid, run_id, cursor, still_allowed), ping=15, send_timeout=20,
                               headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "X-Run-ID": run_id})


@router.post("/{sid}/human-rewrite")
async def rewrite(sid: str, args: Rewrite, request: Request, user: CurrentUser = reviewer):
    check_origin(request)
    run_id = await runs.start(validate_id(sid), args.expectedVersion, user, args.instructions, args.segmentIds)
    return stream(sid, run_id, 0, request, user)


@router.get("/{sid}/human-rewrite/{run_id}/events")
async def replay(sid: str, run_id: str, request: Request, after: int = 0, user: CurrentUser = reviewer):
    if not await runs.exists(validate_id(sid), validate_id(run_id)):
        raise ApiError(404, "找不到这次重写。")
    try:
        cursor = max(0, after, int(request.headers.get("last-event-id", "0")))
        if cursor >= 2**63:
            raise ValueError
    except ValueError:
        raise ApiError(400, "事件游标无效。")
    return stream(sid, run_id, cursor, request, user)