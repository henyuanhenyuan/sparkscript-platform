import asyncio
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from app.core import (auth, buyin_lease, buyin_native, buyin_product_entry, buyin_read, buyin_remote,
                      buyin_setup, buyin_setup_resume)
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin, effective_scheme
from app.core.buyin_page_retry import request_retry
from app.core.config import settings

router = APIRouter(prefix="/buyin/setup", tags=["Buyin local authorization"])
manager = Depends(auth.require_permission("user.manage"))
writer = Depends(auth.require_permission("task.write"))


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: str = Field(min_length=1,max_length=160)


class AuthorizationStart(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Existing(Start):
    runId: str = Field(pattern=r"^[0-9a-f]{32}$")


class ReadBoard(Start):
    runId: str | None = Field(default=None, pattern=r"^[0-9a-f]{32}$")
    rankingMetric: Literal["gmv", "settlement"] | None = None


class Click(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["click"]
    x: int = Field(ge=0, lt=buyin_remote.WIDTH)
    y: int = Field(ge=0, lt=buyin_remote.HEIGHT)


class Scroll(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["scroll"]
    y: int = Field(ge=-900, le=900)


class Key(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["key"]
    value: Literal["Enter", "Escape", "Backspace", "Tab", "ArrowUp", "ArrowDown"]


class Text(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["text"]
    value: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f]+$")


class RemoteInput(Existing):
    command: Annotated[Click | Scroll | Key | Text, Field(discriminator="kind")]


def require_remote_https(request: Request):
    if settings.buyin_browser_mode == "remote" and effective_scheme(request) != "https":
        raise ApiError(403, buyin_setup.NEED_HTTPS)


def workbench_session(user: CurrentUser) -> str | None:
    return getattr(user, "session_id", None)


async def snapshot_status(result):
    if result.get("reportMode") != "snapshot":
        return result
    from app.core import buyin_snapshots
    from app.core.research import store as research_store
    task = await research_store.task_product(result["taskId"])
    pending = await run_in_threadpool(buyin_snapshots.pending_snapshot,task,result["productId"],metric=result.get("rankingMetric") or "gmv")
    if not pending or pending["id"] != result["runId"]:
        reusable = await run_in_threadpool(buyin_setup._configured, buyin_setup.store.directory(), result["productId"])
        report=(task.get("sourceReports") or {}).get("buyin") or {}
        receipt=report.get("rankings") or {}
        saved=receipt.get(result.get("rankingMetric") or "gmv",{}).get("lastSnapshotId")==result["runId"]
        message=(f"本期已保存 {result['availableRows']}/10 条真实视频，待补齐。原窗口新增后可重新核对。"
                 if saved and result.get("partial") else "本次成交榜快照已处理。如需读取新的排行，请打开当前商品的新一期榜单后再次确认。")
        result.update(snapshotReady=False, configured=reusable, _resumePending=False,
                      message=message)
    return result


@router.get("")
async def status(request: Request, taskId: str | None = Query(None,max_length=160), user: CurrentUser = manager):
    sku = None
    if taskId:
        try:
            sku = await buyin_setup.task_sku(taskId)
        except ApiError as exc:
            if exc.status != 409:
                raise
            sku = ""
    result = await snapshot_status(await run_in_threadpool(buyin_setup.operation,"status",taskId,user.id,sku=sku,
                                                          secure=effective_scheme(request) == "https", workbench_session=workbench_session(user)))
    if taskId and sku and not result.get("promotionPageUrl"):
        identifier = await buyin_product_entry.find_promotion(taskId, sku)
        result["promotionPageUrl"] = buyin_product_entry.promotion_page(identifier)
    if result.pop("_resumePending", False):
        buyin_setup_resume.start(result["runId"], result["taskId"], user)
    return result


@router.get("/authorization")
async def authorization_status(request: Request, response: Response, user: CurrentUser = manager):
    require_remote_https(request)
    response.headers["Cache-Control"] = "private, no-store"
    result = await run_in_threadpool(
        buyin_setup.operation, "status", buyin_setup.store.AUTHORIZATION_TASK_ID, user.id,
        secure=effective_scheme(request) == "https", workbench_session=workbench_session(user),
    )
    if result.get("_resumePending") and result["taskId"] != buyin_setup.store.AUTHORIZATION_TASK_ID:
        result = await snapshot_status(result)
        if result.get("_resumePending"):
            buyin_setup_resume.start(result["runId"], result["taskId"], user)
    result.pop("_resumePending", None)
    return result


@router.post("/authorization")
async def authorization_start(body: AuthorizationStart, request: Request, response: Response, user: CurrentUser = manager):
    check_origin(request)
    require_remote_https(request)
    response.headers["Cache-Control"] = "private, no-store"
    return await run_in_threadpool(
        buyin_setup.operation, "start", buyin_setup.store.AUTHORIZATION_TASK_ID, user.id,
        secure=effective_scheme(request) == "https", workbench_session=workbench_session(user),
    )


@router.post("/start")
async def start(body: Start, request: Request, user: CurrentUser=manager):
    check_origin(request)
    require_remote_https(request)
    sku=await buyin_setup.task_sku(body.taskId)
    identifier = await buyin_product_entry.find_promotion(body.taskId, sku, resolve=True)
    deadline = time.monotonic() + 60
    while True:
        try:
            async with buyin_lease.lease():
                result = await run_in_threadpool(buyin_setup.operation,"start",body.taskId,user.id,sku=sku,
                                                 promotion_id=identifier,secure=effective_scheme(request) == "https",
                                                 workbench_session=workbench_session(user))
            break
        except ApiError as exc:
            # Another task is using the single window. Queue this task instead
            # of failing the switch immediately.
            if (exc.status != 409 or "正在核对榜单" not in exc.message
                    or time.monotonic() >= deadline):
                raise
            await asyncio.sleep(1.5)
    result["promotionPageUrl"] = result.get("promotionPageUrl") or buyin_product_entry.promotion_page(identifier)
    return result


@router.post("/open-product")
async def open_product(body: Existing, request: Request, user: CurrentUser=manager):
    check_origin(request)
    require_remote_https(request)
    if settings.buyin_browser_mode == "remote":
        await run_in_threadpool(buyin_remote.require_owned, body.taskId, body.runId, user.id,
                                workbench_session=workbench_session(user))
    sku = await buyin_setup.task_sku(body.taskId)
    identifier = await buyin_product_entry.find_promotion(body.taskId, sku)
    await run_in_threadpool(buyin_product_entry.request_promotion, body.taskId, user.id, body.runId, sku, identifier)
    return await status(request, body.taskId, user)


@router.post("/read", dependencies=[writer])
async def read_board(body: ReadBoard, request: Request, user: CurrentUser = manager):
    check_origin(request)
    require_remote_https(request)
    remote = settings.buyin_browser_mode == "remote"
    if remote or body.rankingMetric == "gmv":
        automatic = body.rankingMetric == "gmv" and not body.runId
        if not automatic and (not body.runId or not body.rankingMetric):
            raise ApiError(409, "请打开百应授权窗口并选择要读取的榜单。")
        if automatic:
            sku, name = await buyin_setup.task_identity(body.taskId)
            await run_in_threadpool(buyin_setup.require_read_access, user.id, sku, workbench_session(user))
            promotion = await buyin_product_entry.find_promotion(body.taskId, sku, resolve=True)
        else:
            sku = await buyin_setup.task_sku(body.taskId)
            promotion = name = None
        async with buyin_lease.lease():
            result = await run_in_threadpool(buyin_setup.operation, "start" if automatic else "confirm", body.taskId,
                                             user.id, body.runId, sku, promotion, secure=effective_scheme(request) == "https",
                                             ranking_metric=body.rankingMetric,
                                             workbench_session=workbench_session(user), product_name=name)
        if result["status"] == "checking" or result.get("readPending"):
            buyin_setup_resume.start(result["runId"], body.taskId, user)
        return result
    if settings.buyin_browser_mode != "existing":
        raise ApiError(409, "请先核对本商品的百应榜单，再读取已确认的数据源。")
    sku = await buyin_read.resolve_sku(body.taskId)
    identifier = await buyin_product_entry.find_promotion(body.taskId, sku, resolve=False)
    async with buyin_lease.lease():
        if not identifier:
            # If the operator already opened this product's decision page in the
            # attached window, read its promotion id instead of failing the stage.
            state = await run_in_threadpool(buyin_setup.store.get,
                                            buyin_setup.store.directory() / "setup.json")
            if (state.get("actor") == user.id and state.get("taskId") == body.taskId
                    and state.get("sku") == sku and state.get("bridgeMode") == "native"
                    and state.get("status") in {"waiting", "ready"} and state.get("nativeWindow")):
                try:
                    identifier = await run_in_threadpool(buyin_native.promotion_from_window, state["nativeWindow"])
                except ApiError:
                    identifier = None
                if not identifier:
                    # No promotion is known for this task. Search the official
                    # selection square with the operator-confirmed SKU and accept
                    # only the exact product card's decision page.
                    try:
                        _, name = await buyin_setup.task_identity(body.taskId)
                        found = await run_in_threadpool(buyin_native.find_product,
                                                        state["nativeWindow"], sku, name)
                        identifier = found["promotionId"]
                    except ApiError:
                        identifier = None
        if not identifier:
            raise ApiError(409, "本商品尚无可核实的推广编号，请在原百应窗口打开本商品详情后核对。")
        result = await run_in_threadpool(buyin_setup.operation, "start", body.taskId, user.id,
                                       sku=sku, promotion_id=identifier)
        await run_in_threadpool(buyin_read.request, body.taskId, user.id, result["runId"], sku)
    buyin_setup_resume.start(result["runId"], body.taskId, user)
    return await status(request, body.taskId, user)


@router.post("/confirm")
async def confirm(body: Existing, request: Request, user: CurrentUser=manager):
    check_origin(request)
    require_remote_https(request)
    sku=await buyin_setup.task_sku(body.taskId)
    if settings.buyin_browser_mode == "remote":
        await run_in_threadpool(buyin_setup.require_read_access, user.id, sku, workbench_session(user))
    identifier = await buyin_product_entry.find_promotion(body.taskId, sku, resolve=True)
    async with buyin_lease.lease():
        if not identifier and settings.buyin_browser_mode == "existing":
            # A task whose source video never exposed its own promotion id can still
            # be checked after the user opens the exact product page in Buyin.
            state = await run_in_threadpool(buyin_setup.store.get,
                                            buyin_setup.store.directory() / "setup.json")
            if (state.get("actor") == user.id and state.get("taskId") == body.taskId
                    and state.get("runId") == body.runId and state.get("sku") == sku
                    and state.get("bridgeMode") == "native" and state.get("status") in {"waiting", "ready"}
                    and state.get("nativeWindow")):
                try:
                    identifier = await run_in_threadpool(buyin_native.promotion_from_window, state["nativeWindow"])
                except ApiError:
                    identifier = None
            if not identifier:
                raise ApiError(409, "请在百应原窗口打开本商品的商品决策页，再点击「核对原窗口中的商品榜单」。")
        result=await snapshot_status(await run_in_threadpool(buyin_setup.operation,"confirm",body.taskId,user.id,body.runId,sku,
                                                           promotion_id=identifier,secure=effective_scheme(request) == "https",
                                                           workbench_session=workbench_session(user)))
    result.pop("_resumePending",None)
    if result["status"]=="checking":
        buyin_setup_resume.start(body.runId,body.taskId,user)
    return result


@router.post("/cancel")
async def cancel(body: Existing, request: Request, user: CurrentUser=manager):
    check_origin(request)
    require_remote_https(request)
    return await run_in_threadpool(buyin_setup.operation,"cancel",body.taskId,user.id,body.runId,
                                   secure=effective_scheme(request) == "https", workbench_session=workbench_session(user))


@router.post("/retry")
async def retry_page(body: Existing, request: Request, user: CurrentUser=manager):
    check_origin(request)
    require_remote_https(request)
    remote = settings.buyin_browser_mode == "remote"
    if remote:
        await run_in_threadpool(buyin_remote.require_owned, body.taskId, body.runId, user.id,
                                workbench_session=workbench_session(user))
    return await run_in_threadpool(request_retry, body.taskId, body.runId, user.id,
                                   remote=remote, workbench_session=workbench_session(user))


@router.get("/frame")
async def remote_frame(request: Request, taskId: str = Query(max_length=160),
                       runId: str = Query(pattern=r"^[0-9a-f]{32}$"), user: CurrentUser = manager):
    if settings.buyin_browser_mode != "remote":
        raise ApiError(404, "远程百应授权窗口未启用。")
    require_remote_https(request)
    if request.headers.get("sec-fetch-site") not in (None, "none", "same-origin"):
        raise ApiError(403, "请从当前工作台查看百应画面。")
    content, region = await run_in_threadpool(buyin_remote.frame, taskId, runId, user.id,
                                              workbench_session=workbench_session(user))
    headers = {"Cache-Control": "private, no-store", "Cross-Origin-Resource-Policy": "same-origin"}
    if region:
        headers["X-Buyin-Frame-Region"] = region
    return (Response(content, headers=headers, media_type="image/jpeg") if content
            else Response(status_code=204, headers=headers))


@router.post("/input")
async def remote_input(body: RemoteInput, request: Request, user: CurrentUser = manager):
    check_origin(request)
    if settings.buyin_browser_mode != "remote":
        raise ApiError(404, "远程百应授权窗口未启用。")
    require_remote_https(request)
    await run_in_threadpool(buyin_remote.enqueue, body.taskId, body.runId, user.id, body.command.model_dump(),
                            workbench_session=workbench_session(user))
    return {"accepted": True}