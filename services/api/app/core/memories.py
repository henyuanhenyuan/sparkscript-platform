import uuid
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge

SCOPES = ("global", "product", "creator")
STATUSES = ("active", "archived")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _row(row) -> dict:
    return {
        "id": str(row["id"]),
        "scope": row["scope"],
        "scopeValue": row["scope_value"],
        "title": row["title"],
        "content": row["content"],
        "status": row["status"],
        "revision": int(row["revision"]),
        "authorName": row["author_name"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _clean(scope: str, scope_value: str, title: str, content: str) -> tuple[str, str, str, str]:
    scope = scope.strip()
    scope_value = scope_value.strip()
    title = title.strip()
    content = content.strip()
    if scope not in SCOPES:
        raise ApiError(400, "记忆范围不正确。")
    if scope == "global":
        scope_value = ""
    elif not scope_value:
        raise ApiError(400, "请填写记忆适用的产品名或达人名。")
    if not title or not content:
        raise ApiError(400, "请填写记忆标题和内容。")
    return scope, scope_value, title, content


async def list_memories(scope: str | None = None, status: str = "active", query: str = "") -> dict:
    if scope and scope not in SCOPES:
        raise ApiError(400, "记忆范围不正确。")
    if status not in ("active", "archived", "all"):
        raise ApiError(400, "记忆状态不正确。")
    where = []
    params: dict = {}
    if scope:
        where.append("scope = :scope")
        params["scope"] = scope
    if status != "all":
        where.append("status = :status")
        params["status"] = status
    if query.strip():
        escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(title ILIKE :query ESCAPE '\\' OR content ILIKE :query ESCAPE '\\' OR scope_value ILIKE :query ESCAPE '\\')")
        params["query"] = f"%{escaped}%"
    clause = "WHERE " + " AND ".join(where) if where else ""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT * FROM memories {clause}
                    ORDER BY CASE scope WHEN 'global' THEN 0 WHEN 'product' THEN 1 ELSE 2 END,
                             updated_at DESC, id
                    """
                ),
                params,
            )
        ).mappings().all()
        totals = (
            await session.execute(text("SELECT scope, count(*) FROM memories WHERE status = 'active' GROUP BY scope"))
        ).all()
    counts = {key: 0 for key in SCOPES}
    for key, count in totals:
        counts[str(key)] = int(count)
    return {"memories": [_row(row) for row in rows], "counts": counts}


async def create_memory(user: CurrentUser, scope: str, scope_value: str, title: str, content: str) -> dict:
    scope, scope_value, title, content = _clean(scope, scope_value, title, content)
    now = timestamp()
    memory_id = f"mem_{uuid.uuid4()}"
    async with session_factory() as session:
        try:
            await session.execute(
                text(
                    """
                    INSERT INTO memories (id, scope, scope_value, title, content, status, revision, author_name, created_at, updated_at)
                    VALUES (:id, :scope, :scope_value, :title, :content, 'active', 1, :author, :now, :now)
                    """
                ),
                {"id": memory_id, "scope": scope, "scope_value": scope_value, "title": title, "content": content, "author": user.name, "now": now},
            )
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = (
                await session.execute(
                    text("SELECT id FROM memories WHERE scope = :scope AND scope_value = :scope_value AND title = :title"),
                    {"scope": scope, "scope_value": scope_value, "title": title},
                )
            ).scalar_one_or_none()
            raise ApiError(409, "同一范围内已有同名记忆。", {"existingId": existing} if existing else {})
        row = (
            await session.execute(text("SELECT * FROM memories WHERE id = :id"), {"id": memory_id})
        ).mappings().one()
    touch_knowledge("memories")
    return {"memory": _row(row)}


async def update_memory(
    user: CurrentUser,
    memory_id: str,
    title: str,
    content: str,
    status: str,
    expected_revision: int,
) -> dict:
    if status not in STATUSES:
        raise ApiError(400, "记忆状态不正确。")
    async with session_factory() as session:
        row = (
            await session.execute(text("SELECT * FROM memories WHERE id = :id"), {"id": memory_id})
        ).mappings().first()
        if not row:
            raise ApiError(404, "记忆不存在。")
        if int(row["revision"]) != expected_revision:
            raise ApiError(409, "这条记忆已更新，请同步后重试。")
        _, _, title, content = _clean(row["scope"], row["scope_value"], title, content)
        now = timestamp()
        try:
            updated = (await session.execute(
                text("""
                    UPDATE memories
                    SET title = :title, content = :content, status = :status,
                        revision = revision + 1, updated_at = :now
                    WHERE id = :id AND revision = :revision
                    RETURNING *
                """),
                {
                    "id": memory_id,
                    "title": title,
                    "content": content,
                    "status": status,
                    "revision": expected_revision,
                    "now": now,
                },
            )).mappings().one_or_none()
        except IntegrityError as exc:
            await session.rollback()
            raise ApiError(409, "同一范围内已有同名记忆。") from exc
        if updated is None:
            raise ApiError(409, "这条记忆已更新，请同步后重试。")
        await session.commit()
    touch_knowledge("memories")
    return {"memory": _row(updated)}


async def memories_for_script(product: str, creator: str, *, specific_limit: int | None = None) -> list[dict]:
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, scope, scope_value, title, content, revision FROM memories
                    WHERE status = 'active'
                      AND (
                        (scope = 'global' AND NOT :specific_only)
                        OR (scope = 'product' AND scope_value = :product)
                        OR (scope = 'creator' AND scope_value = :creator)
                      )
                    ORDER BY CASE WHEN :specific_only THEN updated_at END DESC, scope, created_at, id
                    LIMIT :limit
                    """
                ),
                {"product": product, "creator": creator, "specific_only": specific_limit is not None,
                 "limit": specific_limit},
            )
        ).mappings().all()
    return [
        {"id": str(row["id"]), "scope": row["scope"], "scopeValue": row["scope_value"], "title": row["title"],
         "content": row["content"], **({"revision": row["revision"]} if specific_limit is not None else {})}
        for row in rows
    ]
