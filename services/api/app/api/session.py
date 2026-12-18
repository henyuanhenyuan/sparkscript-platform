from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text

from app.core import accounts, auth, rbac
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.request import check_origin, effective_scheme, read_json
from app.core.security import (
    COOKIE,
    hash_password,
    hash_password_async,
    require_configured,
    token_hash,
    verify_password_async,
)
from app.core.types import EmailAddress

router = APIRouter(tags=["session"])
_DUMMY_PASSWORD_HASH = hash_password("dummy-password-for-timing-equalization")


class LoginInput(BaseModel):
    email: EmailAddress
    password: str = Field(min_length=1, max_length=128)


class PasswordChange(BaseModel):
    currentPassword: str = Field(min_length=1, max_length=128)
    newPassword: str = Field(min_length=12, max_length=128)


def anonymous_payload() -> dict:
    return {
        "authenticated": False,
        "name": "",
        "isAdmin": False,
        "selfHosted": settings.self_hosted,
        "roles": [],
        "permissions": [],
    }


def session_payload(user: CurrentUser) -> dict:
    permissions = rbac.permissions_for_role(user.roles[0]) if user.roles else []
    return {
        "authenticated": True,
        "name": user.name,
        "isAdmin": "user.manage" in permissions,
        "selfHosted": settings.self_hosted,
        "user": {"id": user.id, "email": user.email, "name": user.name},
        "roles": user.roles,
        "permissions": permissions,
    }


@router.get("/session")
async def get_session(request: Request) -> dict:
    user = await auth.current_user(request)
    return session_payload(user) if user else anonymous_payload()


@router.post("/session")
async def login(request: Request, response: Response) -> dict:
    check_origin(request)
    require_configured()
    try:
        body = LoginInput.model_validate(await read_json(request, 4096))
    except ValidationError:
        raise ApiError(400, "请填写有效的邮箱和密码。")

    ip = auth.client_ip(request)
    email = str(body.email).lower()
    if not await auth.login_attempt_allowed(email, ip):
        raise ApiError(429, "尝试次数过多，请 15 分钟后再试。")

    async with session_factory() as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id, email, name, password_hash, is_active
                    FROM users WHERE lower(email) = lower(:email)
                    """
                ),
                {"email": email},
            )
        ).mappings().first()

    candidate_hash = row["password_hash"] if row and row["is_active"] else _DUMMY_PASSWORD_HASH
    password_ok = await verify_password_async(body.password, candidate_hash)
    if not row or not row["is_active"] or not password_ok:
        raise ApiError(401, "邮箱或密码不正确。")

    await auth.clear_login_attempts(email, ip)
    token = await auth.create_session(row["id"], request, row["password_hash"])
    auth.set_session_cookie(response, token, secure=effective_scheme(request) == "https")
    await auth.log_auth(row["id"], "login", ip)
    user = CurrentUser(id=row["id"], email=row["email"], name=row["name"], roles=await rbac.roles_for(row["id"]))
    return session_payload(user)


@router.post("/session/password")
async def change_password(request: Request, user: CurrentUser = Depends(auth.require_permission("user.manage"))) -> dict:
    check_origin(request)
    try:
        body = PasswordChange.model_validate(await read_json(request, 4096))
    except ValidationError:
        raise ApiError(400, "新密码至少 12 位。")

    async with session_factory() as session:
        current_hash = (
            await session.execute(
                text("SELECT password_hash FROM users WHERE id = :id"),
                {"id": user.id},
            )
        ).scalar_one_or_none()
    if not current_hash or not await verify_password_async(body.currentPassword, current_hash):
        raise ApiError(400, "当前密码不正确。")
    if await verify_password_async(body.newPassword, current_hash):
        raise ApiError(400, "新密码不能与当前密码相同。")

    token = request.cookies.get(COOKIE)
    current_session = token_hash(token) if token else ""
    async with session_factory() as session:
        await accounts.manager(session,request,user)
        changed = (await session.execute(
            text("""UPDATE users SET password_hash=:hash,updated_at=now()
                    WHERE id=:id AND password_hash=:verified RETURNING id"""),
            {"hash": await hash_password_async(body.newPassword), "id": user.id, "verified":current_hash},
        )).scalar_one_or_none()
        if not changed:
            raise ApiError(409,"账号凭据已更新，请重新登录。")
        await session.execute(
            text("DELETE FROM sessions WHERE user_id = :id AND id != :current"),
            {"id": user.id, "current": current_session},
        )
        await session.commit()
    await auth.log_auth(user.id, "password_change", auth.client_ip(request))
    return {"ok": True}


@router.delete("/session")
async def logout(request: Request, response: Response) -> dict:
    check_origin(request)
    user = await auth.current_user(request)
    await auth.revoke_session(request)
    if user:
        await auth.log_auth(user.id, "logout", auth.client_ip(request))
    auth.clear_session_cookie(response)
    return anonymous_payload()
