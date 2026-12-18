import asyncio
import hmac
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from app.core import auth, douyin_cli_login, douyin_login, rbac
from app.core.config import settings
from app.core.errors import ApiError
from app.core.request import check_origin, read_json

router = APIRouter(tags=["douyin"])
ROOT = Path(__file__).resolve().parents[4]


class CookiesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cookies: list[dict] = Field(min_length=1)
    note: str = Field(default="", max_length=500)


async def require_manage(request: Request):
    user = await auth.require_user(request)
    if not (
        await rbac.allowed(user.id, "mcp.manage")
        or await rbac.allowed(user.id, "user.manage")
    ):
        raise ApiError(403, "没有执行此操作的权限。")
    return user


def _rpa_authorized(request: Request) -> bool:
    expected = [token for token in (settings.rpa_token, settings.rewrite_worker_token) if token]
    header = request.headers.get("authorization", "")
    supplied = header[7:] if header.startswith("Bearer ") else ""
    if not expected or not supplied:
        return False
    return any(hmac.compare_digest(supplied, token) for token in expected)


@router.get("/douyin/login-state")
async def get_login_state(request: Request) -> dict:
    if not _rpa_authorized(request):
        await require_manage(request)
    return {"state": await douyin_login.status()}


@router.post("/douyin/login-state")
async def save_login_state(request: Request) -> dict:
    actor = "采集程序"
    if not _rpa_authorized(request):
        check_origin(request)
        user = await require_manage(request)
        actor = user.name
    try:
        body = CookiesIn.model_validate(await read_json(request, 500_000))
    except ValidationError:
        raise ApiError(400, "登录态内容格式不正确。")
    return {"state": await douyin_login.save_state(body.cookies, actor, body.note)}


@router.delete("/douyin/login-state")
async def clear_login_state(request: Request) -> dict:
    check_origin(request)
    await require_manage(request)
    await douyin_login.clear_state()
    return {"ok": True}


@router.post("/douyin/login")
async def start_login(request: Request) -> dict:
    check_origin(request)
    await require_manage(request)
    script = ROOT / "services" / "rpa" / "login_douyin_dp.py"
    if not script.exists():
        raise ApiError(503, "找不到抖音登录脚本。")
    subprocess.Popen([sys.executable, str(script)], cwd=str(ROOT))
    return {"started": True, "message": "已打开扫码窗口；登录成功后会同步到系统登录态。"}


class CliLoginIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    force: StrictBool = False


class CliCompleteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    flowId: str = Field(pattern=r"^[0-9a-f]{32}$")


def _private_login_response(data):
    return JSONResponse(data, headers={"Cache-Control": "no-store, private", "Pragma": "no-cache"})


@router.get("/douyin/cli/status")
async def cli_login_status(request: Request):
    user = await require_manage(request)
    return _private_login_response(await asyncio.to_thread(douyin_cli_login.status, user.id))


@router.post("/douyin/cli/login")
async def cli_begin_login(request: Request):
    check_origin(request)
    user = await require_manage(request)
    try:
        body = CliLoginIn.model_validate(await read_json(request, 1024))
    except ValidationError:
        raise ApiError(400, "登录请求格式不正确。")
    return _private_login_response(await asyncio.to_thread(douyin_cli_login.begin, user.id, body.force))


@router.post("/douyin/cli/login/complete")
async def cli_complete_login(request: Request):
    check_origin(request)
    user = await require_manage(request)
    try:
        body = CliCompleteIn.model_validate(await read_json(request, 1024))
    except ValidationError:
        raise ApiError(400, "请刷新页面后检查本次登录。")
    return _private_login_response(await asyncio.to_thread(douyin_cli_login.complete, user.id, body.flowId))
