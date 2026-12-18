from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.scripts.actions import approve, change_rejection
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["decisions"])
require_approve = auth.require_permission("script.approve")
require_reject = auth.require_permission("script.reject")


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(gt=0)


class RejectionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["reject", "restore"]
    expectedVersion: int = Field(gt=0)
    expectedUpdatedAt: str = Field(min_length=1, max_length=64)

    def checked_updated_at(self) -> str:
        try:
            datetime.fromisoformat(self.expectedUpdatedAt.replace("Z", "+00:00"))
        except ValueError:
            raise ApiError(400, "请求内容格式不正确。")
        return self.expectedUpdatedAt


def _invalid() -> ApiError:
    return ApiError(400, "请求内容格式不正确。")


@router.post("/scripts/{script_id}/approve")
async def approve_script(
    script_id: str, request: Request, user: CurrentUser = Depends(require_approve)
) -> dict:
    check_origin(request)
    validate_id(script_id)
    try:
        body = ApproveIn.model_validate(await read_json(request, 1000))
    except ValidationError:
        raise _invalid()
    return await approve(user, script_id, body.expectedVersion)


@router.post("/scripts/{script_id}/rejection")
async def reject_script(
    script_id: str, request: Request, user: CurrentUser = Depends(require_reject)
) -> dict:
    check_origin(request)
    validate_id(script_id)
    try:
        body = RejectionIn.model_validate(await read_json(request, 1500))
    except ValidationError:
        raise _invalid()
    return await change_rejection(
        user,
        script_id,
        body.action,
        body.expectedVersion,
        body.checked_updated_at(),
    )