from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.review_decisions import create_review_decision, list_review_decisions

router = APIRouter(tags=["review-decisions"])
require_read = auth.require_permission("task.read")
require_write = auth.require_permission("task.write")


class DecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    targetType: Literal["task", "script", "hook", "memory", "creator", "step"]
    targetId: str = Field(min_length=1, max_length=200)
    stage: str = Field(default="", max_length=80)
    verdict: Literal["pass", "reject"]
    reason: str = Field(min_length=1, max_length=4000)
    metadata: dict[str, Any] | None = None

    @field_validator("stage", "targetId", "reason")
    @classmethod
    def stripped(cls, value: str) -> str:
        return value.strip()

    @field_validator("reason")
    @classmethod
    def reason_required(cls, value: str) -> str:
        if not value:
            raise ValueError("通过或否决都必须填写理由")
        return value


@router.post("/review-decisions", status_code=201)
async def post_review_decision(
    request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    try:
        body = DecisionIn.model_validate(await read_json(request, 40_000))
    except ValidationError:
        raise ApiError(400, "决定内容格式不正确，且通过或否决都必须填写理由。")
    return await create_review_decision(user, body.model_dump())


@router.get("/review-decisions")
async def get_review_decisions(
    request: Request, _: CurrentUser = Depends(require_read)
) -> dict:
    try:
        limit = int(request.query_params.get("limit") or 20)
    except ValueError:
        limit = 20
    return await list_review_decisions(
        target_type=(request.query_params.get("targetType") or "").strip() or None,
        target_id=(request.query_params.get("targetId") or "").strip() or None,
        limit=limit,
    )
