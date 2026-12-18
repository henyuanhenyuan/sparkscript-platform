from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core import auth
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.pipeline import (
    confirm_step,
    creator_candidates,
    get_pipeline,
    retry_step,
    start_pipeline,
)
from app.core.request import check_origin, read_json
from app.core.scripts.generation import generate_task_scripts

router = APIRouter(tags=["pipeline"])
require_read = auth.require_permission("task.read")
require_write = auth.require_permission("task.write")


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["pass", "reject"]
    reason: str = Field(min_length=1, max_length=4000)
    editedOutput: dict[str, Any] | None = None

    @field_validator("reason")
    @classmethod
    def reason_required(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("通过或否决都必须填写理由")
        return value


@router.get("/product-tasks/{task_id}/pipeline")
async def get_task_pipeline(task_id: str, _: CurrentUser = Depends(require_read)) -> dict:
    return await get_pipeline(task_id)


@router.post("/product-tasks/{task_id}/pipeline/start")
async def post_pipeline_start(
    task_id: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    return await start_pipeline(user, task_id)


@router.post("/product-tasks/{task_id}/pipeline/{step}/confirm")
async def post_pipeline_confirm(
    task_id: str, step: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    try:
        body = ConfirmIn.model_validate(await read_json(request, 300_000))
    except ValidationError:
        raise ApiError(400, "通过或否决都必须填写理由，且内容格式要正确。")
    return await confirm_step(
        user, task_id, step, body.verdict, body.reason, body.editedOutput
    )


@router.post("/product-tasks/{task_id}/pipeline/{step}/retry")
async def post_pipeline_retry(
    task_id: str, step: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    return await retry_step(user, task_id, step)


@router.post("/product-tasks/{task_id}/creator-candidates")
async def post_creator_candidates(
    task_id: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    return await creator_candidates(user, task_id)


@router.post("/product-tasks/{task_id}/scripts/generate")
async def post_generate_scripts(
    task_id: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    return await generate_task_scripts(user, task_id)