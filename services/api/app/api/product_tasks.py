from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app.core import auth, rbac
from app.core import rpa_jobs, rpa_launcher
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.product_tasks import collection_status, create_task, list_tasks, load_task, task_detail, update_task
from app.core.request import check_origin, read_json
from app.core.scripts import drafts as script_drafts
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["product-tasks"])
require_read = auth.require_permission("task.read")
require_user = auth.require_user

Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-]+$"),
]


def _http_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("链接须为 http(s) 地址")
    return value


HttpUrl = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=2000),
    AfterValidator(_http_url),
]
Creator = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class BriefIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    productName: str = Field(min_length=1, max_length=160)
    productUrl: HttpUrl
    specification: str = Field(default="", max_length=2000)
    creators: list[Creator] = Field(min_length=1, max_length=5)
    scriptCount: int = Field(ge=1, le=20)
    candidateTarget: int = Field(default=10, ge=1, le=200)
    brief: str | None = Field(default=None, max_length=6000)

    @model_validator(mode="after")
    def unique_creators(self):
        if len(set(self.creators)) != len(self.creators):
            raise ValueError("达人不能重复")
        return self


class UpdateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: int = Field(gt=0)
    action: Literal[
        "brief",
        "facts",
        "benchmarks",
        "approve_benchmarks",
        "judge_benchmarks",
        "creator",
        "scripts",
        "research_buyin",
        "research_selling_basis",
        "research_douyin",
        "research_progress",
        "candidate_target",
    ]
    productName: str | None = Field(default=None, max_length=160)
    productUrl: HttpUrl | None = None
    specification: str | None = Field(default=None, max_length=2000)
    creators: list[Creator] | None = Field(default=None, max_length=5)
    scriptCount: int | None = Field(default=None, ge=1, le=20)
    candidateTarget: int | None = Field(default=None, ge=1, le=200)
    brief: str | None = Field(default=None, max_length=6000)
    summary: str | None = Field(default=None, max_length=20000)
    evidenceUrls: list[HttpUrl] | None = Field(default=None, max_length=30)
    complete: bool | None = None
    items: list[dict[str, Any]] | None = Field(default=None, max_length=100)
    approvedIds: list[Identifier] | None = Field(default=None, max_length=50)
    decisions: list[dict[str, Any]] | None = Field(default=None, max_length=50)
    memories: list[dict[str, Any]] | None = Field(default=None, max_length=50)
    removedIds: list[Identifier] | None = Field(default=None, max_length=50)
    scriptIds: list[Identifier] | None = Field(default=None, max_length=100)
    payload: dict[str, Any] | None = None


def _invalid() -> ApiError:
    return ApiError(400, "请求内容格式不正确。")


@router.get("/product-tasks")
async def get_tasks(_: CurrentUser = Depends(require_read)) -> dict:
    return {"tasks": await list_tasks(), "collectionStatus": await collection_status()}


@router.post("/product-tasks", status_code=201)
async def post_task(
    request: Request, user: CurrentUser = Depends(auth.require_permission("task.write"))
) -> dict:
    check_origin(request)
    try:
        body = BriefIn.model_validate(await read_json(request, 30000))
    except ValidationError:
        raise _invalid()
    return await create_task(user, body.model_dump())


class RpaStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["selling_points", "douyin_search"]


@router.get("/product-tasks/{task_id}")
async def get_task(task_id: str, _: CurrentUser = Depends(require_read)) -> dict:
    return await task_detail(task_id)


@router.post("/product-tasks/{task_id}/rpa-start")
async def post_rpa_start(
    task_id: str,
    request: Request,
    user: CurrentUser = Depends(auth.require_permission("task.write")),
) -> dict:
    check_origin(request)
    validate_id(task_id)
    try:
        body = RpaStartIn.model_validate(await read_json(request, 8000))
    except ValidationError:
        raise _invalid()
    task = await load_task(task_id)
    result = await rpa_jobs.start(user, task, body.stage)
    state = result.get("request") or {}
    if (
        not state.get("yingdaoOnline")
        and not state.get("agentOnline")
        and rpa_launcher.settings.rpa_local_autostart
    ):
        try:
            launched = await rpa_launcher.start_agent()
            if launched.get("started"):
                message = f"{state.get('message') or ''} 已自动启动内置 RPA。".strip()
                state["message"] = message
                await rpa_jobs.mark_message(task_id, message)
        except ApiError:
            pass
    return result


@router.post("/rpa-agent/start")
async def post_rpa_agent_start(
    request: Request,
    _: CurrentUser = Depends(auth.require_permission("task.write")),
) -> dict:
    check_origin(request)
    return await rpa_launcher.start_agent()


class ScriptDraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    creators: list[Creator] | None = Field(default=None, max_length=5)


@router.post("/product-tasks/{task_id}/script-drafts", status_code=202)
async def post_script_drafts(
    task_id: str,
    request: Request,
    user: CurrentUser = Depends(auth.require_permission("script.create")),
) -> dict:
    check_origin(request)
    validate_id(task_id)
    try:
        body = ScriptDraftIn.model_validate(await read_json(request, 8000))
    except ValidationError:
        raise _invalid()
    return await script_drafts.start(user, task_id, body.creators)


@router.get("/product-tasks/{task_id}/script-drafts")
async def get_script_drafts(
    task_id: str, _: CurrentUser = Depends(require_read)
) -> dict:
    validate_id(task_id)
    return {"job": await script_drafts.status(task_id)}


@router.delete("/product-tasks/{task_id}/script-drafts")
async def delete_script_drafts(
    task_id: str,
    request: Request,
    _: CurrentUser = Depends(auth.require_permission("script.create")),
) -> dict:
    check_origin(request)
    validate_id(task_id)
    await script_drafts.clear(task_id)
    return {"cleared": True}


@router.patch("/product-tasks/{task_id}")
async def patch_task(task_id: str, request: Request, user: CurrentUser = Depends(require_user)) -> dict:
    check_origin(request)
    payload = await read_json(request, 700000)
    if not isinstance(payload, dict):
        raise _invalid()
    action = payload.get("action")
    permission = "task.judge" if action in ("judge_benchmarks", "approve_benchmarks") else "task.write"
    if not await rbac.allowed(user.id, permission):
        raise ApiError(403, "没有执行此操作的权限。")
    try:
        body = UpdateIn.model_validate(payload)
    except ValidationError:
        raise _invalid()
    data = body.model_dump(exclude_unset=True)
    return await update_task(user, task_id, data)