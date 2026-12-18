"""Serialize identity changes and recheck the initiating session under the same lock."""

from sqlalchemy import text

from app.core.errors import ApiError
from app.core.security import COOKIE, token_hash


async def manager(session, request, user):
    await session.execute(text("SELECT pg_advisory_xact_lock(712043,15)"))
    role = (await session.execute(text("""
        SELECT u.role FROM users u JOIN sessions s ON u.id=s.user_id
        WHERE u.id=:uid AND u.is_active AND s.id=:sid AND s.expires_at>now() FOR UPDATE OF u
    """), {"uid":user.id, "sid":token_hash(request.cookies.get(COOKIE) or "")})).scalar_one_or_none()
    if not role:
        raise ApiError(401, "账号或会话已更新，请重新登录。")
    if role not in ("boss", "root"):
        raise ApiError(403, "没有账号管理权限。")
    return role


def protect_boss(actor_role, current_role, desired_role=None):
    if actor_role != "boss" and "boss" in {current_role, desired_role}:
        raise ApiError(403, "只有 BOSS 可以管理或分配 BOSS 账号。")


async def keep_boss(session, target):
    if target["role"] == "boss" and target["is_active"]:
        other = (await session.execute(text("""
            SELECT EXISTS(SELECT 1 FROM users WHERE id<>:id AND role='boss' AND is_active AND password_hash<>'')
        """), {"id":target["id"]})).scalar_one()
        if not other:
            raise ApiError(409, "必须保留一个可登录的 BOSS 账号。")


async def audit(session, actor, action, request):
    from app.core.auth import client_ip
    await session.execute(text("INSERT INTO auth_events(user_id,action,ip) VALUES (:id,:action,:ip)"),
                          {"id":actor.id, "action":action, "ip":client_ip(request)})
