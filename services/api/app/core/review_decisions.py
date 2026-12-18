"""Human decisions at every AI step; a reason is mandatory for pass and reject."""

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge

TARGET_TYPES = ("task", "script", "hook", "memory", "creator", "step")
VERDICTS = ("pass", "reject")


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _row(row) -> dict:
    try:
        metadata = json.loads(row["metadata"] or "{}")
    except json.JSONDecodeError:
        metadata = {}
    return {
        "id": str(row["id"]),
        "targetType": row["target_type"],
        "targetId": row["target_id"],
        "stage": row["stage"],
        "verdict": row["verdict"],
        "reason": row["reason"],
        "actor": row["actor"] or "",
        "metadata": metadata if isinstance(metadata, dict) else {},
        "createdAt": row["created_at"],
    }


def _clean(target_type: str, target_id: str, stage: str, verdict: str, reason: str) -> tuple[str, str, str, str, str]:
    target_type = (target_type or "").strip()
    target_id = (target_id or "").strip()
    stage = (stage or "").strip()
    verdict = (verdict or "").strip()
    reason = (reason or "").strip()
    if target_type not in TARGET_TYPES:
        raise ApiError(400, "决定对象类型不正确。")
    if not target_id:
        raise ApiError(400, "缺少决定对象编号。")
    if verdict not in VERDICTS:
        raise ApiError(400, "决定只能是 pass 或 reject。")
    if not reason:
        raise ApiError(400, "通过或否决都必须填写理由。")
    if len(reason) > 4000:
        raise ApiError(400, "理由过长，请精简后重试。")
    return target_type, target_id[:200], stage[:80], verdict, reason


async def insert_decision(
    actor: str,
    target_type: str,
    target_id: str,
    stage: str,
    verdict: str,
    reason: str,
    metadata: dict | None = None,
) -> dict:
    target_type, target_id, stage, verdict, reason = _clean(
        target_type, target_id, stage, verdict, reason
    )
    decision_id = f"decision_{uuid.uuid4()}"
    now = timestamp()
    metadata_json = json.dumps(metadata or {}, ensure_ascii=False)
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO review_decisions (
                    id, target_type, target_id, stage, verdict, reason, actor, metadata, created_at
                ) VALUES (
                    :id, :target_type, :target_id, :stage, :verdict, :reason, :actor, :metadata, :now
                )
                """
            ),
            {
                "id": decision_id,
                "target_type": target_type,
                "target_id": target_id,
                "stage": stage,
                "verdict": verdict,
                "reason": reason,
                "actor": actor or "",
                "metadata": metadata_json,
                "now": now,
            },
        )
        row = (
            await session.execute(
                text("SELECT * FROM review_decisions WHERE id = :id"), {"id": decision_id}
            )
        ).mappings().one()
        await session.commit()
    touch_knowledge("review_decisions")
    return {"decision": _row(row)}


async def create_review_decision(user: CurrentUser, payload: dict) -> dict:
    return await insert_decision(
        user.name,
        str(payload.get("targetType") or ""),
        str(payload.get("targetId") or ""),
        str(payload.get("stage") or ""),
        str(payload.get("verdict") or ""),
        str(payload.get("reason") or ""),
        payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {},
    )


async def list_review_decisions(
    target_type: str | None = None,
    target_id: str | None = None,
    limit: int = 20,
) -> dict:
    if target_type and target_type not in TARGET_TYPES:
        raise ApiError(400, "决定对象类型不正确。")
    limit = max(1, min(100, int(limit or 20)))
    where = []
    params: dict = {"limit": limit}
    if target_type:
        where.append("target_type = :target_type")
        params["target_type"] = target_type
    if target_id:
        where.append("target_id = :target_id")
        params["target_id"] = target_id
    clause = "WHERE " + " AND ".join(where) if where else ""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT * FROM review_decisions {clause}
                    ORDER BY created_at DESC, id DESC
                    LIMIT :limit
                    """
                ),
                params,
            )
        ).mappings().all()
    return {"decisions": [_row(row) for row in rows]}


async def recent_rejections(limit: int = 8, target_id: str | None = None) -> list[dict]:
    limit = max(1, min(30, int(limit or 8)))
    params: dict = {"limit": limit}
    clause = "WHERE verdict = 'reject' AND trim(reason) <> ''"
    if target_id:
        clause += " AND target_id = :target_id"
        params["target_id"] = target_id
    try:
        async with session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT stage, target_type, target_id, reason, created_at
                        FROM review_decisions {clause}
                        ORDER BY created_at DESC, id DESC
                        LIMIT :limit
                        """
                    ),
                    params,
                )
            ).mappings().all()
    except Exception:  # noqa: BLE001 - pre-migration installs simply have no decisions yet
        return []
    return [
        {
            "stage": row["stage"],
            "targetType": row["target_type"],
            "targetId": row["target_id"],
            "reason": row["reason"],
            "createdAt": row["created_at"],
        }
        for row in rows
    ]
