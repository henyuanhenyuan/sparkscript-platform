from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.memories import create_memory, list_memories, update_memory
from app.core.request import check_origin, read_json
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["memories"])
require_read = auth.require_permission("memory.read")
require_write = auth.require_permission("memory.write")

Scope = Literal["global", "product", "creator"]
# Escaped supplementary Unicode characters can occupy twelve JSON bytes each.
MEMORY_BODY_LIMIT = 110_000


class MemoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: Scope
    scopeValue: str = Field(default="", max_length=160)
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)


class MemoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    status: Literal["active", "archived"]
    expectedRevision: int = Field(gt=0)


@router.get("/memories")
async def memories_list(request: Request, _: CurrentUser = Depends(require_read)) -> dict:
    return await list_memories(
        scope=(request.query_params.get("scope") or "").strip() or None,
        status=(request.query_params.get("status") or "active").strip(),
        query=request.query_params.get("q") or "",
    )


@router.post("/memories", status_code=201)
async def memories_create(request: Request, user: CurrentUser = Depends(require_write)) -> dict:
    check_origin(request)
    try:
        body = MemoryIn.model_validate(await read_json(request, MEMORY_BODY_LIMIT))
    except ValidationError:
        raise ApiError(400, "记忆内容格式不正确。")
    return await create_memory(user, body.scope, body.scopeValue, body.title, body.content)


@router.patch("/memories/{memory_id}")
async def memories_update(memory_id: str, request: Request, user: CurrentUser = Depends(require_write)) -> dict:
    check_origin(request)
    validate_id(memory_id)
    try:
        body = MemoryPatch.model_validate(await read_json(request, MEMORY_BODY_LIMIT))
    except ValidationError:
        raise ApiError(400, "记忆内容格式不正确。")
    return await update_memory(user, memory_id, body.title, body.content, body.status, body.expectedRevision)