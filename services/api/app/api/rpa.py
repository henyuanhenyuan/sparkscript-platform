import hashlib
import hmac
from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import collection as collection_core
from app.core import pipeline as pipeline_core
from app.core import rpa_jobs
from app.core.config import settings
from app.core.errors import ApiError
from app.core.request import read_json
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["rpa"])

Action = Literal[
    "capabilities",
    "jobs",
    "next",
    "claim",
    "save",
    "release",
    "commit",
    "supplement_media",
]


class RpaIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Action
    taskId: str | None = Field(default=None, max_length=100)
    token: str | None = Field(default=None, max_length=100)
    update: dict[str, Any] | None = None
    message: str | None = Field(default=None, max_length=4000)
    blocked: bool | None = None
    expectedRevision: int | None = Field(default=None, gt=0)
    sellingRevision: int | None = Field(default=None, gt=0)
    resolvedBlockMessage: str | None = Field(default=None, max_length=4000)
    basis: dict[str, Any] | None = None
    search: dict[str, Any] | None = None
    media: dict[str, Any] | None = None


def _authorize(request: Request) -> None:
    expected = [token for token in (settings.rpa_token, settings.rewrite_worker_token) if token]
    header = request.headers.get("authorization", "")
    supplied = header[7:] if header.startswith("Bearer ") else ""
    if not expected or not supplied or len(supplied) > 256:
        raise ApiError(401, "影刀连接未授权。")
    supplied_digest = hashlib.sha256(supplied.encode("utf-8")).digest()
    if not any(
        hmac.compare_digest(supplied_digest, hashlib.sha256(token.encode("utf-8")).digest())
        for token in expected
    ):
        raise ApiError(401, "影刀连接未授权。")


@router.post("/rpa")
async def rpa(request: Request) -> dict:
    _authorize(request)
    client = (request.headers.get("x-rpa-client") or "").strip().lower()
    if client == "builtin":
        await rpa_jobs.mark_agent_seen()
    else:
        await rpa_jobs.mark_yingdao_seen()
    raw = await read_json(request, 800_000)
    if not isinstance(raw, dict):
        raise ApiError(400, "请求内容格式不正确。")
    try:
        body = RpaIn.model_validate(raw)
    except ValidationError:
        raise ApiError(400, "请求内容格式不正确。")

    if body.action == "capabilities":
        return collection_core.capabilities()
    if body.action == "jobs":
        return await rpa_jobs.pending_jobs()
    if body.action == "next":
        return await rpa_jobs.decorate_queue(await collection_core.next_queue())
    if body.action == "commit":
        if not body.taskId or body.expectedRevision is None or body.basis is None or body.search is None:
            raise ApiError(400, "请求内容格式不正确。")
        validate_id(body.taskId)
        result = await collection_core.commit_collection(
            body.taskId, body.expectedRevision, body.basis, body.search
        )
        await rpa_jobs.mark_finished(body.taskId)
        return result
    if body.action == "supplement_media":
        if (
            not body.taskId
            or body.expectedRevision is None
            or body.sellingRevision is None
            or body.media is None
        ):
            raise ApiError(400, "请求内容格式不正确。")
        validate_id(body.taskId)
        return await collection_core.supplement_media(
            body.taskId,
            body.expectedRevision,
            body.sellingRevision,
            body.media,
            body.resolvedBlockMessage,
        )

    if not body.taskId:
        raise ApiError(400, "缺少产品任务编号")
    validate_id(body.taskId)
    if body.action == "claim":
        result = await collection_core.claim(body.taskId)
        await rpa_jobs.mark_claimed(body.taskId, "内置 RPA" if client == "builtin" else "影刀")
        return result
    if body.action == "save":
        if not body.token or body.update is None:
            raise ApiError(400, "请求内容格式不正确。")
        result = await collection_core.save(body.taskId, body.token, body.update)
        action = (body.update or {}).get("action")
        if action == "research_progress":
            progress = (body.update or {}).get("payload")
            if progress is None:
                progress = {}
            elif not isinstance(progress, dict):
                raise ApiError(400, "进度负载格式不正确。")
            state = progress.get("state")
            message = progress.get("message") or ""
            if state == "blocked":
                await rpa_jobs.mark_blocked(body.taskId, message)
                step = {
                    "douyin_search": "search",
                    "selling_points": "selling_points",
                }.get(progress.get("step") or "")
                if step:
                    await pipeline_core.mark_step_failed(body.taskId, step, message)
            else:
                await rpa_jobs.mark_progress(body.taskId, message or "采集进行中。")
        elif action in ("research_buyin", "research_selling_basis", "research_douyin"):
            await rpa_jobs.mark_finished(body.taskId)
        return result
    result = await collection_core.release(
        body.taskId, body.token or "", bool(body.blocked), body.message
    )
    if body.blocked:
        request = await rpa_jobs.get_request(body.taskId) or {}
        await rpa_jobs.mark_blocked(body.taskId, body.message or "")
        step = {"douyin_search": "search", "selling_points": "selling_points"}.get(
            request.get("stage") or ""
        )
        if step:
            await pipeline_core.mark_step_failed(body.taskId, step, body.message or "")
    else:
        await rpa_jobs.mark_retry(body.taskId)
    return result