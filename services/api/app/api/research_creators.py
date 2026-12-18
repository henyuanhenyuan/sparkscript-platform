"""Choose a performer for a research task without granting access to the directory."""

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.api.research import Revision, body
from app.core import auth, creator_styles
from app.core.research import ai_creator as research_ai_creator
from app.core.research import store as store
from app.core.scripts.benchmark import accepted_benchmark_ids, selected_benchmarks
from app.core.errors import ApiError
from app.core.request import check_origin
from app.core.research.evidence import require_stage
from app.core.research.style_match import matches

router = APIRouter(tags=["research"], dependencies=[Depends(auth.require_permission("task.read"))])


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    creatorId: str | None = Field(max_length=160)
    revision: Revision
    styleTags: list[creator_styles.Label] | None = Field(None,max_length=20)


class GenerationSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Revision
    benchmarkIds: list[str] = Field(max_length=100)


class StyleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Revision


class ModeSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Revision
    mode: Literal["library", "ai"]


class AICreatorEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Revision
    name: str = Field(min_length=1, max_length=20)
    style: str = Field(min_length=10, max_length=300)
    tags: list[str] = Field(min_length=3, max_length=6)


class AICreatorSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: Revision
    tags: list[str] = Field(max_length=6)


@router.get("/research-creators")
async def choices():
    async with store.session_factory() as session:
        rows = await session.execute(text("SELECT id,name,payload FROM creators WHERE status='active' ORDER BY name,id"))
        creators = []
        for row in rows.mappings():
            profile = creator_styles.payload(row["payload"])
            creators.append({
                "id": row["id"],
                "name": row["name"],
                "style": str(profile.get("style") or ""),
                "styleTags": creator_styles.public_tags(profile),
            })
        return {"creators": creators}


@router.put("/research/{task_id}/generation-selection", dependencies=[Depends(auth.require_permission("script.create"))])
async def generation_selection(task_id: str, args: GenerationSelection, request: Request):
    check_origin(request)
    async with store.session_factory.begin() as session:
        task = await store.lock_task(session, task_id)
        if task["revision"] != args.revision:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        require_stage(task, "script")
        available = set(accepted_benchmark_ids(task)) & {video["id"] for video in task["benchmarks"]}
        ids = set(args.benchmarkIds)
        if len(ids) != len(args.benchmarkIds) or not ids.issubset(available):
            raise ApiError(422, "生成对标须为本期已采用且未打回的不同作品。")
        chosen = [vid for vid in task["acceptedIds"] if vid in ids]
        if task.get("generationBenchmarkIds") != chosen:
            task["generationBenchmarkIds"] = chosen
            await store._update(session, task)
    return store.public(task, include_report_details=False)


@router.post("/research/{task_id}/style-match", dependencies=[Depends(auth.require_permission("script.create"))])
async def style_match(task_id: str, args: StyleRequest, request: Request):
    check_origin(request)
    task = await store.read(task_id, args.revision)
    require_stage(task, "script")
    videos = selected_benchmarks(task)
    if not videos:
        raise ApiError(422, "请先勾选至少一条本次生成的对标。")
    async with store.session_factory() as session:
        rows = await session.execute(text("SELECT id,name,payload FROM creators WHERE status='active' ORDER BY name,id"))
        return {"benchmarkIds": [video["id"] for video in videos], **matches(videos, rows.mappings())}


@router.put("/research/{task_id}/creator-mode", dependencies=[Depends(auth.require_permission("task.write"))])
async def select_creator_mode(task_id: str, args: ModeSelection, request: Request):
    check_origin(request)
    async with store.session_factory.begin() as session:
        task = await store.lock_task(session, task_id)
        if task["revision"] != args.revision:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        require_stage(task, "script")
        if task.get("creatorMode") != args.mode:
            task["creatorMode"] = args.mode
            await store._update(session, task)
    return store.public(task)


