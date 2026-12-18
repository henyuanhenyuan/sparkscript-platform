from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.hooks import attach_hook, list_hooks, load_hook, save_hook
from app.core.request import check_origin, read_json
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["hooks"])
require_read = auth.require_permission("hook.read")
require_write = auth.require_permission("hook.write")
require_attach = auth.require_permission("hook.attach")

Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-]+$"),
]
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]


class MetricsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    likes: int | None = Field(default=None, ge=0)
    comments: int | None = Field(default=None, ge=0)
    shares: int | None = Field(default=None, ge=0)
    salesAmount: float | None = Field(default=None, ge=0)
    observedOn: str = Field(default="", max_length=10)
    evidenceUrl: str = Field(default="", max_length=2000)


class HookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    sourceUrl: str = Field(min_length=1, max_length=2000)
    sourceProduct: str = Field(min_length=1, max_length=160)
    creator: str = Field(default="", max_length=80)
    category: str = Field(default="", max_length=80)
    publishedOn: str = Field(default="", max_length=10)
    openingTimeRange: str = Field(default="", max_length=100)
    openingText: str = Field(default="", max_length=20000)
    visualNotes: str = Field(default="", max_length=12000)
    audioNotes: str = Field(default="", max_length=12000)
    whyItWorks: str = Field(default="", max_length=20000)
    needs: list[Tag] = Field(default_factory=list, max_length=15)
    emotions: list[Tag] = Field(default_factory=list, max_length=15)
    forms: list[Tag] = Field(default_factory=list, max_length=15)
    suitableFor: str = Field(default="", max_length=8000)
    unsuitableFor: str = Field(default="", max_length=8000)
    evidenceNote: str = Field(default="", max_length=8000)
    videoReviewed: bool = False
    audioReviewed: bool = False
    metrics: MetricsIn = Field(default_factory=MetricsIn)
    status: Literal["pending", "ready", "archived"] = "pending"


class HookPatch(HookIn):
    expectedRevision: int = Field(gt=0)


class AttachIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: Identifier
    expectedRevision: int = Field(gt=0)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


def _invalid() -> ApiError:
    return ApiError(400, "请求内容格式不正确。")


@router.get("/hooks")
async def get_hooks(
    request: Request, _: CurrentUser = Depends(require_read)
) -> dict:
    filters = {}
    for key in ("query", "status", "need", "form", "emotion"):
        value = request.query_params.get(key)
        if value:
            filters[key] = value
    return {"hooks": await list_hooks(filters)}


@router.get("/hooks/{hook_id}")
async def get_hook(hook_id: str, _: CurrentUser = Depends(require_read)) -> dict:
    validate_id(hook_id)
    return {"hook": await load_hook(hook_id)}


@router.post("/hooks", status_code=201)
async def create_hook(
    request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    try:
        body = HookIn.model_validate(await read_json(request, 600000))
    except ValidationError:
        raise _invalid()
    return await save_hook(user, body.model_dump())


@router.patch("/hooks/{hook_id}")
async def update_hook(
    hook_id: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    validate_id(hook_id)
    try:
        body = HookPatch.model_validate(await read_json(request, 600000))
    except ValidationError:
        raise _invalid()
    data = body.model_dump()
    expected = data.pop("expectedRevision")
    return await save_hook(user, data, hook_id, expected)


@router.post("/hooks/{hook_id}/attach")
async def attach(
    hook_id: str, request: Request, user: CurrentUser = Depends(require_attach)
) -> dict:
    check_origin(request)
    validate_id(hook_id)
    try:
        body = AttachIn.model_validate(await read_json(request, 16000))
    except ValidationError:
        raise _invalid()
    return await attach_hook(user, hook_id, body.taskId, body.expectedRevision, body.reason)