import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core import creator_styles
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge

STATUSES = ("active", "archived")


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
        "name": row["name"],
        "status": row["status"],
        "revision": int(row["revision"]),
        "summary": payload.get("summary", ""),
        "style": payload.get("style", ""),
        "videoUrls": payload.get("videoUrls", []),
        "tags": payload.get("tags", []),
        "styleTags": creator_styles.active_tags(payload),
        "styleSuggestions": payload.get("styleSuggestions") or [],
        "category": payload.get("category", ""),
        "platform": payload.get("platform", ""),
        "profileUrl": payload.get("profileUrl", ""),
        "followers": payload.get("followers"),
        "notes": payload.get("notes", ""),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def _clean(data: dict) -> dict:
    name = str(data.get("name") or "").strip()
    if not name or len(name) > 80:
        raise ApiError(400, "达人名称需要在 1–80 字之间。")
    video_urls = [str(item).strip() for item in data.get("videoUrls") or [] if str(item).strip()]
    if len(video_urls) > 20 or any(len(item) > 2000 for item in video_urls):
        raise ApiError(400, "代表视频最多 20 条，单条不超过 2000 字。")
    tags = [str(item).strip() for item in data.get("tags") or [] if str(item).strip()]
    if len(tags) > 20:
        raise ApiError(400, "标签最多 20 个。")
    followers = data.get("followers")
    if followers in (None, ""):
        followers = None
    else:
        if isinstance(followers, bool):
            raise ApiError(400, "粉丝数须为整数。")
        try:
            followers = int(followers)
        except (TypeError, ValueError):
            raise ApiError(400, "粉丝数须为整数。")
        if followers < 0:
            raise ApiError(400, "粉丝数须为非负整数。")
    return {
        "name": name,
        "status": data.get("status") if data.get("status") in STATUSES else "active",
        "summary": str(data.get("summary") or "").strip()[:4000],
        "style": str(data.get("style") or "").strip()[:2000],
        "videoUrls": video_urls,
        "tags": tags,
        "category": str(data.get("category") or "").strip()[:80],
        "platform": str(data.get("platform") or "").strip()[:40],
        "profileUrl": str(data.get("profileUrl") or "").strip()[:2000],
        "followers": followers,
        "notes": str(data.get("notes") or "").strip()[:4000],
    }


def _dump(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False)


async def list_creators(status: str = "active", query: str = "", category: str = "") -> dict:
    if status not in ("active", "archived", "all"):
        raise ApiError(400, "达人状态不正确。")
    where = []
    params: dict = {}
    if status != "all":
        where.append("status = :status")
        params["status"] = status
    if query.strip():
        escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(
            "(name ILIKE :query ESCAPE '\\' OR COALESCE(payload::jsonb->>'summary', '') ILIKE :query ESCAPE '\\'"
            " OR COALESCE(payload::jsonb->>'style', '') ILIKE :query ESCAPE '\\'"
            " OR COALESCE(payload::jsonb->>'notes', '') ILIKE :query ESCAPE '\\'"
            " OR COALESCE(payload::jsonb->>'category', '') ILIKE :query ESCAPE '\\')"
        )
        params["query"] = f"%{escaped}%"
    clause = "WHERE " + " AND ".join(where) if where else ""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(f"SELECT * FROM creators {clause} ORDER BY updated_at DESC, id"),
                params,
            )
        ).mappings().all()
        totals = (
            await session.execute(text("SELECT status, count(*) FROM creators GROUP BY status"))
        ).all()
    items = [_row(row) for row in rows]
    if category.strip():
        items = [item for item in items if item["category"] == category.strip()]
    counts = {"active": 0, "archived": 0}
    for key, count in totals:
        counts[str(key)] = int(count)
    return {"creators": items, "counts": counts}