@router.post("/research/{task_id}/ai-creator", dependencies=[Depends(auth.require_permission("script.create"))])
async def generate_ai_creator(task_id: str, args: StyleRequest, request: Request):
    check_origin(request)
    task = await store.read(task_id, args.revision)
    require_stage(task, "script")
    profile = await research_ai_creator.generate(task)
    async with store.session_factory.begin() as session:
        current = await store.lock_task(session, task_id)
        if current["revision"] != args.revision:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        profile["selectedTags"] = list(profile.get("tags") or [])
        current["aiCreator"] = profile
        current["creatorMode"] = "ai"
        await store._update(session, current)
    return store.public(current)


@router.put("/research/{task_id}/ai-creator", dependencies=[Depends(auth.require_permission("script.create"))])
async def save_ai_creator(task_id: str, args: AICreatorEdit, request: Request):
    check_origin(request)
    name = args.name.strip()
    style = args.style.strip()
    if not name or len(style) < 10:
        raise ApiError(400, "请填写 AI 达人名称和至少 10 字的风格原文。")
    tags = list(dict.fromkeys(tag.strip() for tag in args.tags if tag.strip()))
    if len(tags) != len(args.tags) or not 3 <= len(tags) <= 6 or any(not 2 <= len(tag) <= 8 for tag in tags):
        raise ApiError(400, "AI 达人标签需要 3–6 个、每个 2–8 字且不重复。")
    async with store.session_factory.begin() as session:
        task = await store.lock_task(session, task_id)
        if task["revision"] != args.revision:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        require_stage(task, "script")
        prior = task.get("aiCreator") if isinstance(task.get("aiCreator"), dict) else {}
        selected = [tag for tag in prior.get("selectedTags") or [] if tag in tags] or tags
        task["aiCreator"] = {
            "name": name,
            "style": style,
            "tags": tags,
            "selectedTags": selected,
            "generatedAt": store.timestamp(),
            "editedAt": store.timestamp(),
        }
        task["creatorMode"] = "ai"
        await store._update(session, task)
    return store.public(task)


@router.put("/research/{task_id}/ai-creator-selection", dependencies=[Depends(auth.require_permission("task.write"))])
async def select_ai_creator_tags(task_id: str, args: AICreatorSelection, request: Request):
    check_origin(request)
    tags = list(dict.fromkeys(tag.strip() for tag in args.tags if tag.strip()))
    if len(tags) != len(args.tags):
        raise ApiError(400, "AI 达人风格标签不能重复或为空。")
    async with store.session_factory.begin() as session:
        task = await store.lock_task(session, task_id)
        if task["revision"] != args.revision:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        require_stage(task, "script")
        profile = task.get("aiCreator") if isinstance(task.get("aiCreator"), dict) else None
        if not profile:
            raise ApiError(409, "请先生成 AI 达人。")
        available = set(profile.get("tags") or [])
        if not set(tags).issubset(available):
            raise ApiError(409, "AI 达人风格标签已变化，请刷新后重新选择。")
        profile["selectedTags"] = tags
        task["aiCreator"] = profile
        task["creatorMode"] = "ai"
        await store._update(session, task)
    return store.public(task)


@router.put("/research/{task_id}/creator", dependencies=[Depends(auth.require_permission("task.write"))])
async def select_creator(task_id: str, request: Request):
    check_origin(request)
    args = await body(request, Selection)
    async with store.session_factory.begin() as session:
        task = await store.lock_task(session, task_id)
        if task["revision"] != args.revision:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        name = None
        available = []
        if args.creatorId is not None:
            name, available = await creator_styles.performer(session,args.creatorId)
        elif args.styleTags:
            raise ApiError(400, "请先选择达人，再选择风格标签。")
        prior = task.get("creatorStyleTags") or []
        if args.styleTags is None:
            selected = ([t for t in prior if t in available] if task.get("creatorId") == args.creatorId else [])
        else:
            selected = creator_styles.select_tags(args.styleTags,available)
        if ((task.get("creatorId"), task.get("creatorName") or task.get("creator"), prior, task.get("creatorMode"))
                != (args.creatorId, name, selected, "library")):
            task.pop("creator", None)
            task.pop("generation", None)
            task.pop("scriptResults", None)
            task.update(creatorId=args.creatorId, creatorName=name, creatorStyleTags=selected,
                        creatorMode="library", scriptId=None)
            await store._update(session, task)
    return store.public(task)