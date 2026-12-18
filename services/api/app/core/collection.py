import json
import time
import uuid

from sqlalchemy import text

from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.product_gate import has_recorded_benchmark_selection
from app.core.product_rules import (
    REQUIRED_CANDIDATES,
    pipeline_plan,
    prepare_collected_task,
    validate_selling_media,
)
from app.core.product_tasks import block_is_stale, list_tasks, load_task, update_task
from app.core.scripts.actions import timestamp

COLLECTION_ACTOR = CurrentUser(id="web-collection", email="", name="采集程序", roles=[])
LEASE_MS = 600_000
ALLOWED_SAVE_ACTIONS = {"research_buyin", "research_selling_basis", "research_douyin", "research_progress", "creator"}


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4()}"


def _now_ms() -> int:
    return int(time.time() * 1000)


async def _state(key: str) -> tuple[dict, str]:
    async with session_factory() as session:
        raw = (
            await session.execute(text("SELECT value FROM app_meta WHERE key = :key"), {"key": key})
        ).scalar_one_or_none()
    if not raw:
        return {}, ""
    try:
        return json.loads(raw), raw
    except json.JSONDecodeError:
        return {}, raw


def capabilities() -> dict:
    return {
        "atomicCollectionVersion": 1,
        "mediaSupplementVersion": 1,
        "requiredCandidates": REQUIRED_CANDIDATES,
        "employeeSelection": True,
    }


async def next_queue() -> dict:
    pending: list[dict] = []
    active: list[dict] = []
    blocked: list[dict] = []
    ready: list[dict] = []
    now_ms = _now_ms()
    for task in await list_tasks():
        if not (task.get("productName") or "").strip():
            continue
        state, _ = await _state(f"collection:{task['id']}")
        latest = {judgment.get("benchmarkId"): judgment for judgment in task.get("benchmarkJudgments") or []}
        imported_at = (task.get("importedBenchmarks") or {}).get("importedAt")
        rejected = [
            judgment
            for judgment in latest.values()
            if judgment.get("verdict") == "rejected"
            and (judgment.get("candidate") or {}).get("source") != "buyin"
            and not (task.get("replacementLinks") or {}).get(judgment.get("benchmarkId"))
            and not (
                len(task.get("scriptIds") or [])
                >= int(task.get("scriptCount") or 0) * len(task.get("creators") or [])
                and judgment.get("at") == imported_at
            )
        ]
        item = {**task, **pipeline_plan(task), "rejected": rejected}
        if state.get("token") and float(state.get("until") or 0) > now_ms:
            active.append(item)
        elif state.get("blocked") and not block_is_stale(state, now_ms):
            blocked.append({**item, "message": state.get("message")})
        elif task.get("scriptIds") and not rejected:
            continue
        elif has_recorded_benchmark_selection(task) and not rejected:
            ready.append(item)
        else:
            pending.append(item)
    return {"pending": pending, "active": active, "blocked": blocked, "readyForWriting": ready}


async def claim(task_id: str) -> dict:
    key = f"collection:{task_id}"
    await load_task(task_id)
    state, raw = await _state(key)
    now_ms = _now_ms()
    if state.get("blocked") and not block_is_stale(state, now_ms):
        raise ApiError(409, "当前阻断原因未改变，不重复领取。")
    if state.get("token") and float(state.get("until") or 0) > now_ms:
        raise ApiError(409, "当前产品正在处理")
    lease = {"token": _uid("collect"), "until": _now_ms() + LEASE_MS}
    async with session_factory() as session:
        saved = (
            await session.execute(
                text(
                    """
                    INSERT INTO app_meta (key, value) VALUES (:key, :value)
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                    WHERE app_meta.value = :old
                    RETURNING value
                    """
                ),
                {"key": key, "value": json.dumps(lease), "old": raw},
            )
        ).scalar_one_or_none()
        await session.commit()
    if not saved:
        raise ApiError(409, "产品领取状态已改变")
    return {**lease, "task": await load_task(task_id)}


async def save(task_id: str, token: str, update: dict) -> dict:
    key = f"collection:{task_id}"
    state, raw = await _state(key)
    if not token or state.get("token") != token or float(state.get("until") or 0) < _now_ms():
        raise ApiError(409, "领取令牌已失效")
    action = (update or {}).get("action")
    if action not in ALLOWED_SAVE_ACTIONS:
        raise ApiError(403, "采集程序不能代替员工选择或定稿")
    saved = await update_task(COLLECTION_ACTOR, task_id, update, channel="mcp")
    progress_payload = (update or {}).get("payload") if action == "research_progress" else None
    is_blocked = isinstance(progress_payload, dict) and progress_payload.get("state") == "blocked"
    is_terminal = action in ("research_buyin", "research_selling_basis", "research_douyin")
    async with session_factory() as session:
        if is_terminal:
            await session.execute(
                text("DELETE FROM app_meta WHERE key = :key AND value = :old"),
                {"key": key, "old": raw},
            )
        elif is_blocked:
            now_ms = _now_ms()
            blocked_value = {
                "blocked": True,
                "message": str(progress_payload.get("message") or ""),
                "token": token,
                "until": 0,
                "releasedAt": timestamp(),
                "releasedAtMs": now_ms,
            }
            await session.execute(
                text("UPDATE app_meta SET value = :value WHERE key = :key AND value = :old"),
                {"value": json.dumps(blocked_value, ensure_ascii=False), "key": key, "old": raw},
            )
        else:
            await session.execute(
                text("UPDATE app_meta SET value = :value WHERE key = :key AND value = :old"),
                {
                    "value": json.dumps({**state, "until": _now_ms() + LEASE_MS}),
                    "key": key,
                    "old": raw,
                },
            )
        await session.commit()
    return saved


