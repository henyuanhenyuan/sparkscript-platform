import json
import uuid
from datetime import datetime, timezone
from typing import Annotated, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import text

from app.api import script_library as library_api
from app.core import auth, rbac
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge
from app.core.product_gate import script_rewrite_fence
from app.core.request import check_origin, read_json
from app.core.scripts.rewrite import rewrite_script
from app.core.scripts.repo import detail, load_script, script_document, validate_id
from app.core.scripts.writing_references import allowed_libraries

router = APIRouter(tags=["scripts"])
router.include_router(library_api.router)
require_read = auth.require_permission("script.read")
require_create = auth.require_permission("script.create")

Identifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-]+$"),
]
SegmentIdentifier = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_\-/]+$"),
]


def _http_url(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("链接须为 http(s) 地址")
    return value


HttpUrl = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=2000),
    AfterValidator(_http_url),
]

Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


class DraftSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Identifier
    label: str = Field(min_length=1, max_length=120)
    mode: str = Field(min_length=1, max_length=120)
    speech: str = Field(max_length=12000)
    visual: str = Field(max_length=6000)


class SimpleSegment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: SegmentIdentifier
    label: str = Field(min_length=1, max_length=120)
    mode: str = Field(min_length=1, max_length=120)
    speech: str = Field(max_length=12000)
    visual: str = Field(max_length=6000)


class ReferenceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    url: HttpUrl
    scope: str = Field(max_length=2000)


class DraftIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: Identifier | None = None
    title: str = Field(min_length=1, max_length=160)
    creator: str = Field(min_length=1, max_length=80)
    product: str = Field(min_length=1, max_length=160)
    segments: list[DraftSegment] = Field(min_length=1, max_length=80)
    tags: list[Tag] = Field(default_factory=list, max_length=12)
    references: list[ReferenceIn] = Field(max_length=30)
    facts: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]] = Field(max_length=80)

    @model_validator(mode="after")
    def unique_segments(self):
        if len({segment.id for segment in self.segments}) != len(self.segments):
            raise ValueError("段落编号不能重复")
        return self


class SimpleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    taskId: Identifier | None = None
    title: str = Field(min_length=1, max_length=160)
    creator: str = Field(min_length=1, max_length=80)
    product: str = Field(min_length=1, max_length=160)
    referenceUrl: str = Field(default="", max_length=2000)
    segments: list[SimpleSegment] = Field(min_length=1, max_length=80)
    tags: list[Tag] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def unique_segments(self):
        if len({segment.id for segment in self.segments}) != len(self.segments):
            raise ValueError("段落编号不能重复")
        return self


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RewriteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instruction: str = Field(min_length=1, max_length=4000)
    reason: str = Field(min_length=1, max_length=4000)


@router.get("/scripts/{script_id}")
async def get_script(script_id: str, user: CurrentUser = Depends(require_read)) -> dict:
    if not {"root", "boss"}.intersection(user.roles):
        async with session_factory() as session:
            row = (await session.execute(text("""
                SELECT id,title,creator,product,status,version,segments,"references",facts,tags,created_at,updated_at,
                       (SELECT value FROM app_meta WHERE key='sentence_locks:' || scripts.id) AS locks
                FROM scripts WHERE id=:id
            """), {"id": validate_id(script_id)})).mappings().first()
        if not row:
            raise ApiError(404, "找不到这份脚本。")
        document = script_document(row)
        document["lockedSegmentIds"] = [item["segmentId"] for item in json.loads(row["locks"] or "[]")]
        return {"script": document, "versions": [], "feedback": [], "reviews": [], "statusHistory": [],
                "user": {"authenticated": True, "name": user.name, "isAdmin": False}}
    return await detail(script_id, user)


@router.get("/scripts/{script_id}/writing-references")
async def writing_references(script_id: str, user: CurrentUser = Depends(require_read)) -> dict:
    sid = validate_id(script_id)
    allowed = allowed_libraries(await rbac.permissions_for(user.id))
    async with session_factory() as session:
        row = (await session.execute(text("""
            SELECT source_snapshot->'writingReferences' AS writing,
                   source_snapshot->'knowledgeReferences' AS retrieved,
                   source_snapshot->'benchmarkStructure' AS benchmark_structure
            FROM research_script_links WHERE script_id = :id
        """), {"id": sid})).mappings().first()
    if not row:
        return {"stage": None, "references": []}
    stage = "writing" if row["writing"] is not None else "retrieved"
    records = row[stage] if isinstance(row[stage], list) else []
    return {"stage": stage, "benchmarkStructure": row["benchmark_structure"] or [], "references": [
        {key: record[key] for key in ("id", "kind", "sourceId", "title")}
        for record in records if isinstance(record, dict) and record.get("kind") in allowed
    ]}


@router.get("/scripts")
async def list_library(view: Literal["full", "compact"] = "full", _: CurrentUser = Depends(require_read)) -> dict:
    async with session_factory() as session:
        rows = (await session.execute(text("""
            SELECT id,title,product,creator,status,version,segments,updated_at FROM scripts
            ORDER BY updated_at DESC,id LIMIT 500
        """))).mappings()
        scripts = []
        for row in rows:
            script = {"id": row["id"], "title": row["title"], "product": row["product"],
                      "creator": row["creator"], "status": row["status"],
                      "version": row["version"], "updatedAt": row["updated_at"]}
            segments = json.loads(row["segments"])
            if view == "compact":
                script["speechText"] = "\n".join(
                    str(segment.get("speech") or "") if isinstance(segment, dict) else ""
                    for segment in segments
                )[:2000]
            else:
                script["segments"] = segments
            scripts.append(script)
        return {"scripts": scripts}


