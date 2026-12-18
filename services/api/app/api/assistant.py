from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import auth
from app.core.ai_drafts import task_draft
from app.core.assistant import ask, confirm_action, conversations, history
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin, read_json

router = APIRouter(tags=["assistant"])
require_read = auth.require_permission("assistant.read")


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=4000)
    conversationId: str | None = Field(default=None, max_length=100)
    scriptId: str | None = Field(default=None, max_length=100)
    taskId: str | None = Field(default=None, max_length=100)


@router.post("/assistant/ask")
async def assistant_ask(request: Request, user: CurrentUser = Depends(require_read)) -> dict:
    check_origin(request)
    try:
        body = AskIn.model_validate(await read_json(request, 20_000))
    except ValidationError:
        raise ApiError(400, "问题格式不正确。")
    return await ask(user, body.question, body.conversationId, body.scriptId, body.taskId)


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: str = Field(min_length=1, max_length=100)
    intent: str = Field(min_length=1, max_length=40)


@router.post("/assistant/task-draft")
async def assistant_task_draft(request: Request, user: CurrentUser = Depends(require_read)) -> dict:
    check_origin(request)
    try:
        body = DraftIn.model_validate(await read_json(request, 4096))
    except ValidationError:
        raise ApiError(400, "AI 草稿请求格式不正确。")
    return await task_draft(user, body.taskId, body.intent)


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actionId: str = Field(min_length=1, max_length=120)
    approve: bool


@router.post("/assistant/confirm")
async def assistant_confirm(request: Request, user: CurrentUser = Depends(require_read)) -> dict:
    check_origin(request)
    try:
        body = ConfirmIn.model_validate(await read_json(request, 4096))
    except ValidationError:
        raise ApiError(400, "待确认操作格式不正确。")
    return await confirm_action(user, body.actionId, body.approve)


@router.get("/assistant/history")
async def assistant_history(request: Request, user: CurrentUser = Depends(require_read)) -> dict:
    return await history(user, request.query_params.get("conversationId") or "")


@router.get("/assistant/conversations")
async def assistant_conversations(user: CurrentUser = Depends(require_read)) -> dict:
    return await conversations(user)
