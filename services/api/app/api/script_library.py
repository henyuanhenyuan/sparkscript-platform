from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app.core import auth
from app.core.research import store as research_store
from app.core.scripts import library as script_library
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch
from app.core.request import check_origin, read_json

router = APIRouter(tags=["scripts"])
write = auth.require_permission("script.create")
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Creator = Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class Segment(BaseModel):
    id: Annotated[str, StringConstraints(min_length=1, max_length=160)] | None = None
    label: Label
    mode: Annotated[str, StringConstraints(max_length=120)] | None = None
    speech: Annotated[str, StringConstraints(max_length=12000)] | None = None
    visual: Annotated[str, StringConstraints(max_length=6000)] | None = None


class SegmentPatch(Segment):
    model_config = ConfigDict(extra="forbid")
    label: Label | None = None


Segments = Annotated[list[Segment], Field(min_length=1, max_length=80)]
SegmentPatches = Annotated[list[SegmentPatch], Field(min_length=1, max_length=80)]


class ManualDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Name
    product: Name
    creator: Creator = ""
    segments: Segments
    requestId: UUID | None = None


class ManualEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expectedVersion: int = Field(strict=True, gt=0)
    title: Name | None = None
    product: Name | None = None
    creator: Creator | None = None
    segments: SegmentPatches | None = None

    @model_validator(mode="after")
    def includes_changes(self):
        if not self.model_fields_set - {"expectedVersion"} or any(
            getattr(self, key) is None for key in self.model_fields_set
        ):
            raise ValueError("请至少填写一个有效编辑字段")
        return self


class TemplateRow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    line: int = Field(gt=0, strict=True)
    speech: str = Field(max_length=12000)
    visual: str = Field(max_length=6000)
    speechSlice: int | None = Field(default=None, gt=0, strict=True)
    visualSlice: int | None = Field(default=None, gt=0, strict=True)


class TemplateDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: Name
    benchmarkId: Name
    standardId: Name
    revision: int = Field(gt=0, strict=True)
    title: Name
    product: Name
    creator: Creator = ""
    rows: list[TemplateRow] = Field(min_length=1, max_length=80)
    requestId: UUID | None = None


async def read_form(request, model):
    check_origin(request)
    try:
        return model.model_validate(await read_json(request, 1_600_000))
    except ValidationError as exc:
        issue = exc.errors()[0]
        raise ApiError(400, field_error(issue)) from exc


def field_error(issue):
    labels = {"title": "脚本标题", "product": "所属商品", "creator": "达人",
              "expectedVersion": "脚本版本", "segments": "脚本段落", "requestId": "提交编号",
              "rows": "模板段落", "line": "模板行号", "speechSlice": "口播切片", "visualSlice": "画面切片",
              "taskId": "研究任务", "benchmarkId": "对标编号", "standardId": "模板编号", "revision": "研究资料版本",
              "id": "段落编号", "label": "段落名称", "mode": "表现方式", "speech": "文案", "visual": "画面"}
    location = issue["loc"]
    field = labels.get(location[-1], str(location[-1])) if location else "脚本内容"
    if len(location) >= 2 and location[0] in {"segments", "rows"} and isinstance(location[1], int):
        field = f"第 {location[1] + 1} 段{field}" if len(location) > 2 else f"第 {location[1] + 1} 段"
    constraints = issue.get("ctx", {})
    match issue["type"]:
        case "string_too_long":
            return f"{field}最多 {constraints['max_length']} 字。"
        case "missing" | "string_too_short":
            return f"请填写{field}。"
        case "string_type":
            return f"{field}应为文本。"
        case "list_type" | "too_short" | "too_long":
            return f"{field}应为 1–80 段的列表。"
        case "int_type" | "greater_than":
            return f"{field}应为正整数。"
        case "uuid_type" | "uuid_parsing":
            return f"{field}应为有效的 UUID。"
        case "extra_forbidden":
            return f"不能提交字段 {field}。"
        case _:
            return "请至少填写一个有效编辑字段。" if not location else f"{field}格式不正确。"


@router.post("/scripts/library", status_code=201)
async def create(request: Request, user: CurrentUser = Depends(write)):
    body = await read_form(request, ManualDraft)
    async with session_factory.begin() as session:
        script = await script_library.create(
            session, user, body.title, body.product, body.creator or "未指定达人",
            [part.model_dump(exclude_none=True) for part in body.segments], body.requestId)
    touch("scripts")
    return {"script": script}


@router.get("/scripts/library/template-preview")
async def template_preview(taskId: str, benchmarkId: str, standardId: str, user: CurrentUser = Depends(write)):
    auth.check_permission(user, "task.read")
    task = await research_store.read(taskId)
    return script_library.template_preview(task, benchmarkId, standardId)


@router.post("/scripts/library/template-draft", status_code=201)
async def create_from_template(request: Request, user: CurrentUser = Depends(write)):
    auth.check_permission(user, "task.read")
    body = await read_form(request, TemplateDraft)
    async with session_factory.begin() as session:
        task = await research_store.lock_task(session, body.taskId)
        if body.revision != task["revision"]:
            raise ApiError(409, "研究资料已更新，请重新载入模板并核对切片。")
        preview = script_library.template_preview(task, body.benchmarkId, body.standardId)
        parts, mapping = script_library.template_segments(preview, [row.model_dump() for row in body.rows])
        references = [{"url": preview["benchmarkUrl"], "name": preview["benchmarkTitle"], "scope": "本稿使用的原片拆解"}]
        script = await script_library.create(
            session, user, body.title, body.product, body.creator or "未指定达人", parts, body.requestId,
            mapping=mapping, references=references)
    touch("scripts")
    return {"script": script}


@router.patch("/scripts/{script_id}/content")
async def edit(script_id: str, request: Request, user: CurrentUser = Depends(write)):
    body = await read_form(request, ManualEdit)
    async with session_factory.begin() as session:
        current = await script_library.locked_document(session, script_id, body.expectedVersion)
        changes = body.model_dump(exclude_unset=True, exclude_none=True, exclude={"expectedVersion"})
        if "creator" in changes and not changes["creator"]:
            changes["creator"] = "未指定达人"
        if "segments" in changes:
            changes["segments"] = script_library.merge_segments(changes["segments"], current["segments"])
        if all(current[key] == value for key, value in changes.items()):
            return {"script": current}
        content = {key: changes.get(key, current[key]) for key in ("title","product","creator","segments")}
        script = await script_library.revise(session, current, **content, author=user.name, summary="手动编辑脚本。")
    touch("scripts")
    return {"script": script}