@router.post("/scripts/{script_id}/rewrite", dependencies=[Depends(auth.require_permission("legacy.workflow"))])
async def rewrite_script_endpoint(
    script_id: str, request: Request, user: CurrentUser = Depends(require_create)
) -> dict:
    check_origin(request)
    try:
        body = RewriteIn.model_validate(await read_json(request, 20_000))
    except ValidationError:
        raise ApiError(400, "改写要求与理由都必须填写，且不能过长。")
    return await rewrite_script(user, script_id, body.instruction, body.reason)


@router.post("/scripts", status_code=201, dependencies=[Depends(auth.require_permission("legacy.workflow"))])
async def create_script(request: Request, user: CurrentUser = Depends(require_create)) -> dict:
    check_origin(request)
    payload = await read_json(request, 1_600_000)

    structured = True
    try:
        draft = DraftIn.model_validate(payload)
    except ValidationError:
        structured = False
        try:
            simple = SimpleIn.model_validate(payload)
        except ValidationError:
            raise ApiError(400, "请求内容格式不正确。")

    if structured:
        title = draft.title.strip()
        creator = draft.creator.strip()
        product = draft.product.strip()
        task_id = draft.taskId
        segments = [segment.model_dump() for segment in draft.segments]
        references = [reference.model_dump() for reference in draft.references]
        tags = draft.tags
        facts = draft.facts
        summary = "导入结构化原稿，保留文案、内容、画面与资料，等待团队反馈。"
    else:
        title = simple.title.strip()
        creator = simple.creator.strip()
        product = simple.product.strip()
        task_id = simple.taskId
        segments = [segment.model_dump() for segment in simple.segments]
        reference_url = simple.referenceUrl.strip()
        if reference_url:
            parsed = urlparse(reference_url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                raise ApiError(400, "参考链接格式不正确")
        references = (
            [{"name": "原始参考", "url": reference_url, "scope": "用户提供，尚待核验"}]
            if reference_url
            else []
        )
        tags = simple.tags
        facts = []
        summary = "提交原始稿件，等待团队反馈。"

    script_id = f"script_{uuid.uuid4()}"
    tasks = await script_rewrite_fence(
        {
            "id": script_id,
            "product": product,
            "creator": creator,
            "references": references,
        },
        task_id,
        creating=True,
    )

    now = timestamp()
    segments_json = json.dumps(segments, ensure_ascii=False)
    try:
        async with session_factory() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO scripts (
                        id, title, creator, product, status, version, segments,
                        tags, "references", facts, created_at, updated_at
                    ) VALUES (
                        :id, :title, :creator, :product, 'needs_work', 1, :segments,
                        :tags, :references, :facts, :created_at, :updated_at
                    )
                    """
                ),
                {
                    "id": script_id,
                    "title": title,
                    "creator": creator,
                    "product": product,
                    "segments": segments_json,
                    "tags": json.dumps(tags, ensure_ascii=False),
                    "references": json.dumps(references, ensure_ascii=False),
                    "facts": json.dumps(facts, ensure_ascii=False),
                    "created_at": now,
                    "updated_at": now,
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO script_versions (
                        id, script_id, number, segments, summary, author_name, created_at
                    ) VALUES (
                        :id, :script_id, 1, :segments, :summary, :author_name, :created_at
                    )
                    """
                ),
                {
                    "id": f"version_{uuid.uuid4()}",
                    "script_id": script_id,
                    "segments": segments_json,
                    "summary": summary,
                    "author_name": user.name,
                    "created_at": now,
                },
            )
            if tasks:
                await session.execute(
                    text(
                        """
                        INSERT INTO app_meta (key, value)
                        VALUES (:key, :value)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                        """
                    ),
                    {"key": f"script-task:{script_id}", "value": tasks[0]["id"]},
                )
            await session.commit()
    except Exception as error:
        existing = None
        try:
            existing = await load_script(script_id)
        except ApiError:
            existing = None
        if existing:
            return {"script": existing}
        raise error

    touch_knowledge("scripts")
    return {"script": await load_script(script_id)}


class TagsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tags: list[Tag] = Field(min_length=1, max_length=12)


@router.patch("/scripts/{script_id}/tags", dependencies=[Depends(auth.require_permission("legacy.workflow"))])
async def update_script_tags(
    script_id: str, request: Request, user: CurrentUser = Depends(require_create)
) -> dict:
    check_origin(request)
    try:
        body = TagsIn.model_validate(await read_json(request, 30000))
    except ValidationError:
        raise ApiError(400, "请至少填写一个脚本标签。")
    tags = list(dict.fromkeys(tag.strip() for tag in body.tags if tag.strip()))
    if not tags:
        raise ApiError(400, "请至少填写一个脚本标签。")
    now = timestamp()
    async with session_factory() as session:
        result = await session.execute(
            text("UPDATE scripts SET tags = :tags, updated_at = :now WHERE id = :id"),
            {"tags": json.dumps(tags, ensure_ascii=False), "now": now, "id": script_id},
        )
        await session.commit()
    if not result.rowcount:
        raise ApiError(404, "找不到这份脚本。")
    touch_knowledge("scripts")
    return {"script": await load_script(script_id)}