async def release(task_id: str, token: str, blocked: bool, message: str | None) -> dict:
    key = f"collection:{task_id}"
    state, raw = await _state(key)
    now_ms = _now_ms()
    if not token or state.get("token") != token:
        raise ApiError(409, "领取令牌已失效")
    if not state.get("blocked") and float(state.get("until") or 0) < now_ms:
        raise ApiError(409, "领取令牌已失效")
    if blocked:
        value = {
            "blocked": True,
            "message": message or "",
            "token": token,
            "until": 0,
            "releasedAt": timestamp(),
            "releasedAtMs": now_ms,
        }
    else:
        value = {"blocked": False, "releasedAt": timestamp(), "releasedAtMs": now_ms}
    async with session_factory() as session:
        result = await session.execute(
            text("UPDATE app_meta SET value = :value WHERE key = :key AND value = :old"),
            {"value": json.dumps(value, ensure_ascii=False), "key": key, "old": raw},
        )
        if result.rowcount == 0:
            raise ApiError(409, "领取状态已变化，请刷新后再释放。")
        await session.commit()
    return {"released": True, "task": await load_task(task_id)}


async def commit_collection(task_id: str, expected_revision: int, basis: dict, search: dict) -> dict:
    key = f"collection:{task_id}"
    task = await load_task(task_id)
    current = task.get("pipeline") or {}
    if current.get("searchBasis") == basis and current.get("douyin") == search:
        return {"task": task}
    if int(task.get("revision") or 0) != int(expected_revision):
        raise ApiError(409, "原工单有新修改，需重新读取")
    try:
        updated = prepare_collected_task(task, basis, search)
    except ValueError as error:
        raise ApiError(400, str(error))
    now = timestamp()
    updated["revision"] = int(task["revision"]) + 1
    updated["updatedAt"] = now
    updated.setdefault("events", []).append({"action": "research_douyin", "actor": "独立采集程序", "at": now})
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE product_tasks SET payload = :payload, revision = :revision, updated_at = :now
                WHERE id = :id AND revision = :expected
                  AND NOT EXISTS (
                      SELECT 1 FROM app_meta
                      WHERE key = :key AND value::jsonb ->> 'token' IS NOT NULL
                        AND (value::jsonb ->> 'until')::bigint > :now_ms
                  )
                """
            ),
            {
                "payload": json.dumps(updated, ensure_ascii=False),
                "revision": updated["revision"],
                "now": now,
                "id": task_id,
                "expected": int(expected_revision),
                "key": key,
                "now_ms": _now_ms(),
            },
        )
        if result.rowcount:
            await session.execute(
                text(
                    """
                    DELETE FROM app_meta WHERE key = :key
                      AND value::jsonb ->> 'blocked' = 'true'
                    """
                ),
                {"key": key},
            )
        await session.commit()
    if not result.rowcount:
        raise ApiError(409, "工单版本或采集领取状态已变化")
    from app.core.knowledge_sync import touch as touch_knowledge
    touch_knowledge("product_tasks")
    return {"task": await load_task(task_id)}


async def supplement_media(
    task_id: str, expected_revision: int, selling_revision: int, media: dict, resolved_block_message: str | None = None
) -> dict:
    key = f"collection:{task_id}"
    task = await load_task(task_id)
    pipeline = task.get("pipeline") or {}
    if not pipeline.get("searchBasis") or pipeline.get("sellingRevision") != selling_revision or pipeline.get("buyin"):
        raise ApiError(409, "卖点批次有变，请读取原工单。")
    try:
        validate_selling_media(media, pipeline["searchBasis"], task.get("productUrl", ""))
    except ValueError as error:
        raise ApiError(400, str(error))
    if pipeline.get("media") == media:
        return {"task": task}
    if int(task.get("revision") or 0) != int(expected_revision):
        raise ApiError(409, "原工单已有新修改，请刷新。")
    now = timestamp()
    updated = {
        **task,
        "pipeline": {**pipeline, "media": media},
        "revision": int(task["revision"]) + 1,
        "updatedAt": now,
        "events": [*(task.get("events") or []), {"action": "supplement_media", "actor": "采集程序", "at": now}],
    }
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE product_tasks SET payload = :payload, revision = :revision, updated_at = :now
                WHERE id = :id AND revision = :expected
                  AND NOT EXISTS (
                      SELECT 1 FROM app_meta
                      WHERE key = :key AND value::jsonb ->> 'token' IS NOT NULL
                        AND (value::jsonb ->> 'until')::bigint > :now_ms
                  )
                """
            ),
            {
                "payload": json.dumps(updated, ensure_ascii=False),
                "revision": updated["revision"],
                "now": now,
                "id": task_id,
                "expected": int(expected_revision),
                "key": key,
                "now_ms": _now_ms(),
            },
        )
        if result.rowcount and resolved_block_message:
            await session.execute(
                text(
                    """
                    DELETE FROM app_meta WHERE key = :key
                      AND value::jsonb ->> 'blocked' = 'true'
                      AND value::jsonb ->> 'message' = :message
                    """
                ),
                {"key": key, "message": resolved_block_message},
            )
        await session.commit()
    if not result.rowcount:
        raise ApiError(409, "工单版本或采集领取状态已变化。")
    from app.core.knowledge_sync import touch as touch_knowledge
    touch_knowledge("product_tasks")
    return {"task": await load_task(task_id)}