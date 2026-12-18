"""Start a research run and resume its event stream with a browser EventSource."""

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sse_starlette.sse import EventSourceResponse

from app.core import auth
from app.core.research import runs as runs, stream as research_stream
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin

router = APIRouter(prefix="/research", tags=["research runs"])
reader = Depends(auth.require_permission("task.read"))
Action = Literal["continue", "discovery", "buyin", "benchmarks", "analyze", "generate", "carts", "benchmark_carts", "benchmark_linked",
                 "buyin_speech","benchmark_speech","rewrite_candidate"]


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Action
    revision: int = Field(ge=1)
    rankingMetric: Literal["gmv","settlement"] | None = None
    benchmarkIds: list[str] | None = Field(None, max_length=100)
    candidateCount: int | None = Field(None, ge=1, le=5)
    candidateId: str | None = Field(None, max_length=160)
    candidateReason: str = Field("", max_length=600)
    autoMode: bool = False


async def authorize(user, action, scope=()):
    if not await runs.has_permissions(user.id, action, scope):
        raise ApiError(403, "没有执行该研究操作的权限。")


@router.post("/{task_id}/runs", status_code=202)
async def start(task_id: str, args: RunRequest, request: Request, user: CurrentUser = reader):
    check_origin(request)
    await authorize(user, args.action)
    if args.rankingMetric and args.action!="buyin":
        raise ApiError(400,"仅百应采集可选择排行指标。")
    if args.benchmarkIds is not None and args.action != "generate":
        raise ApiError(400, "本次对标仅用于脚本候选生成。")
    if args.candidateCount is not None and args.action != "generate":
        raise ApiError(400, "候选数量仅用于脚本生成。")
    if args.action == "generate":
        if not args.benchmarkIds:
            raise ApiError(422, "请先选择本次生成使用的对标。")
        if args.candidateCount is None:
            raise ApiError(422, "请先生成脚本候选并指定候选数量。")
    if args.candidateId and args.action != "rewrite_candidate":
        raise ApiError(400, "候选重写参数仅用于候选重写。")
    if args.action == "rewrite_candidate" and not args.candidateId:
        raise ApiError(422, "请指定要重写的候选。")
    if args.action == "rewrite_candidate" and args.benchmarkIds is not None:
        raise ApiError(400, "候选重写不需要重新选择对标。")
    if args.autoMode and args.action != "continue":
        raise ApiError(400, "自动完成只能用于续跑当前研究。")
    options = {}
    if args.benchmarkIds is not None:
        options["benchmark_ids"] = args.benchmarkIds
    return {"run": await runs.start(task_id, args.action, args.revision, user,
                                    ranking_metric=args.rankingMetric,
                                    candidate_count=args.candidateCount, candidate_id=args.candidateId,
                                    candidate_reason=args.candidateReason, auto_mode=bool(args.autoMode), **options)}


@router.get("/{task_id}/runs/active")
async def active(task_id: str, user: CurrentUser = reader):
    result = await runs.active(task_id, user.id)
    if result["recent"] and not await runs.has_permissions(user.id, result["recent"]["action"]):
        return {"run": None, "recent": None}
    return result


@router.get("/{task_id}/runs/{run_id}/events")
async def events(task_id: str, run_id: str, request: Request, after: int = 0, user: CurrentUser = reader):
    run = await runs.owned(task_id, run_id, user.id)
    await authorize(user, run["action"], run["scope"])
    try:
        cursor = max(int(request.headers.get("last-event-id", "0")), after, 0)
        if cursor > 2**63 - 1:
            raise ValueError
    except ValueError:
        raise ApiError(400, "事件游标无效。")
    async def still_allowed():
        live = await auth.current_user(request)
        return live is not None and live.id == user.id and await runs.has_permissions(user.id, run["action"], run["scope"])

    return EventSourceResponse(research_stream.events(task_id, run_id, cursor, still_allowed), ping=15, send_timeout=20,
                               headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})