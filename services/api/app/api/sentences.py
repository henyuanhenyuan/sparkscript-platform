from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.feedback_repo import edit_sentences
from app.core.request import check_origin, read_json
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["sentences"])
require_edit = auth.require_permission("script.sentences")

Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-/]+$"),
]


class PrepareIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["prepare"]


class LockIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["lock"]
    segmentId: Identifier
    expectedVersion: int = Field(gt=0)
    locked: bool


@router.post("/scripts/{script_id}/sentences")
async def sentence_action(
    script_id: str, request: Request, user: CurrentUser = Depends(require_edit)
) -> dict:
    check_origin(request)
    validate_id(script_id)
    payload = await read_json(request, 3000)
    if not isinstance(payload, dict):
        raise ApiError(400, "请求内容格式不正确。")
    try:
        if payload.get("action") == "prepare":
            body = PrepareIn.model_validate(payload)
        elif payload.get("action") == "lock":
            body = LockIn.model_validate(payload)
        else:
            raise ApiError(400, "请求内容格式不正确。")
    except ValidationError:
        raise ApiError(400, "请求内容格式不正确。")
    return await edit_sentences(user, script_id, body.model_dump())