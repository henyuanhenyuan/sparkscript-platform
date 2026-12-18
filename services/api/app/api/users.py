import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core import accounts, auth
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.request import check_origin
from app.core.security import COOKIE, hash_password_async, token_hash, verify_password_async
from app.core.types import EmailAddress

router = APIRouter(tags=["users"])
require_manage = auth.require_permission("user.manage")
Roles = Annotated[list[Literal["boss","root","employee"]], Field(min_length=1, max_length=1)]
COLUMNS = "id,email,name,is_active,role,created_at,last_login_at"


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: EmailAddress
    name: str = Field(min_length=1, max_length=40)
    password: str = Field(min_length=12, max_length=128)
    roles: Roles = Field(default_factory=lambda: ["employee"])


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=40)
    email: EmailAddress | None = None
    password: str | None = Field(default=None, min_length=12, max_length=128)
    is_active: bool | None = Field(default=None, strict=True)
    roles: Roles | None = None

    @model_validator(mode="after")
    def fields_present(self):
        if not self.model_fields_set or any(getattr(self,k) is None for k in self.model_fields_set):
            raise ValueError("更新字段不能为空")
        return self


def user_payload(row):
    return {"id":row["id"], "email":row["email"], "name":row["name"], "isActive":row["is_active"],
            "createdAt":row["created_at"], "lastLoginAt":row["last_login_at"], "roles":[row["role"]]}


async def target(session, user_id):
    row = (await session.execute(text(f"SELECT {COLUMNS},password_hash FROM users WHERE id=:id FOR UPDATE"),
                                 {"id":user_id})).mappings().first()
    if not row:
        raise ApiError(404, "找不到该用户。")
    return row


@router.get("/users")
async def list_users(_: CurrentUser = Depends(require_manage)) -> dict:
    async with session_factory() as session:
        rows = (await session.execute(text(f"SELECT {COLUMNS} FROM users ORDER BY created_at,id"))).mappings()
        return {"users": [user_payload(row) for row in rows]}


@router.post("/users")
async def create_user(request: Request, body: UserCreate, actor: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    desired_role = body.roles[0]
    try:
        async with session_factory.begin() as session:
            role = await accounts.manager(session,request,actor)
            accounts.protect_boss(role,None,desired_role)
            row = (await session.execute(text(f"""
                INSERT INTO users(id,email,name,password_hash,role) VALUES (:id,:email,:name,:hash,:role)
                RETURNING {COLUMNS}
            """), {"id":str(uuid.uuid4()), "email":str(body.email).lower(), "name":body.name,
                   "hash":await hash_password_async(body.password), "role":desired_role})).mappings().one()
            await accounts.audit(session,actor,"user.create:" + row["id"],request)
    except IntegrityError as exc:
        raise ApiError(409, "该邮箱已存在。") from exc
    return {"user":user_payload(row)}


@router.delete("/users/{user_id}")
async def delete_user(request: Request, user_id: str, actor: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    async with session_factory.begin() as session:
        role = await accounts.manager(session,request,actor)
        row = await target(session,user_id)
        accounts.protect_boss(role,row["role"])
        if user_id == actor.id:
            raise ApiError(409, "不能删除自己的账号。")
        await accounts.keep_boss(session,row)
        await session.execute(text("DELETE FROM users WHERE id=:id"), {"id":user_id})
        await accounts.audit(session,actor,"user.delete:" + user_id,request)
    return {"deleted":user_id}


@router.patch("/users/{user_id}")
async def update_user(request: Request, user_id: str, body: UserUpdate, actor: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    try:
        async with session_factory.begin() as session:
            actor_role = await accounts.manager(session,request,actor)
            current = await target(session,user_id)
            role = body.roles[0] if body.roles else current["role"]
            active = current["is_active"] if body.is_active is None else body.is_active
            accounts.protect_boss(actor_role,current["role"],role)
            if actor.id == user_id and not active:
                raise ApiError(409, "不能停用自己的账号。")
            if not active or role != "boss":
                await accounts.keep_boss(session,current)
            promotion = role == "boss" and current["role"] != role
            if promotion and (not body.password or await verify_password_async(body.password,current["password_hash"])):
                raise ApiError(400, "晋升 BOSS 必须同时设置一个与当前不同的新密码。")
            email = str(body.email).lower() if body.email else current["email"]
            updated = (await session.execute(text(f"""
                UPDATE users SET role=:role,is_active=:active,email=:email,name=:name,
                    password_hash=COALESCE(:hash,password_hash),updated_at=now()
                WHERE id=:id RETURNING {COLUMNS}
            """), {"id":user_id, "role":role, "active":active, "name":body.name or current["name"], "email":email,
                   "hash":await hash_password_async(body.password) if body.password else None})).mappings().one()
            changed_access = role != current["role"] or not active or email != current["email"]
            if changed_access or body.password:
                keep = token_hash(request.cookies.get(COOKIE) or "") if not changed_access and actor.id == user_id else ""
                await session.execute(text("DELETE FROM sessions WHERE user_id=:id AND id<>:keep"),
                                      {"id":user_id,"keep":keep})
            await accounts.audit(session,actor,"user.update:" + user_id,request)
    except IntegrityError as exc:
        raise ApiError(409,"该邮箱已存在。") from exc
    return {"user":user_payload(updated)}
