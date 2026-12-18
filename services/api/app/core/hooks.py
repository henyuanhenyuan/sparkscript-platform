import json
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import text

from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge
from app.core.product_gate import validate_hook_references
from app.core.product_rules import research_blocker, search_ready
from app.core.product_tasks import _persist, invalidate_task_approval, load_task
from app.core.scripts.actions import timestamp

TRACKING_KEYS = {
    "from",
    "enter_from",
    "enter_method",
    "previous_page",
    "share_app_name",
    "share_channel",
    "share_link_id",
    "share_token",
    "share_sign",
    "is_copy_url",
    "is_from_webapp",
    "sender_device",
    "web_id",
    "mstoken",
    "tt_from",
    "ug_source",
}
TAG_FIELDS = ("needs", "emotions", "forms")
METRIC_KEYS = ("likes", "comments", "shares", "salesAmount")


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4()}"


def normalize_hook_url(value: str) -> str:
    parsed = urlparse(value.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("原视频链接第 1 行：请只填完整的 http(s) 网址，不要附带标题或分享口令。")
    query = [
        (key, item)
        for key, item in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_KEYS
    ]
    query.sort()
    path = parsed.path.rstrip("/") or "/"
    return urlunparse(parsed._replace(path=path, query=urlencode(query), fragment=""))


def normalize_hook_input(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("请求内容格式不正确。")
    metrics = value.get("metrics") or {}
    normalized = {
        "title": value.get("title", ""),
        "sourceUrl": normalize_hook_url(value.get("sourceUrl", "")),
        "sourceProduct": value.get("sourceProduct", ""),
        "creator": value.get("creator") or "",
        "category": value.get("category") or "",
        "publishedOn": value.get("publishedOn") or "",
        "openingTimeRange": value.get("openingTimeRange") or "",
        "openingText": value.get("openingText") or "",
        "visualNotes": value.get("visualNotes") or "",
        "audioNotes": value.get("audioNotes") or "",
        "whyItWorks": value.get("whyItWorks") or "",
        "needs": value.get("needs") or [],
        "emotions": value.get("emotions") or [],
        "forms": value.get("forms") or [],
        "suitableFor": value.get("suitableFor") or "",
        "unsuitableFor": value.get("unsuitableFor") or "",
        "evidenceNote": value.get("evidenceNote") or "",
        "videoReviewed": bool(value.get("videoReviewed")),
        "audioReviewed": bool(value.get("audioReviewed")),
        "metrics": {
            "likes": metrics.get("likes"),
            "comments": metrics.get("comments"),
            "shares": metrics.get("shares"),
            "salesAmount": metrics.get("salesAmount"),
            "observedOn": metrics.get("observedOn") or "",
            "evidenceUrl": metrics.get("evidenceUrl") or "",
        },
        "status": value.get("status") or "pending",
    }
    if not normalized["title"].strip() or not normalized["sourceProduct"].strip():
        raise ValueError("标题与来源产品不能为空。")
    has_metrics = any(normalized["metrics"][key] is not None for key in METRIC_KEYS)
    if has_metrics and (not normalized["metrics"]["observedOn"] or not normalized["metrics"]["evidenceUrl"]):
        raise ValueError("填写表现数据时，必须提供采集日期和证据链接；未知数据请保留空值。")
    if normalized["status"] == "ready" and (
        not normalized["openingText"]
        or not normalized["visualNotes"]
        or not normalized["audioNotes"]
        or not normalized["whyItWorks"]
        or not normalized["suitableFor"]
        or not normalized["unsuitableFor"]
        or not normalized["needs"]
        or not normalized["videoReviewed"]
        or not normalized["audioReviewed"]
        or not has_metrics
    ):
        raise ValueError("标记已拆解前，请补全开头声画、有效原因与适用边界，至少一项需求和表现数据，并确认已核看、核听。")
    if normalized["status"] not in ("pending", "ready", "archived"):
        raise ValueError("开头状态无效。")
    return normalized


def hook_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(hook_text(item) for item in value)
    if isinstance(value, dict):
        return " ".join(hook_text(item) for item in value.values())
    return ""


async def load_hook(hook_id: str) -> dict:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT payload FROM hooks WHERE id = :id"), {"id": hook_id}
            )
        ).scalar_one_or_none()
    if not row:
        raise ApiError(404, "找不到这条开头资料。")
    return json.loads(row)


