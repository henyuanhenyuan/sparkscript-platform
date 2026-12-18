import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from fastapi import Depends, Request, Response
from sqlalchemy import text

from app.core import rbac
from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.security import (
    COOKIE,
    SESSION_SECONDS,
    encode64,
    hmac_sha256,
    token_hash,
)


@dataclass
class CurrentUser:
    id: str
    email: str
    name: str
    roles: list[str]
    session_id: str | None = field(default=None, repr=False)


def client_ip(request: Request) -> str:
    if settings.trust_proxy:
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            parts = [part.strip() for part in forwarded.split(",") if part.strip()]
            if parts:
                return parts[-1]
    return request.client.host if request.client else "unknown"


def set_session_cookie(response: Response, token: str, secure: bool) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_SECONDS,
        httponly=True,
        samesite="strict",
        secure=secure,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/")


async def create_session(user_id: str, request: Request, verified_hash: str) -> str:
    token = secrets.token_urlsafe(32)
    expires = datetime.now(timezone.utc) + timedelta(seconds=SESSION_SECONDS)
    async with session_factory() as session:
        # A password verified before a reset/promotion must never create a fresh session.
        locked = (await session.execute(text("""
            SELECT id FROM users WHERE id=:uid AND password_hash=:hash AND is_active FOR UPDATE
        """), {"uid":user_id,"hash":verified_hash})).scalar_one_or_none()
        if not locked:
            raise ApiError(401,"账号凭据已更新，请重新登录。")
        await session.execute(text("DELETE FROM sessions WHERE expires_at < now()"))
        await session.execute(
            text(
                """
                INSERT INTO sessions (id, user_id, expires_at, user_agent, ip)
                VALUES (:id, :user_id, :expires_at, :user_agent, :ip)
                """
            ),
            {
                "id": token_hash(token),
                "user_id": user_id,
                "expires_at": expires,
                "user_agent": request.headers.get("user-agent", "")[:500],
                "ip": client_ip(request),
            },
        )
        await session.execute(
            text("UPDATE users SET last_login_at = now(), updated_at = now() WHERE id = :id"),
            {"id": user_id},
        )
        await session.commit()
    return token


async def current_user(request: Request) -> CurrentUser | None:
    token = request.cookies.get(COOKIE)
    if not token or len(token) > 200:
        return None
    session_id = token_hash(token)
    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT u.id, u.email, u.name, u.is_active, u.role
                    FROM sessions s
                    JOIN users u ON u.id = s.user_id
                    WHERE s.id = :id AND s.expires_at > now()
                    """
                ),
                {"id": session_id},
            )
        ).mappings().first()
    if not row or not row["is_active"]:
        return None
    return CurrentUser(
        id=row["id"],
        email=row["email"],
        name=row["name"],
        roles=[row["role"]],
        session_id=session_id,
    )


async def require_user(request: Request) -> CurrentUser:
    user = await current_user(request)
    if user is None:
        raise ApiError(401, "请先登录。")
    return user


def check_permission(user: CurrentUser, permission: str) -> CurrentUser:
    if not user.roles or not rbac.permits(user.roles[0], permission):
        raise ApiError(403, "没有执行此操作的权限。")
    return user


def require_permission(permission: str):
    async def dependency(user: CurrentUser = Depends(require_user)) -> CurrentUser:
        return check_permission(user, permission)

    return dependency


async def revoke_session(request: Request) -> None:
    token = request.cookies.get(COOKIE)
    if not token:
        return
    async with session_factory() as session:
        await session.execute(text("DELETE FROM sessions WHERE id = :id"), {"id": token_hash(token)})
        await session.commit()


async def login_attempt_allowed(email: str, ip: str) -> bool:
    pair_key = encode64(hmac_sha256(f"login:{email.lower()}:{ip}", settings.session_secret))
    account_key = encode64(hmac_sha256(f"login-account:{email.lower()}", settings.session_secret))
    now = int(time.time() * 1000)
    window = now - 15 * 60 * 1000
    upsert_sql = text(
        """
        INSERT INTO login_attempts (key, attempts, window_started_at)
        VALUES (:key, 1, :now)
        ON CONFLICT (key) DO UPDATE SET
            attempts = CASE
                WHEN login_attempts.window_started_at < :window THEN 1
                ELSE login_attempts.attempts + 1
            END,
            window_started_at = CASE
                WHEN login_attempts.window_started_at < :window THEN :now
                ELSE login_attempts.window_started_at
            END
        RETURNING attempts
        """
    )
    async with session_factory() as session:
        await session.execute(
            text("DELETE FROM login_attempts WHERE window_started_at < :window"),
            {"window": window},
        )
        pair_attempts = (
            await session.execute(upsert_sql, {"key": pair_key, "now": now, "window": window})
        ).scalar_one()
        account_attempts = (
            await session.execute(upsert_sql, {"key": account_key, "now": now, "window": window})
        ).scalar_one()
        await session.commit()
    return pair_attempts <= 10 and account_attempts <= 30


async def clear_login_attempts(email: str, ip: str) -> None:
    pair_key = encode64(hmac_sha256(f"login:{email.lower()}:{ip}", settings.session_secret))
    account_key = encode64(hmac_sha256(f"login-account:{email.lower()}", settings.session_secret))
    async with session_factory() as session:
        await session.execute(
            text("DELETE FROM login_attempts WHERE key IN (:pair_key, :account_key)"),
            {"pair_key": pair_key, "account_key": account_key},
        )
        await session.commit()


async def log_auth(user_id: str | None, action: str, ip: str) -> None:
    async with session_factory() as session:
        await session.execute(
            text("INSERT INTO auth_events (user_id, action, ip) VALUES (:user_id, :action, :ip)"),
            {"user_id": user_id, "action": action, "ip": ip},
        )
        await session.commit()
