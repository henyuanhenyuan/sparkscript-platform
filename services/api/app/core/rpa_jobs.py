"""RPA 采集任务请求。

网页上的「开始」按钮只负责登记请求：影刀先领取；超过宽限期仍无人领取时，
本机内置 RPA（services/rpa/agent.py）才接管。请求状态存在 app_meta，避免新建表。
"""

import json
import time
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.product_rules import pipeline_plan

PREFIX = "rpa_request:"
AGENT_SEEN_KEY = "rpa_agent_seen"
YINGDAO_SEEN_KEY = "rpa_yingdao_seen"
STAGE_LABELS = {"selling_points": "卖点提炼", "douyin_search": "搜索对标"}
ACTIVE_STATUSES = ("requested", "running")
SEEN_WRITE_SECONDS = 20
_SEEN_WRITTEN = {"agent": 0.0, "yingdao": 0.0}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def _read_state(key: str) -> tuple[dict, str]:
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


async def _write_state(key: str, value: dict) -> None:
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO app_meta (key, value) VALUES (:key, :value)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """
            ),
            {"key": key, "value": json.dumps(value, ensure_ascii=False)},
        )
        await session.commit()


async def _seen_ms(key: str) -> int:
    state, _ = await _read_state(key)
    try:
        return int(state.get("at") or 0)
    except (TypeError, ValueError):
        return 0


async def _mark_seen(kind: str, key: str) -> None:
    now = time.monotonic()
    if now - _SEEN_WRITTEN[kind] < SEEN_WRITE_SECONDS:
        return
    await _write_state(key, {"at": _now_ms()})
    _SEEN_WRITTEN[kind] = now


async def mark_agent_seen() -> None:
    await _mark_seen("agent", AGENT_SEEN_KEY)


async def mark_yingdao_seen() -> None:
    await _mark_seen("yingdao", YINGDAO_SEEN_KEY)


async def agent_online() -> bool:
    return _now_ms() - await _seen_ms(AGENT_SEEN_KEY) < settings.rpa_agent_online_seconds * 1000


async def yingdao_online() -> bool:
    return _now_ms() - await _seen_ms(YINGDAO_SEEN_KEY) < settings.rpa_agent_online_seconds * 1000


async def get_request(task_id: str) -> dict | None:
    state, _ = await _read_state(f"{PREFIX}{task_id}")
    return state or None


async def status(task_id: str) -> dict | None:
    request = await get_request(task_id)
    if not request:
        return None
    request = dict(request)
    request["taskId"] = task_id
    request["agentOnline"] = await agent_online()
    request["yingdaoOnline"] = await yingdao_online()
    request["graceSeconds"] = settings.rpa_grace_seconds
    return request


def _last_activity_ms(request: dict) -> int:
    for key in ("updatedAtMs", "claimedAtMs", "requestedAtMs"):
        try:
            value = int(request.get(key) or 0)
        except (TypeError, ValueError):
            continue
        if value:
            return value
    return 0


def _stale_ms() -> int:
    return int(settings.rpa_stale_seconds) * 1000


async def _step_status(task_id: str, step: str) -> str | None:
    async with session_factory() as session:
        return (
            await session.execute(
                text(
                    "SELECT status FROM task_pipeline_steps WHERE task_id = :id AND step = :step"
                ),
                {"id": task_id, "step": step},
            )
        ).scalar_one_or_none()


async def _current_run_step(task_id: str) -> str | None:
    async with session_factory() as session:
        return (
            await session.execute(
                text("SELECT current_step FROM task_pipeline_runs WHERE task_id = :id"),
                {"id": task_id},
            )
        ).scalar_one_or_none()


async def start(user: CurrentUser, task: dict, stage: str) -> dict:
    if stage not in STAGE_LABELS:
        raise ApiError(400, "只支持从卖点提炼或搜索对标发起采集。")
    task_id = str(task.get("id") or "")
    plan = pipeline_plan(task)
    run_step = await _current_run_step(task_id)
    run_stage = {"selling_points": "selling_points", "search": "douyin_search"}.get(run_step or "")
    if plan.get("step") != stage and run_stage != stage:
        current = STAGE_LABELS.get(run_step or plan.get("step"), plan.get("step") or "其他")
        raise ApiError(409, f"当前步骤是「{current}」，不能从这里发起{STAGE_LABELS[stage]}。")
    if stage == "douyin_search":
        search_status = await _step_status(task_id, "search")
        if search_status in ("awaiting_review", "passed"):
            raise ApiError(409, "搜索对标已采集完成或等待人工确认，不能重复发起采集。")
    existing = await get_request(task_id)
    lease_key = f"collection:{task_id}"
    lease, _ = await _read_state(lease_key)
    lease_active = bool(lease.get("token")) and float(lease.get("until") or 0) > _now_ms()
    if lease_active:
        raise ApiError(409, "采集程序正在处理这个任务，等它结束或超时后再开始。")
    if existing and existing.get("stage") == stage and existing.get("status") == "requested":
        return {"request": await status(task_id), "agentOnline": await agent_online()}
    if lease:
        async with session_factory() as session:
            await session.execute(text("DELETE FROM app_meta WHERE key = :key"), {"key": lease_key})
            await session.commit()

    request = {
        "stage": stage,
        "status": "requested",
        "message": f"已提交{STAGE_LABELS[stage]}采集：影刀优先，{settings.rpa_grace_seconds} 秒内未领取则由内置 RPA 接管。",
        "requestedBy": user.name,
        "requestedAt": _now_iso(),
        "requestedAtMs": _now_ms(),
        "expectedRevision": int(task.get("revision") or 0),
    }
    await _write_state(f"{PREFIX}{task_id}", request)
    return {"request": await status(task_id), "agentOnline": await agent_online()}


async def _clear_lease(task_id: str) -> None:
    async with session_factory() as session:
        await session.execute(
            text("DELETE FROM app_meta WHERE key = :key"), {"key": f"collection:{task_id}"}
        )
        await session.commit()


async def _active_lease(task_id: str) -> bool:
    state, _ = await _read_state(f"collection:{task_id}")
    return bool(state.get("token")) and float(state.get("until") or 0) > _now_ms()


async def pending_jobs() -> dict:
    """给内置 RPA 用：只返回已过影刀宽限期、且没有被领取的任务。"""
    now_ms = _now_ms()
    grace_ms = settings.rpa_grace_seconds * 1000
    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT key, value FROM app_meta WHERE key LIKE :prefix"),
                {"prefix": f"{PREFIX}%"},
            )
        ).mappings().all()
    jobs = []
    for row in rows:
        try:
            state = json.loads(row["value"])
        except json.JSONDecodeError:
            continue
        task_id = str(row["key"])[len(PREFIX) :]
        if (
            state.get("stage") == "douyin_search"
            and state.get("status") in ACTIVE_STATUSES
            and await _step_status(task_id, "search") in ("awaiting_review", "passed")
        ):
            # 搜索步骤已由前一轮完成；清掉重复发起的残留请求，避免前端一直显示采集中。
            state.update(
                {
                    "status": "done",
                    "message": "该步骤已完成采集，等待人工确认。",
                    "updatedAtMs": now_ms,
                }
            )
            await _write_state(f"{PREFIX}{task_id}", state)
            await _clear_lease(task_id)
            continue
        if state.get("status") == "running":
            # 采集进程被杀或卡死时状态会停在 running；超过作业超时即回收重排。
            if now_ms - _last_activity_ms(state) < _stale_ms():
                continue
            state.update(
                {
                    "status": "requested",
                    "requestedAtMs": now_ms,
                    "message": "上次采集中断或超时，已重新排队。",
                    "updatedAtMs": now_ms,
                }
            )
            await _write_state(f"{PREFIX}{task_id}", state)
            await _clear_lease(task_id)
        if state.get("status") != "requested":
            continue
        try:
            requested_at = int(state.get("requestedAtMs") or 0)
        except (TypeError, ValueError):
            continue
        if now_ms - requested_at < grace_ms:
            continue
        if await _active_lease(task_id):
            continue
        jobs.append(
            {
                "taskId": task_id,
                "stage": state.get("stage"),
                "expectedRevision": state.get("expectedRevision"),
                "requestedAt": state.get("requestedAt"),
                "message": state.get("message"),
            }
        )
    return {
        "jobs": jobs,
        "agentOnline": await agent_online(),
        "yingdaoOnline": await yingdao_online(),
        "graceSeconds": settings.rpa_grace_seconds,
    }


async def mark_claimed(task_id: str, client: str = "agent") -> None:
    request = await get_request(task_id)
    if not request or request.get("status") not in ACTIVE_STATUSES:
        return
    request.update(
        {
            "status": "running",
            "claimedAt": _now_iso(),
            "claimedBy": client,
            "message": "采集程序已领取，正在采集。",
            "updatedAtMs": _now_ms(),
        }
    )
    await _write_state(f"{PREFIX}{task_id}", request)


async def mark_message(task_id: str, message: str) -> None:
    request = await get_request(task_id)
    if not request:
        return
    request["message"] = message
    request["updatedAtMs"] = _now_ms()
    await _write_state(f"{PREFIX}{task_id}", request)


async def mark_progress(task_id: str, message: str) -> None:
    request = await get_request(task_id)
    if not request:
        return
    request.update({"status": "running", "message": message, "updatedAtMs": _now_ms()})
    await _write_state(f"{PREFIX}{task_id}", request)


async def mark_finished(task_id: str) -> None:
    request = await get_request(task_id)
    if not request:
        return
    request.update(
        {"status": "done", "message": "采集已完成，材料已写入产品任务。", "updatedAtMs": _now_ms()}
    )
    await _write_state(f"{PREFIX}{task_id}", request)


async def _record_task_progress(task_id: str, state: str, message: str) -> None:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT payload, revision FROM product_tasks WHERE id = :id"),
                {"id": task_id},
            )
        ).first()
        if not row:
            return
        try:
            payload = json.loads(row[0])
        except (json.JSONDecodeError, TypeError):
            return
        pipeline = payload.setdefault("pipeline", {"version": 1, "sellingRevision": 0})
        step = "douyin_search" if (pipeline.get("buyin") or pipeline.get("searchBasis")) else "selling_points"
        pipeline["progress"] = {
            "step": step,
            "state": state,
            "message": message[:500],
            "at": _now_iso(),
        }
        await session.execute(
            text(
                """
                UPDATE product_tasks
                SET payload = jsonb_set(
                        jsonb_set(
                            payload::jsonb,
                            '{pipeline}',
                            COALESCE(payload::jsonb -> 'pipeline', '{}'::jsonb),
                            true
                        ),
                        '{pipeline,progress}',
                        CAST(:progress AS jsonb),
                        true
                    )::text,
                    updated_at = now()
                WHERE id = :id
                """
            ),
            {"progress": json.dumps(pipeline["progress"], ensure_ascii=False), "id": task_id},
        )
        await session.commit()


async def mark_blocked(task_id: str, message: str) -> None:
    request = await get_request(task_id)
    if not request:
        return
    reason = message or "采集被阻断，请查看原因。"
    request.update({"status": "blocked", "message": reason, "updatedAtMs": _now_ms()})
    await _write_state(f"{PREFIX}{task_id}", request)
    await _record_task_progress(task_id, "blocked", reason)


async def mark_retry(task_id: str) -> None:
    request = await get_request(task_id)
    if not request:
        return
    request.update(
        {
            "status": "requested",
            "requestedAtMs": _now_ms(),
            "message": "采集程序已释放任务，等待重新领取。",
            "updatedAtMs": _now_ms(),
        }
    )
    await _write_state(f"{PREFIX}{task_id}", request)


async def decorate_queue(queue: dict) -> dict:
    requested = set()
    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT key, value FROM app_meta WHERE key LIKE :prefix"),
                {"prefix": f"{PREFIX}%"},
            )
        ).mappings().all()
    for row in rows:
        try:
            state = json.loads(row["value"])
        except json.JSONDecodeError:
            continue
        if state.get("status") in ACTIVE_STATUSES:
            requested.add(str(row["key"])[len(PREFIX) :])
    for bucket in ("pending", "active", "blocked", "readyForWriting"):
        for item in queue.get(bucket) or []:
            item["rpaRequested"] = item.get("id") in requested
    queue["rpaAgentOnline"] = await agent_online()
    queue["rpaYingdaoOnline"] = await yingdao_online()
    queue["rpaGraceSeconds"] = settings.rpa_grace_seconds
    return queue