async def list_hooks(filters: dict | None = None) -> list[dict]:
    filters = filters or {}
    status = filters.get("status")
    clause = ""
    params = {}
    if status == "current":
        clause = "WHERE status <> 'archived'"
    elif status:
        clause = "WHERE status = :status"
        params["status"] = status
    async with session_factory() as session:
        payloads = (
            await session.execute(text(f"SELECT payload FROM hooks {clause} ORDER BY updated_at DESC, id DESC"), params)
        ).scalars().all()
    hooks = []
    for payload in payloads:
        try:
            hook = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if filters.get("query") and filters["query"].lower() not in hook_text(hook).lower():
            continue
        if filters.get("need") and not any(
            item.lower() == filters["need"].lower() for item in hook.get("needs") or []
        ):
            continue
        if filters.get("form") and not any(
            item.lower() == filters["form"].lower() for item in hook.get("forms") or []
        ):
            continue
        if filters.get("emotion") and not any(
            item.lower() == filters["emotion"].lower() for item in hook.get("emotions") or []
        ):
            continue
        hooks.append(hook)
    return hooks


async def _duplicate(source_url: str, except_id: str | None = None) -> None:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT id FROM hooks WHERE source_url = :url"), {"url": source_url}
            )
        ).scalar_one_or_none()
    if row and row != except_id:
        raise ApiError(409, "此来源链接已入库，请打开已有资料继续完善。", {"existingId": row})


async def save_hook(
    user: CurrentUser, value: dict, hook_id: str | None = None, expected_revision: int | None = None
) -> dict:
    try:
        normalized = normalize_hook_input(value)
    except ValueError as error:
        raise ApiError(400, str(error))
    existing = await load_hook(hook_id) if hook_id else None
    if existing and existing.get("revision") != expected_revision:
        raise ApiError(409, "开头资料已被其他成员更新，请保留输入并刷新后重试。")
    await _duplicate(normalized["sourceUrl"], hook_id)
    now = timestamp()
    hook = {
        **normalized,
        "id": existing["id"] if existing else _uid("hook"),
        "revision": (existing["revision"] + 1) if existing else 1,
        "createdBy": existing.get("createdBy") if existing else user.name,
        "updatedBy": user.name,
        "createdAt": existing.get("createdAt") if existing else now,
        "updatedAt": now,
    }
    async with session_factory() as session:
        try:
            if existing:
                result = await session.execute(
                    text(
                        """
                        UPDATE hooks
                        SET revision = :revision, status = :status, title = :title,
                            source_url = :source_url, payload = :payload, updated_at = :updated_at
                        WHERE id = :id AND revision = :expected
                        """
                    ),
                    {
                        "revision": hook["revision"],
                        "status": hook["status"],
                        "title": hook["title"],
                        "source_url": hook["sourceUrl"],
                        "payload": json.dumps(hook, ensure_ascii=False),
                        "updated_at": now,
                        "id": hook["id"],
                        "expected": expected_revision,
                    },
                )
                if not result.rowcount:
                    raise ApiError(409, "开头资料已被更新，本次未覆盖任何资料，请刷新后重试。")
            else:
                await session.execute(
                    text(
                        """
                        INSERT INTO hooks (id, revision, status, title, source_url, payload, created_at, updated_at)
                        VALUES (:id, :revision, :status, :title, :source_url, :payload, :created_at, :updated_at)
                        """
                    ),
                    {
                        "id": hook["id"],
                        "revision": hook["revision"],
                        "status": hook["status"],
                        "title": hook["title"],
                        "source_url": hook["sourceUrl"],
                        "payload": json.dumps(hook, ensure_ascii=False),
                        "created_at": hook["createdAt"],
                        "updated_at": hook["updatedAt"],
                    },
                )
            await session.commit()
        except Exception as error:
            await session.rollback()
            await _duplicate(normalized["sourceUrl"], hook_id)
            if isinstance(error, ApiError):
                raise
            raise
    touch_knowledge("hooks")
    return {"hook": hook}


