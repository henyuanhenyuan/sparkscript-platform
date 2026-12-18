import json
import uuid
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge

KINDS = ("video", "phrase")
STATUSES = ("active", "archived")
EXPIRE_DAYS = 183
URL_PREFIXES = ("http://", "https://")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _payload(row) -> dict:
    try:
        return json.loads(row["payload"] or "{}")
    except json.JSONDecodeError:
        return {}


def _row(row) -> dict:
    payload = _payload(row)
    return {
        "id": str(row["id"]),
        "kind": row["kind"],
        "status": row["status"],
        "revision": int(row["revision"]),
        "sourceUrl": row["source_url"],
        "publishedOn": row["published_on"],
        "title": payload.get("title", ""),
        "category": payload.get("category", ""),
        "sellingPoints": payload.get("sellingPoints", []),
        "transcript": payload.get("transcript", ""),
        "notes": payload.get("notes", ""),
        "structure": payload.get("structure", []),
        "shoppingCart": payload.get("shoppingCart", False),
        "creator": payload.get("creator", ""),
        "followers": payload.get("followers"),
        "openingBorrowable": payload.get("openingBorrowable", False),
        "productBorrowable": payload.get("productBorrowable", False),
        "goldenQuote": payload.get("goldenQuote", ""),
        "applicableCategories": payload.get("applicableCategories", []),
        "archivedAt": payload.get("archivedAt", ""),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _valid_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _clean(data: dict, kind: str) -> dict:
    title = str(data.get("title") or "").strip()
    if not title or len(title) > 160:
        raise ApiError(400, "标题需要在 1–160 字之间。")
    source_url = str(data.get("sourceUrl") or "").strip()
    if kind == "video":
        if not source_url.startswith(URL_PREFIXES) or not urlparse(source_url).hostname:
            raise ApiError(400, "对标视频需要 http(s) 链接。")
    if not source_url.startswith(URL_PREFIXES):
        source_url = ""
    published_on = str(data.get("publishedOn") or "").strip()
    if published_on and not _valid_date(published_on):
        raise ApiError(400, "发布日期须为 YYYY-MM-DD。")
    if kind == "video" and not published_on:
        raise ApiError(400, "对标视频需要填写发布日期。")
    selling_points = [str(item).strip() for item in data.get("sellingPoints") or [] if str(item).strip()]
    if len(selling_points) > 10:
        raise ApiError(400, "卖点最多 10 条。")
    structure = data.get("structure") or []
    if not isinstance(structure, list) or len(structure) > 30:
        raise ApiError(400, "结构最多 30 段。")
    followers = data.get("followers")
    if followers in (None, ""):
        followers = None
    else:
        try:
            followers = int(followers)
        except (TypeError, ValueError):
            raise ApiError(400, "粉丝数须为整数。")
        if followers < 0:
            raise ApiError(400, "粉丝数须为非负整数。")
    return {
        "title": title,
        "sourceUrl": source_url,
        "publishedOn": published_on,
        "category": str(data.get("category") or "").strip()[:80],
        "sellingPoints": selling_points,
        "transcript": str(data.get("transcript") or "").strip()[:20000],
        "notes": str(data.get("notes") or "").strip()[:4000],
        "structure": structure,
        "shoppingCart": bool(data.get("shoppingCart")),
        "creator": str(data.get("creator") or "").strip()[:80],
        "followers": followers,
        "openingBorrowable": bool(data.get("openingBorrowable")),
        "productBorrowable": bool(data.get("productBorrowable")),
        "goldenQuote": str(data.get("goldenQuote") or "").strip()[:4000],
        "applicableCategories": [
            str(item).strip()[:80]
            for item in data.get("applicableCategories") or []
            if str(item).strip()
        ][:10],
    }


def _dump(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False)


async def archive_stale() -> int:
    cutoff = (date.today() - timedelta(days=EXPIRE_DAYS)).isoformat()
    now = timestamp()
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE collections
                SET status = 'archived', revision = revision + 1, updated_at = :now
                WHERE kind = 'video' AND status = 'active'
                  AND published_on <> '' AND published_on < :cutoff
                """
            ),
            {"now": now, "cutoff": cutoff},
        )
        await session.commit()
    count = result.rowcount or 0
    if count:
        touch_knowledge("collections")
    return count


async def list_collections(kind: str | None = None, status: str = "active", query: str = "", category: str = "") -> dict:
    if kind and kind not in KINDS:
        raise ApiError(400, "收集库类型不正确。")
    if status not in ("active", "archived", "all"):
        raise ApiError(400, "收集库状态不正确。")
    await archive_stale()
    where = []
    params: dict = {}
    if kind:
        where.append("kind = :kind")
        params["kind"] = kind
    if status != "all":
        where.append("status = :status")
        params["status"] = status
    if query.strip():
        escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(source_url ILIKE :query ESCAPE '\\' OR payload ILIKE :query ESCAPE '\\')")
        params["query"] = f"%{escaped}%"
    clause = "WHERE " + " AND ".join(where) if where else ""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(f"SELECT * FROM collections {clause} ORDER BY published_on DESC, updated_at DESC, id"),
                params,
            )
        ).mappings().all()
        totals = (
            await session.execute(text("SELECT kind, count(*) FROM collections WHERE status = 'active' GROUP BY kind"))
        ).all()
    items = [_row(row) for row in rows]
    if category.strip():
        items = [item for item in items if item["category"] == category.strip()]
    counts = {key: 0 for key in KINDS}
    for key, count in totals:
        counts[str(key)] = int(count)
    return {"collections": items, "counts": counts}


async def create_collection(user: CurrentUser, kind: str, data: dict) -> dict:
    if kind not in KINDS:
        raise ApiError(400, "收集库类型不正确。")
    clean = _clean(data, kind)
    now = timestamp()
    collection_id = f"collect_{uuid.uuid4()}"
    async with session_factory() as session:
        try:
            await session.execute(
                text(
                    """
                    INSERT INTO collections (id, kind, status, source_url, published_on, revision, payload, created_at, updated_at)
                    VALUES (:id, :kind, 'active', :source_url, :published_on, 1, :payload, :now, :now)
                    """
                ),
                {
                    "id": collection_id,
                    "kind": kind,
                    "source_url": clean["sourceUrl"],
                    "published_on": clean["publishedOn"],
                    "payload": _dump({**clean, "authorName": user.name}),
                    "now": now,
                },
            )
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = (
                await session.execute(
                    text("SELECT id FROM collections WHERE kind = 'video' AND source_url = :url"),
                    {"url": clean["sourceUrl"]},
                )
            ).scalar_one_or_none()
            raise ApiError(409, "收集库里已有这条视频。", {"existingId": existing} if existing else {})
        row = (
            await session.execute(text("SELECT * FROM collections WHERE id = :id"), {"id": collection_id})
        ).mappings().one()
    touch_knowledge("collections")
    return {"collection": _row(row)}


async def update_collection(user: CurrentUser, collection_id: str, data: dict, expected_revision: int) -> dict:
    async with session_factory() as session:
        row = (
            await session.execute(text("SELECT * FROM collections WHERE id = :id"), {"id": collection_id})
        ).mappings().first()
        if not row:
            raise ApiError(404, "收集库条目不存在。")
        if int(row["revision"]) != expected_revision:
            raise ApiError(409, "这条收集库条目已更新，请同步后重试。")
        merged = {**_row(row), **data}
        clean = _clean(merged, row["kind"])
        status = data.get("status") if data.get("status") in STATUSES else row["status"]
        now = timestamp()
        try:
            result = await session.execute(
                text(
                    """
                    UPDATE collections
                    SET status = :status, source_url = :source_url, published_on = :published_on,
                        payload = :payload, revision = revision + 1, updated_at = :now
                    WHERE id = :id AND revision = :revision
                    """
                ),
                {
                    "id": collection_id,
                    "status": status,
                    "source_url": clean["sourceUrl"],
                    "published_on": clean["publishedOn"],
                    "payload": _dump({**clean, "authorName": user.name}),
                    "revision": expected_revision,
                    "now": now,
                },
            )
        except IntegrityError:
            await session.rollback()
            raise ApiError(409, "收集库里已有这条视频。")
        if not result.rowcount:
            await session.rollback()
            raise ApiError(409, "这条收集库条目已更新，请同步后重试。")
        await session.commit()
        updated = (
            await session.execute(text("SELECT * FROM collections WHERE id = :id"), {"id": collection_id})
        ).mappings().one()
    touch_knowledge("collections")
    return {"collection": _row(updated)}


async def active_collections() -> list[dict]:
    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT * FROM collections WHERE status = 'active' ORDER BY published_on DESC, id")
            )
        ).mappings().all()
    return [_row(row) for row in rows]
