import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core import auth, rbac
from app.core.auth import CurrentUser
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.skills_runtime import edit_skills, read_skills

router = APIRouter(tags=["skills"])
ID_PATTERN = re.compile(r"^[a-zA-Z0-9_\-]+$")


async def require_read(request: Request) -> CurrentUser:
    user = await auth.require_user(request)
    if not (
        await rbac.allowed(user.id, "skill.read")
        or await rbac.allowed(user.id, "skill.manage")
        or await rbac.allowed(user.id, "user.manage")
    ):
        raise ApiError(403, "没有执行此操作的权限。")
    return user


async def require_manage(request: Request) -> CurrentUser:
    user = await auth.require_user(request)
    if not (
        await rbac.allowed(user.id, "skill.manage")
        or await rbac.allowed(user.id, "user.manage")
    ):
        raise ApiError(403, "没有执行此操作的权限。")
    return user


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class SkillContent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    description: str = Field(default="", max_length=500)
    prompt: str = Field(min_length=1, max_length=20_000)
    enabled: bool = True

    @field_validator("name", "prompt")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("技能名称和指令不能为空。")
        return value


class SkillIn(SkillContent):
    id: str | None = Field(default=None, max_length=100)


class SkillPatch(SkillContent):
    expectedRevision: int = Field(gt=0)


def _public(skill: dict) -> dict:
    return {
        "id": skill.get("id"),
        "name": skill.get("name"),
        "description": skill.get("description") or "",
        "prompt": skill.get("prompt") or "",
        "enabled": bool(skill.get("enabled", True)),
        "revision": int(skill.get("revision") or 1),
    }


@router.get("/skills")
async def skills_list(_: CurrentUser = Depends(require_read)) -> dict:
    return {"skills": [_public(skill) for skill in await read_skills()], "reserved": False}


@router.post("/skills", status_code=201)
async def skills_create(request: Request, _: CurrentUser = Depends(require_manage)) -> dict:
    check_origin(request)
    try:
        body = SkillIn.model_validate(await read_json(request))
    except ValidationError:
        raise ApiError(400, "技能包内容格式不正确。")
    now = _now()
    requested = (body.id or "").strip()
    async with edit_skills() as skills:
        skill = next((item for item in skills if requested and item.get("id") == requested), None)
        revision = 1
        if skill is None:
            skill_id = requested if ID_PATTERN.match(requested) else f"skill_{uuid.uuid4().hex[:12]}"
            skill = {"id": skill_id, "createdAt": now}
            skills.append(skill)
        else:
            revision = int(skill.get("revision") or 1) + 1
        skill.update(
            name=body.name.strip(), description=body.description.strip(), prompt=body.prompt,
            enabled=body.enabled, revision=revision, updatedAt=now,
        )
    return {"skill": _public(skill)}


@router.patch("/skills/{skill_id}")
async def skills_update(
    skill_id: str, request: Request, _: CurrentUser = Depends(require_manage)
) -> dict:
    check_origin(request)
    try:
        body = SkillPatch.model_validate(await read_json(request))
    except ValidationError:
        raise ApiError(400, "技能包内容格式不正确。")
    async with edit_skills() as skills:
        existing = next((item for item in skills if item.get("id") == skill_id), None)
        if not existing:
            raise ApiError(404, "找不到这个技能包。")
        if int(existing.get("revision") or 1) != body.expectedRevision:
            raise ApiError(409, "技能包已更新，请刷新后重试。")
        existing.update(
            name=body.name.strip(), description=body.description.strip(), prompt=body.prompt,
            enabled=body.enabled, revision=body.expectedRevision + 1, updatedAt=_now(),
        )
    return {"skill": _public(existing)}


@router.delete("/skills/{skill_id}")
async def skills_delete(
    skill_id: str, request: Request, _: CurrentUser = Depends(require_manage)
) -> dict:
    check_origin(request)
    async with edit_skills() as skills:
        kept = [item for item in skills if item.get("id") != skill_id]
        if len(kept) == len(skills):
            raise ApiError(404, "找不到这个技能包。")
        skills[:] = kept
    return {"deleted": skill_id}
