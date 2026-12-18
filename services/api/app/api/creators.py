from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.core import auth, creator_styles
from app.core.auth import CurrentUser
from app.core.creators import create_creator, list_creators, save_styles, style_profile, update_creator
from app.core.errors import ApiError
from app.core.request import check_origin, read_json
from app.core.scripts.repo import validate_id

router = APIRouter(tags=["creators"])
require_read = auth.require_permission("creator.read")
require_write = auth.require_permission("creator.write")


class CreatorIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=80)
    summary: str = Field(default="", max_length=4000)
    style: str = Field(default="", max_length=2000)
    videoUrls: list[str] = Field(default_factory=list, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=20)
    category: str = Field(default="", max_length=80)
    platform: str = Field(default="", max_length=40)
    profileUrl: str = Field(default="", max_length=2000)
    followers: int | None = Field(default=None, ge=0)
    notes: str = Field(default="", max_length=4000)
    status: Literal["active", "archived"] | None = None


class CreatorPatch(CreatorIn):
    name: str | None = Field(None, min_length=1, max_length=80)
    expectedRevision: int = Field(gt=0)


class StyleRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedRevision: int = Field(gt=0, strict=True)


class StyleSelection(StyleRevision):
    tags: list[creator_styles.StyleTag] = Field(max_length=20)


@router.get("/creators")
async def creators_list(request: Request, _: CurrentUser = Depends(require_read)) -> dict:
    return await list_creators(
        status=(request.query_params.get("status") or "active").strip(),
        query=request.query_params.get("q") or "",
        category=request.query_params.get("category") or "",
    )


@router.post("/creators", status_code=201)
async def creators_create(request: Request, user: CurrentUser = Depends(require_write)) -> dict:
    check_origin(request)
    try:
        body = CreatorIn.model_validate(await read_json(request, 40_000))
    except ValidationError:
        raise ApiError(400, "达人信息格式不正确。")
    return await create_creator(user, body.model_dump())


@router.patch("/creators/{creator_id}")
async def creators_update(
    creator_id: str, request: Request, user: CurrentUser = Depends(require_write)
) -> dict:
    check_origin(request)
    validate_id(creator_id)
    try:
        body = CreatorPatch.model_validate(await read_json(request, 40_000))
    except ValidationError:
        raise ApiError(400, "达人信息格式不正确。")
    data = body.model_dump(exclude_unset=True)
    expected = data.pop("expectedRevision")
    return await update_creator(user, creator_id, data, expected)


@router.put("/creators/{creator_id}/style-tags")
async def style_tags(creator_id: str, request: Request, user: CurrentUser = Depends(require_write)):
    check_origin(request)
    validate_id(creator_id)
    try:
        selection = StyleSelection.model_validate(await read_json(request, 16_000))
    except ValidationError as exc:
        raise ApiError(400, "风格标签最多 20 个，每个 1–32 字，来源为手工或 AI。") from exc
    return await save_styles(user,creator_id,selection.expectedRevision,tags=[tag.model_dump() for tag in selection.tags])


@router.post("/creators/{creator_id}/style-tags/recommend")
async def suggest_style_tags(creator_id: str, request: Request, user: CurrentUser = Depends(require_write)):
    check_origin(request)
    validate_id(creator_id)
    try:
        revision = StyleRevision.model_validate(await read_json(request, 1_000)).expectedRevision
    except ValidationError as exc:
        raise ApiError(400, "请提供当前达人资料版本。") from exc
    profile = await style_profile(creator_id, revision)
    suggestions = await creator_styles.recommend(profile.get("style"))
    # The model call can outlive the manager's session or role.
    user = auth.check_permission(await auth.require_user(request), "creator.write")
    return await save_styles(user,creator_id,revision,suggestions=suggestions)