async def create_creator(user: CurrentUser, data: dict) -> dict:
    clean = _clean(data)
    now = timestamp()
    creator_id = f"creator_{uuid.uuid4()}"
    async with session_factory() as session:
        try:
            await session.execute(
                text(
                    """
                    INSERT INTO creators (id, name, status, revision, payload, created_at, updated_at)
                    VALUES (:id, :name, :status, 1, :payload, :now, :now)
                    """
                ),
                {
                    "id": creator_id,
                    "name": clean["name"],
                    "status": clean["status"],
                    "payload": _dump({**creator_styles.merged_profile({}, clean, data), "authorName": user.name}),
                    "now": now,
                },
            )
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = (
                await session.execute(
                    text("SELECT id FROM creators WHERE name = :name"), {"name": clean["name"]}
                )
            ).scalar_one_or_none()
            raise ApiError(409, "达人库里已有同名达人。", {"existingId": existing} if existing else {})
        row = (
            await session.execute(text("SELECT * FROM creators WHERE id = :id"), {"id": creator_id})
        ).mappings().one()
    touch_knowledge("creators")
    return {"creator": _row(row)}


async def update_creator(user: CurrentUser, creator_id: str, data: dict, expected_revision: int) -> dict:
    async with session_factory() as session:
        row = (
            await session.execute(text("SELECT * FROM creators WHERE id = :id"), {"id": creator_id})
        ).mappings().first()
        if not row:
            raise ApiError(404, "达人不存在。")
        if int(row["revision"]) != expected_revision:
            raise ApiError(409, "这位达人已更新，请同步后重试。")
        merged = {**_row(row), **{k: v for k, v in data.items() if not (k == "status" and v is None)}}
        clean = _clean(merged)
        now = timestamp()
        try:
            result = await session.execute(
                text(
                    """
                    UPDATE creators
                    SET name = :name, status = :status, payload = :payload,
                        revision = revision + 1, updated_at = :now
                    WHERE id = :id AND revision = :revision
                    """
                ),
                {
                    "id": creator_id,
                    "name": clean["name"],
                    "status": clean["status"],
                    "payload": _dump({**creator_styles.merged_profile(_payload(row), clean, data), "authorName": user.name}),
                    "revision": expected_revision,
                    "now": now,
                },
            )
        except IntegrityError:
            await session.rollback()
            raise ApiError(409, "达人库里已有同名达人。")
        if not result.rowcount:
            await session.rollback()
            raise ApiError(409, "这位达人已更新，请同步后重试。")
        await session.commit()
        updated = (
            await session.execute(text("SELECT * FROM creators WHERE id = :id"), {"id": creator_id})
        ).mappings().one()
    touch_knowledge("creators")
    return {"creator": _row(updated)}


async def creators_by_names(names: list[str]) -> list[dict]:
    if not names:
        return []
    rows = []
    async with session_factory() as session:
        for name in names:
            row = (
                await session.execute(
                    text("SELECT * FROM creators WHERE name = :name AND status = 'active'"),
                    {"name": name},
                )
            ).mappings().first()
            if row:
                rows.append(_row(row))
    return rows


async def style_profile(creator_id, expected):
    async with session_factory() as session:
        row = (await session.execute(text("SELECT * FROM creators WHERE id=:id"),
                                     {"id":creator_id})).mappings().first()
    if not row:
        raise ApiError(404, "达人不存在。")
    if row["revision"] != expected:
        raise ApiError(409, "达人资料已更新，请刷新后重试。")
    if row["status"] != "active":
        raise ApiError(409, "请先恢复该达人，再维护可用风格标签。")
    return _payload(row)


async def save_styles(user, creator_id, expected, *, tags=None, suggestions=None):
    async with session_factory.begin() as session:
        row = (await session.execute(text("SELECT * FROM creators WHERE id=:id FOR UPDATE"),
                                     {"id":creator_id})).mappings().first()
        if not row:
            raise ApiError(404, "达人不存在。")
        if row["status"] != "active" or row["revision"] != expected:
            raise ApiError(409, "达人资料已更新或归档，请刷新后重试。")
        profile = _payload(row)
        changes = (creator_styles.apply_tags(profile,tags) if tags is not None
                   else {"styleSuggestions":suggestions})
        if all(profile.get(k)==v for k,v in changes.items()):
            return {"creator":_row(row)}
        profile.update(changes, authorName=user.name)
        updated = (await session.execute(text("""
            UPDATE creators SET payload=:payload,revision=revision+1,updated_at=:now
            WHERE id=:id AND revision=:expected RETURNING *
        """), {"payload":_dump(profile), "now":timestamp(), "id":creator_id, "expected":expected})).mappings().one()
    touch_knowledge("creators")
    return {"creator":_row(updated)}