async def attach_hook(user: CurrentUser, hook_id: str, task_id: str, expected_revision: int, reason: str) -> dict:
    hook = await load_hook(hook_id)
    if hook.get("status") == "archived":
        raise ApiError(409, "已归档开头不可加入新的产品任务。")
    task = await load_task(task_id)
    if not search_ready(task):
        raise ApiError(409, research_blocker(task))
    existing = next(
        (candidate for candidate in task.get("benchmarks") or [] if candidate.get("hookLibraryId") == hook_id),
        None,
    )
    if (
        existing
        and existing.get("hookRevision") == hook.get("revision")
        and existing.get("title") == hook.get("title")
        and existing.get("url") == hook.get("sourceUrl")
        and existing.get("reason") == reason
        and existing.get("role") == "hook"
        and existing.get("source") == "provided"
    ):
        return {"task": task}
    if int(task.get("revision") or 0) != int(expected_revision):
        raise ApiError(409, "产品任务已被其他成员更新，请刷新后重新关联。")
    if not existing and len(task.get("benchmarks") or []) >= 50:
        raise ApiError(400, "每个任务最多保存 50 条候选，请先整理现有候选。")
    candidate = {
        "id": existing["id"] if existing else _uid("candidate"),
        "title": hook["title"],
        "url": hook["sourceUrl"],
        "source": "provided",
        "reason": reason,
        "role": "hook",
        "hookLibraryId": hook_id,
        "hookRevision": hook["revision"],
    }
    raw = dict(task)
    if existing:
        raw["benchmarks"] = [candidate if item.get("id") == existing["id"] else item for item in raw["benchmarks"]]
    else:
        raw["benchmarks"] = [*(raw.get("benchmarks") or []), candidate]
    if existing and existing["id"] in (raw.get("approvedBenchmarkIds") or []):
        invalidate_task_approval(raw)
    if not raw.get("benchmarksApproved"):
        raw["stage"] = "benchmarks"
    await validate_hook_references(
        [candidate],
    )
    return await _persist(raw, int(expected_revision), "attach_hook", user)


async def seed_hooks() -> None:
    from app.core.config import settings

    path = Path(settings.hook_seed_path)
    if not path.exists():
        return
    try:
        source = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return
    version = source.get("version")
    hooks = source.get("hooks") or []
    if not version or not hooks:
        return
    async with session_factory() as session:
        seen = (
            await session.execute(text("SELECT key FROM app_meta WHERE key = :key"), {"key": version})
        ).first()
    if seen:
        return
    now = timestamp()
    for record in hooks:
        try:
            normalized = normalize_hook_input(record)
        except ValueError:
            continue
        if normalized["status"] != "pending" or any(
            normalized["metrics"][key] is not None for key in METRIC_KEYS
        ):
            continue
        hook = {
            **normalized,
            "id": record.get("id") or _uid("hook"),
            "revision": record.get("revision") or 1,
            "createdBy": record.get("createdBy") or "历史案例导入",
            "updatedBy": record.get("updatedBy") or record.get("createdBy") or "历史案例导入",
            "createdAt": record.get("createdAt") or now,
            "updatedAt": record.get("updatedAt") or record.get("createdAt") or now,
        }
        async with session_factory() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO hooks (id, revision, status, title, source_url, payload, created_at, updated_at)
                    VALUES (:id, :revision, :status, :title, :source_url, :payload, :created_at, :updated_at)
                    ON CONFLICT DO NOTHING
                    """
                ),
                {
                    "id": hook["id"],
                    "revision": hook["revision"],
                    "status": hook["status"],
                    "title": hook["title"],
                    "source_url": hook["sourceUrl"],
                    "payload": json.dumps(hook, ensure_ascii=False),
                    "created_at": hook["createdAt"],
                    "updated_at": hook["updatedAt"],
                },
            )
            await session.commit()
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO app_meta (key, value) VALUES (:key, :value)
                ON CONFLICT (key) DO NOTHING
                """
            ),
            {"key": version, "value": timestamp()},
        )
        await session.commit()