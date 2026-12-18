import re

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text

from app.core import accounts, auth
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.security import COOKIE, token_hash

router = APIRouter(tags=["sessions"])
FINGERPRINT = re.compile(r"[0-9a-f]{12}")


class RevokeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope: str | None = None
    sessionId: str | None = None


def current_session(request: Request) -> str:
    token = request.cookies.get(COOKIE)
    return token_hash(token) if token else ""


@router.get("/sessions")
async def list_sessions(request: Request, user: CurrentUser = Depends(auth.require_permission("user.manage"))) -> dict:
    active = current_session(request)
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, created_at, expires_at, user_agent, ip
                    FROM sessions
                    WHERE user_id = :uid AND expires_at > now()
                    ORDER BY created_at DESC
                    """
                ),
                {"uid": user.id},
            )
        ).mappings().all()
    items = [
        {
            "id": row["id"][:12],
            "createdAt": row["created_at"],
            "expiresAt": row["expires_at"],
            "userAgent": row["user_agent"] or "",
            "ip": row["ip"] or "",
            "current": row["id"] == active,
        }
        for row in rows
    ]
    items.sort(key=lambda item: not item["current"])
    return {"sessions": items}


@router.post("/sessions/revoke")
async def revoke_sessions(request: Request, user: CurrentUser = Depends(auth.require_permission("user.manage"))) -> dict:
    check_origin(request)
    try:
        body = RevokeInput.model_validate(await read_json(request, 4096))
    except ValidationError:
        raise ApiError(400, "请指定要退出的会话。")
    others = body.scope == "others"
    single = bool(body.sessionId)
    if others == single:
        raise ApiError(400, "请指定要退出的会话。")

    active = current_session(request)
    async with session_factory() as session:
        await accounts.manager(session,request,user)
        if others:
            result = await session.execute(
                text("DELETE FROM sessions WHERE user_id = :uid AND id != :current"),
                {"uid": user.id, "current": active},
            )
        else:
            prefix = (body.sessionId or "").strip()
            if not FINGERPRINT.fullmatch(prefix):
                raise ApiError(400, "会话标识不正确。")
            target = (
                await session.execute(
                    text("SELECT id FROM sessions WHERE user_id = :uid AND id LIKE :prefix LIMIT 1"),
                    {"uid": user.id, "prefix": f"{prefix}%"},
                )
            ).scalar_one_or_none()
            if not target:
                raise ApiError(404, "找不到该会话。")
            if target == active:
                raise ApiError(409, "不能移除当前登录会话。")
            result = await session.execute(
                text("DELETE FROM sessions WHERE id = :id AND user_id = :uid"),
                {"id": target, "uid": user.id},
            )
        await session.commit()
    return {"revoked": result.rowcount}
