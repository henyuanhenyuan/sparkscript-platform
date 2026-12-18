"""Five-step human-confirmed pipeline for a product task.

AI may draft inside a step, but no step advances without a human `pass` that
carries a non-empty reason. Rejections are stored as decisions and as product
memories so future drafts avoid repeating them.
"""

import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.core import llm, rbac
from app.core.ai_drafts import SYSTEM_PROMPT, _extract_json, task_draft
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.skills_runtime import skills_prompt
from app.core.knowledge import kinds_for_permissions, search_knowledge
from app.core.product_rules import candidate_target
from app.core.product_tasks import load_task, update_task
from app.core.review_decisions import insert_decision
from app.core.scripts.generation import generate_task_scripts

STEPS = ("selling_points", "search", "screening", "creator", "script")
STATUSES = ("queued", "running", "awaiting_review", "passed", "rejected", "failed")
REJECTION_MEMORY_PREFIX = "改稿避免｜"
STEP_TIMEOUT_SECONDS = max(60, int(os.environ.get("PIPELINE_STEP_TIMEOUT_SECONDS") or "1800"))


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _loads(value: str | None):
    if not value:
        return None
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return {"raw": value}
    return parsed


def _default_steps() -> list[dict]:
    return [
        {
            "step": step,
            "status": "queued",
            "aiOutput": None,
            "reason": "",
            "actor": "",
            "startedAt": None,
            "updatedAt": None,
        }
        for step in STEPS
    ]


async def _get_run(task_id: str) -> dict | None:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT * FROM task_pipeline_runs WHERE task_id = :task_id"),
                {"task_id": task_id},
            )
        ).mappings().first()
    return dict(row) if row else None


async def _ensure_run(task_id: str) -> dict:
    run = await _get_run(task_id)
    if run:
        return run
    now = timestamp()
    run_id = f"run_{uuid.uuid4()}"
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO task_pipeline_runs (id, task_id, current_step, revision, created_at, updated_at)
                VALUES (:id, :task_id, NULL, 1, :now, :now)
                ON CONFLICT (task_id) DO NOTHING
                """
            ),
            {"id": run_id, "task_id": task_id, "now": now},
        )
        await session.commit()
    run = await _get_run(task_id)
    if not run:
        raise ApiError(500, "无法创建流水线。")
    now = timestamp()
    async with session_factory() as session:
        for step in STEPS:
            await session.execute(
                text(
                    """
                    INSERT INTO task_pipeline_steps (
                        id, run_id, task_id, step, status, ai_output, reason, actor, started_at, updated_at
                    ) VALUES (
                        :id, :run_id, :task_id, :step, 'queued', NULL, '', '', NULL, :now
                    )
                    ON CONFLICT (task_id, step) DO NOTHING
                    """
                ),
                {
                    "id": f"step_{uuid.uuid4()}",
                    "run_id": run["id"],
                    "task_id": task_id,
                    "step": step,
                    "now": now,
                },
            )
        await session.commit()
    return run


async def _ensure_steps(task_id: str, run_id: str) -> None:
    now = timestamp()
    async with session_factory() as session:
        for step in STEPS:
            await session.execute(
                text(
                    """
                    INSERT INTO task_pipeline_steps (
                        id, run_id, task_id, step, status, ai_output, reason, actor, started_at, updated_at
                    ) VALUES (
                        :id, :run_id, :task_id, :step, 'queued', NULL, '', '', NULL, :now
                    )
                    ON CONFLICT (task_id, step) DO NOTHING
                    """
                ),
                {
                    "id": f"step_{uuid.uuid4()}",
                    "run_id": run_id,
                    "task_id": task_id,
                    "step": step,
                    "now": now,
                },
            )
        await session.commit()


async def _step_row(task_id: str, step: str) -> dict | None:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT * FROM task_pipeline_steps WHERE task_id = :task_id AND step = :step"),
                {"task_id": task_id, "step": step},
            )
        ).mappings().first()
    return dict(row) if row else None


async def _all_steps(task_id: str) -> list[dict]:
    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT * FROM task_pipeline_steps WHERE task_id = :task_id"),
                {"task_id": task_id},
            )
        ).mappings().all()
    by_step = {row["step"]: dict(row) for row in rows}
    return [by_step[step] for step in STEPS if step in by_step]


async def get_pipeline(task_id: str) -> dict:
    await load_task(task_id)
    run = await _get_run(task_id)
    if not run:
        return {"taskId": task_id, "currentStep": None, "steps": _default_steps()}
    rows = await _all_steps(task_id)
    if len(rows) != len(STEPS):
        rows = _default_steps()
    return {
        "taskId": task_id,
        "currentStep": run.get("current_step"),
        "steps": [
            {
                "step": row["step"],
                "status": row["status"],
                "aiOutput": _loads(row.get("ai_output")),
                "reason": row.get("reason") or "",
                "actor": row.get("actor") or "",
                "startedAt": row.get("started_at"),
                "updatedAt": row.get("updated_at"),
            }
            for row in rows
        ],
    }


def search_output(task: dict) -> dict:
    pipeline = task.get("pipeline") or {}
    results = (pipeline.get("douyin") or {}).get("results") or []
    return {
        "status": "candidates_found",
        "count": len(results),
        "target": candidate_target(task),
        "candidates": [
            {
                "title": item.get("title"),
                "url": item.get("url"),
                "cartUrl": item.get("cartUrl") or "",
                "likes": item.get("likes"),
                "role": item.get("role"),
                "reason": item.get("reason"),
            }
            for item in results[:50]
        ],
    }


async def start_search_collection(user: CurrentUser, task: dict) -> dict:
    """Kick off RPA collection as soon as the search step begins."""
    from app.core import rpa_jobs, rpa_launcher

    task_id = task["id"]
    message = "已自动发起抖音搜索采集：影刀优先，超时后内置 RPA 接管。"
    yingdao_online = False
    agent_online = False
    started = await rpa_jobs.start(user, task, "douyin_search")
    state = started.get("request") or {}
    yingdao_online = bool(state.get("yingdaoOnline"))
    agent_online = bool(state.get("agentOnline"))
    message = str(state.get("message") or message)
    if not yingdao_online and not agent_online and rpa_launcher.settings.rpa_local_autostart:
        try:
            launched = await rpa_launcher.start_agent()
            if launched.get("started"):
                message = f"{message} 已自动启动内置 RPA。".strip()
                await rpa_jobs.mark_message(task_id, message)
        except Exception:  # noqa: BLE001 - auto launch is best effort
            pass
    return {"status": "awaiting_collection", "target": candidate_target(task), "message": message}


async def sync_search_step(task_id: str, task: dict, actor: str) -> None:
    """Refresh the search step with candidates after RPA writes them back."""
    results = ((task.get("pipeline") or {}).get("douyin") or {}).get("results") or []
    if not results:
        return
    await _mark_step(
        task_id,
        "search",
        "awaiting_review",
        ai_output=_dump(search_output(task)),
        reason="",
        actor=actor,
    )


async def _produce(user: CurrentUser, task: dict, step: str) -> dict:
    task_id = task["id"]
    if step == "selling_points":
        result = await task_draft(user, task_id, "selling_points")
        return {
            "draft": result.get("draft"),
            "sources": result.get("sources") or [],
            "notice": result.get("notice"),
        }
    if step == "search":
        pipeline = task.get("pipeline") or {}
        results = (pipeline.get("douyin") or {}).get("results") or []
        if results:
            return search_output(task)
        return await start_search_collection(user, task)
    if step == "screening":
        result = await task_draft(user, task_id, "benchmark_review")
        draft = result.get("draft") if isinstance(result.get("draft"), dict) else {}
        if not draft.get("items"):
            # 当期对标的候选由程序同步给员工勾选；AI 只给建议，不能替员工采用。
            draft["items"] = [
                {
                    "benchmarkId": item.get("id"),
                    "title": item.get("title"),
                    "url": item.get("url"),
                    "source": item.get("source"),
                    "reason": item.get("reason") or "",
                    "verdict": "",
                    "use": False,
                }
                for item in task.get("benchmarks") or []
                if item.get("source") == "douyin"
            ][:50]
        return {
            "draft": draft,
            "sources": result.get("sources") or [],
            "taskRevision": task.get("revision"),
        }
    if step == "creator":
        result = await task_draft(user, task_id, "creator_adaptation")
        return {
            "draft": result.get("draft"),
            "sources": result.get("sources") or [],
            "taskRevision": task.get("revision"),
        }
    if step == "script":
        result = await generate_task_scripts(user, task_id)
        return {
            "scriptIds": [script["id"] for script in result["scripts"]],
            "scripts": [
                {
                    "id": script["id"],
                    "title": script["title"],
                    "creator": script["creator"],
                    "status": script["status"],
                }
                for script in result["scripts"]
            ],
            "notice": "AI 已生成待修改草稿；仍需逐稿反馈、检查与人工定稿。",
        }
    raise ApiError(400, "不支持的流水线步骤。")


async def _mark_step(
    task_id: str,
    step: str,
    status: str,
    *,
    ai_output: str | None = None,
    reason: str | None = None,
    actor: str | None = None,
) -> None:
    now = timestamp()
    sets = ["status = :status", "updated_at = :now"]
    params: dict = {"task_id": task_id, "step": step, "status": status, "now": now}
    if ai_output is not None:
        sets.append("ai_output = :ai_output")
        params["ai_output"] = ai_output
    if reason is not None:
        sets.append("reason = :reason")
        params["reason"] = reason
    if actor is not None:
        sets.append("actor = :actor")
        params["actor"] = actor
    async with session_factory() as session:
        await session.execute(
            text(
                f"UPDATE task_pipeline_steps SET {', '.join(sets)} WHERE task_id = :task_id AND step = :step"
            ),
            params,
        )
        await session.commit()


async def _set_current(task_id: str, step: str | None) -> None:
    async with session_factory() as session:
        await session.execute(
            text(
                """
                UPDATE task_pipeline_runs
                SET current_step = :step, revision = revision + 1, updated_at = :now
                WHERE task_id = :task_id
                """
            ),
            {"step": step, "task_id": task_id, "now": timestamp()},
        )
        await session.commit()


_BACKGROUND: set[asyncio.Task] = set()


async def shutdown() -> None:
    tasks = list(_BACKGROUND)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _run_step(user: CurrentUser, task_id: str, step: str) -> None:
    try:
        task = await load_task(task_id)
        output = await asyncio.wait_for(_produce(user, task, step), timeout=STEP_TIMEOUT_SECONDS)
    except asyncio.TimeoutError:
        await _mark_step(
            task_id,
            step,
            "failed",
            reason=f"本步骤超过 {STEP_TIMEOUT_SECONDS} 秒未完成，已中止，请重试。",
            actor=user.name,
        )
        return
    except ApiError as error:
        await _mark_step(task_id, step, "failed", reason=error.message, actor=user.name)
        return
    except asyncio.CancelledError:
        try:
            await _mark_step(task_id, step, "failed", reason="服务重启导致本步骤中断，请重试。", actor=user.name)
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as error:  # noqa: BLE001 - keep the run resumable after unexpected failures
        await _mark_step(task_id, step, "failed", reason=str(error)[:2000], actor=user.name)
        return
    collecting = isinstance(output, dict) and output.get("status") == "awaiting_collection"
    await _mark_step(
        task_id,
        step,
        "running" if collecting else "awaiting_review",
        ai_output=_dump(output),
        reason=str(output.get("message") or "") if collecting else "",
        actor=user.name,
    )


def _schedule_step(user: CurrentUser, task_id: str, step: str) -> None:
    task = asyncio.create_task(_run_step(user, task_id, step))
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)


async def _start_step(user: CurrentUser, task_id: str, step: str) -> None:
    now = timestamp()
    async with session_factory() as session:
        await session.execute(
            text(
                """
                UPDATE task_pipeline_steps
                SET status = 'running', ai_output = NULL, reason = '', actor = :actor,
                    started_at = :now, updated_at = :now
                WHERE task_id = :task_id AND step = :step
                """
            ),
            {"task_id": task_id, "step": step, "actor": user.name, "now": now},
        )
        await session.execute(
            text(
                """
                UPDATE task_pipeline_runs
                SET current_step = :step, revision = revision + 1, updated_at = :now
                WHERE task_id = :task_id
                """
            ),
            {"step": step, "task_id": task_id, "now": now},
        )
        await session.commit()
    _schedule_step(user, task_id, step)


async def mark_step_failed(task_id: str, step: str, message: str) -> None:
    """采集程序报告阻断时，把对应步骤从 running 落为 failed，避免界面一直转圈。"""
    row = await _step_row(task_id, step)
    if not row or row.get("status") in ("passed", "rejected", "awaiting_review"):
        return
    await _mark_step(
        task_id,
        step,
        "failed",
        reason=(message or "采集被阻断，请查看原因。")[:2000],
        actor="采集程序",
    )


async def repair_missing_selection() -> int:
    """当期对标已通过但没有勾选采用时，退回当期对标让员工重新选择，避免达人适配必然失败。"""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT s.task_id, s.step AS screening_status, p.payload
                    FROM task_pipeline_steps s
                    JOIN product_tasks p ON p.id = s.task_id
                    WHERE s.step = 'screening' AND s.status = 'passed'
                    """
                )
            )
        ).mappings().all()
    repaired = 0
    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, json.JSONDecodeError):
            continue
        if payload.get("approvedBenchmarkIds") or payload.get("scriptIds"):
            continue
        candidates = [
            {
                "benchmarkId": item.get("id"),
                "title": item.get("title"),
                "url": item.get("url"),
                "source": item.get("source"),
                "reason": item.get("reason") or "",
                "verdict": "",
                "use": False,
            }
            for item in payload.get("benchmarks") or []
            if item.get("source") == "douyin"
        ]
        if not candidates:
            continue
        await _mark_step(
            row["task_id"],
            "screening",
            "awaiting_review",
            ai_output=_dump({"status": "candidates_found", "count": len(candidates), "candidates": candidates}),
            reason="请勾选本次采用的候选；AI 建议不能自动采用。",
            actor="系统",
        )
        now = timestamp()
        async with session_factory() as session:
            for later in ("creator", "script"):
                await session.execute(
                    text(
                        """
                        UPDATE task_pipeline_steps
                        SET status = 'queued', ai_output = NULL, reason = '', actor = '',
                            started_at = NULL, updated_at = :now
                        WHERE task_id = :task_id AND step = :step
                        """
                    ),
                    {"task_id": row["task_id"], "step": later, "now": now},
                )
            await session.execute(
                text(
                    "UPDATE task_pipeline_runs SET current_step = 'screening', updated_at = :now WHERE task_id = :task_id"
                ),
                {"task_id": row["task_id"], "now": now},
            )
            await session.commit()
        repaired += 1
    return repaired


async def repair_empty_search_steps() -> int:
    """把没有候选却停在待确认的搜索步骤改为失败，避免误以为采集已完成。"""
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT s.task_id, s.ai_output, p.payload
                    FROM task_pipeline_steps s
                    JOIN product_tasks p ON p.id = s.task_id
                    WHERE s.step = 'search' AND s.status = 'awaiting_review'
                    """
                )
            )
        ).mappings().all()
    repaired = 0
    for row in rows:
        output = _loads(row["ai_output"])
        try:
            payload = json.loads(row["payload"])
        except (TypeError, json.JSONDecodeError):
            payload = {}
        results = ((payload.get("pipeline") or {}).get("douyin") or {}).get("results") or []
        count = output.get("count") if isinstance(output, dict) else 0
        if results or int(count or 0) > 0:
            continue
        message = ""
        if isinstance(output, dict):
            message = str(output.get("message") or "")
        message = message or "采集未返回候选，请重试本步骤。"
        await _mark_step(
            row["task_id"], "search", "failed", reason=message[:2000], actor="采集程序"
        )
        repaired += 1
    return repaired


async def recover_interrupted_steps() -> int:
    """API 进程重启后，后台 AI 任务随进程消失；把残留 running 步骤标记失败以便人工重试。"""
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE task_pipeline_steps
                SET status = 'failed', reason = :reason, updated_at = :now
                WHERE status = 'running'
                """
            ),
            {"reason": "服务重启导致本步骤中断，请点击重试。", "now": timestamp()},
        )
        await session.commit()
        return result.rowcount or 0


async def start_pipeline(user: CurrentUser, task_id: str) -> dict:
    await load_task(task_id)
    run = await _ensure_run(task_id)
    await _ensure_steps(task_id, run["id"])
    rows = await _all_steps(task_id)
    started = any(row.get("status") != "queued" for row in rows)
    if not started:
        try:
            await _start_step(user, task_id, STEPS[0])
        except ApiError:
            pass
    return await get_pipeline(task_id)


async def _remember_rejection(task: dict, step: str, reason: str, user: CurrentUser) -> None:
    product_name = str(task.get("productName") or "").strip()
    if not product_name:
        return
    title = f"{REJECTION_MEMORY_PREFIX}步骤否决：{step}"[:200]
    content = f"流水线步骤 {step} 被否决。理由：{reason}"[:6000]
    now = timestamp()
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO memories (id, scope, scope_value, title, content, status, revision, author_name, created_at, updated_at)
                VALUES (:id, 'product', :scope_value, :title, :content, 'active', 1, :author, :now, :now)
                ON CONFLICT (scope, scope_value, title) DO UPDATE
                SET content = EXCLUDED.content, status = 'active',
                    revision = memories.revision + 1, updated_at = EXCLUDED.updated_at
                """
            ),
            {
                "id": f"mem_{uuid.uuid4()}",
                "scope_value": product_name,
                "title": title,
                "content": content,
                "author": user.name,
                "now": now,
            },
        )
        await session.commit()
    from app.core.knowledge_sync import touch as touch_knowledge
    touch_knowledge("memories")


def _normalize_screening(decisions: object) -> list[dict]:
    normalized = []
    for item in decisions if isinstance(decisions, list) else []:
        if not isinstance(item, dict):
            continue
        benchmark_id = str(item.get("benchmarkId") or "").strip()
        verdict = str(item.get("verdict") or "").strip()
        if not benchmark_id or verdict not in ("accepted", "rejected", "pass", "reject"):
            continue
        accepted = verdict in ("accepted", "pass")
        normalized.append(
            {
                "benchmarkId": benchmark_id,
                "verdict": "accepted" if accepted else "rejected",
                "use": accepted,
                "reason": str(item.get("reason") or "").strip(),
            }
        )
    return normalized


def derive_selling_basis(task: dict, ai_output: dict | None) -> dict | None:
    """Turn approved selling points into a search basis when no 百应 sample exists."""
    draft = ai_output.get("draft") if isinstance(ai_output, dict) else None
    draft = draft if isinstance(draft, dict) else (ai_output or {})
    primary = draft.get("primary") if isinstance(draft.get("primary"), dict) else None
    secondary = draft.get("secondary") if isinstance(draft.get("secondary"), list) else []
    points: list[dict] = []

    def add(raw: dict, kind: str) -> None:
        title = str(raw.get("title") or "").strip()
        if not title:
            return
        points.append(
            {
                "id": f"point_{len(points) + 1}",
                "kind": kind,
                "title": title[:80],
                "reason": str(raw.get("reason") or "").strip()[:400],
                "searchTerm": title[:40],
            }
        )

    if primary:
        add(primary, "main")
    for raw in secondary[:3]:
        if isinstance(raw, dict):
            add(raw, "support")
    category = str(task.get("productName") or "").strip()[:40]
    if len(points) < 3 or not category:
        return None
    today = (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()
    return {
        "productUrl": task.get("productUrl") or "",
        "source": "selling_points",
        "observedOn": today,
        "category": category,
        "top10": [],
        "analyzed": [],
        "points": points[:4],
        "keywords": [],
    }


async def _apply_pass(
    user: CurrentUser, task: dict, step: str, edited: dict, ai_output: dict | None
) -> None:
    task_id = task["id"]
    if step == "selling_points":
        basis = edited.get("sellingBasis") or edited.get("basis")
        pipeline = task.get("pipeline") or {}
        if not (isinstance(basis, dict) and basis) and not (
            pipeline.get("buyin") or pipeline.get("searchBasis")
        ):
            basis = derive_selling_basis(task, ai_output)
        if isinstance(basis, dict) and basis:
            await update_task(
                user,
                task_id,
                {
                    "action": "research_selling_basis",
                    "payload": basis,
                    "expectedRevision": task.get("revision"),
                },
            )
        return
    if step == "search":
        return
    if step == "screening":
        decisions = edited.get("decisions")
        normalized = _normalize_screening(decisions)
        accepted_ids = edited.get("acceptedBenchmarkIds")
        if isinstance(accepted_ids, list) and accepted_ids:
            by_id = {item["benchmarkId"]: item for item in normalized}
            for benchmark_id in accepted_ids:
                key = str(benchmark_id).strip()
                if key:
                    by_id[key] = {
                        "benchmarkId": key,
                        "verdict": "accepted",
                        "use": True,
                        "reason": "",
                    }
            normalized = list(by_id.values())
        if not normalized or not any(item["use"] for item in normalized):
            raise ApiError(400, "通过筛选前请先勾选本次采用的候选；AI 建议不能自动采用。")
        if not await rbac.allowed(user.id, "task.judge"):
            raise ApiError(403, "确认对标筛选需要 task.judge 权限。")
        for item in normalized:
            if not item["reason"]:
                item["reason"] = edited.get("reason") or "人工确认本步骤时未逐条填写，采用步骤理由。"
        accepted = [item["benchmarkId"] for item in normalized if item["use"]]
        if not accepted:
            raise ApiError(400, "通过筛选时至少要采用一条本轮候选。")
        now = timestamp()
        payload = dict(task)
        payload["approvedBenchmarkIds"] = sorted(set(accepted))
        payload["benchmarksApproved"] = True
        payload["approvedBy"] = user.name
        payload["approvedAt"] = now
        payload["stage"] = "creator"
        payload["revision"] = int(task.get("revision") or 1) + 1
        payload["updatedAt"] = now
        judgments = list(payload.get("benchmarkJudgments") or [])
        candidates = {item.get("id"): item for item in payload.get("benchmarks") or []}
        for item in normalized:
            judgments.append(
                {
                    "id": f"judgment_{uuid.uuid4()}",
                    "benchmarkId": item["benchmarkId"],
                    "verdict": item["verdict"],
                    "reason": item["reason"],
                    "use": item["use"],
                    "actor": user.name,
                    "at": now,
                    "taskRevision": payload["revision"],
                    "candidate": candidates.get(item["benchmarkId"]) or {},
                    "productName": payload.get("productName"),
                    "creators": payload.get("creators") or [],
                }
            )
        payload["benchmarkJudgments"] = judgments[-100:]
        events = list(payload.get("events") or [])
        events.append({"action": "pipeline_approve_benchmarks", "actor": user.name, "at": now})
        payload["events"] = events[-200:]
        async with session_factory() as session:
            result = await session.execute(
                text(
                    """
                    UPDATE product_tasks
                    SET payload = :payload, revision = :revision, updated_at = :now
                    WHERE id = :id AND revision = :expected
                    """
                ),
                {
                    "payload": _dump(payload),
                    "revision": payload["revision"],
                    "now": now,
                    "id": task_id,
                    "expected": int(task.get("revision") or 0),
                },
            )
            await session.commit()
        if not result.rowcount:
            raise ApiError(409, "产品任务已被其他成员更新，请刷新后重试。")
        return
    if step == "creator":
        items = edited.get("items")
        if items is None:
            draft = (ai_output or {}).get("draft") or {}
            items = draft.get("items") if isinstance(draft, dict) else []
        existing = {
            item.get("creator"): item for item in task.get("creatorAnalysis") or []
        }
        creators = edited.get("creators") if isinstance(edited.get("creators"), list) else task.get("creators") or []
        creators = [str(name).strip() for name in creators if str(name).strip()]
        if not creators:
            creators = list(task.get("creators") or [])
        merged = []
        for creator in creators:
            candidate = next(
                (item for item in items if isinstance(item, dict) and item.get("creator") == creator),
                {},
            )
            previous = existing.get(creator) or {}
            merged.append(
                {
                    "creator": creator,
                    "summary": str(candidate.get("summary") or previous.get("summary") or "").strip(),
                    "videoUrls": candidate.get("videoUrls") or previous.get("videoUrls") or [],
                }
            )
        complete = edited.get("complete")
        if complete is None:
            complete = all(item["summary"] and item["videoUrls"] for item in merged)
        await update_task(
            user,
            task_id,
            {
                "action": "creator",
                "creators": creators,
                "items": merged,
                "complete": bool(complete),
                "expectedRevision": task.get("revision"),
            },
        )
        return
    if step == "script":
        ids = edited.get("scriptIds") or (ai_output or {}).get("scriptIds") or []
        if not isinstance(ids, list):
            return
        union = list(dict.fromkeys([*(task.get("scriptIds") or []), *[str(item) for item in ids]]))
        if sorted(union) != sorted(task.get("scriptIds") or []):
            await update_task(
                user,
                task_id,
                {
                    "action": "scripts",
                    "scriptIds": union,
                    "expectedRevision": task.get("revision"),
                },
                channel="pipeline",
            )
        return


async def _mark_pipeline_complete(task_id: str) -> None:
    task = await load_task(task_id)
    if task.get("pipelineCompleted"):
        return
    now = timestamp()
    payload = dict(task)
    payload["pipelineCompleted"] = True
    payload["stage"] = "completed"
    payload["completedAt"] = now
    payload["revision"] = int(task.get("revision") or 1) + 1
    payload["updatedAt"] = now
    events = list(payload.get("events") or [])
    events.append({"action": "pipeline_completed", "actor": "system", "at": now})
    payload["events"] = events[-200:]
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE product_tasks
                SET payload = :payload, revision = :revision, updated_at = :now
                WHERE id = :id AND revision = :expected
                """
            ),
            {
                "payload": _dump(payload),
                "revision": payload["revision"],
                "now": now,
                "id": task_id,
                "expected": int(task.get("revision") or 0),
            },
        )
        await session.commit()
    if not result.rowcount:
        raise ApiError(409, "产品任务已被其他成员更新，请刷新后重试。")


async def confirm_step(
    user: CurrentUser,
    task_id: str,
    step: str,
    verdict: str,
    reason: str,
    edited_output: dict | None,
) -> dict:
    if step not in STEPS:
        raise ApiError(400, "不支持的流水线步骤。")
    if verdict not in ("pass", "reject"):
        raise ApiError(400, "结论只能是 pass 或 reject。")
    reason = (reason or "").strip()
    if not reason:
        raise ApiError(400, "通过或否决都必须填写理由。")
    run = await _get_run(task_id)
    if not run:
        raise ApiError(409, "流水线尚未开始。")
    row = await _step_row(task_id, step)
    if not row or row.get("status") != "awaiting_review":
        raise ApiError(409, "该步骤当前不在待确认状态，请刷新后重试。")
    task = await load_task(task_id)
    ai_output = _loads(row.get("ai_output")) if isinstance(_loads(row.get("ai_output")), dict) else None

    if verdict == "reject":
        await _mark_step(task_id, step, "rejected", reason=reason, actor=user.name)
        await _set_current(task_id, step)
        await insert_decision(
            user.name,
            "step",
            task_id,
            step,
            "reject",
            reason,
            {"step": step, "edited": bool(edited_output)},
        )
        await _remember_rejection(task, step, reason, user)
        return await get_pipeline(task_id)

    await _apply_pass(user, task, step, edited_output or {}, ai_output)
    await _mark_step(task_id, step, "passed", reason=reason, actor=user.name)
    await insert_decision(
        user.name,
        "step",
        task_id,
        step,
        "pass",
        reason,
        {"step": step, "edited": bool(edited_output)},
    )
    index = STEPS.index(step)
    if index + 1 < len(STEPS):
        next_step = STEPS[index + 1]
        await _set_current(task_id, next_step)
        try:
            await _start_step(user, task_id, next_step)
        except ApiError:
            pass
    else:
        await _mark_pipeline_complete(task_id)
        await _set_current(task_id, None)
        from app.core.knowledge_sync import touch as touch_knowledge
        touch_knowledge("product_tasks")
    return await get_pipeline(task_id)


PIPELINE_LABELS = {
    "selling_points": "卖点提炼",
    "search": "搜索对标",
    "screening": "当期对标",
    "creator": "达人适配",
    "script": "脚本制作",
}


async def awaiting_queue() -> list[dict]:
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT s.task_id, s.step, p.payload
                    FROM task_pipeline_steps s
                    JOIN product_tasks p ON p.id = s.task_id
                    WHERE s.status = 'awaiting_review'
                    ORDER BY s.updated_at DESC, s.id DESC
                    """
                )
            )
        ).mappings().all()
    result = []
    for row in rows:
        try:
            payload = json.loads(row["payload"])
        except (TypeError, json.JSONDecodeError):
            payload = {}
        step = row["step"]
        result.append(
            {
                "kind": "task",
                "id": row["task_id"],
                "title": payload.get("productName") or "产品任务",
                "detail": f"{PIPELINE_LABELS.get(step, step)} · 待人工确认",
                "action": "去确认",
                "panel": step,
            }
        )
    return result


async def retry_step(user: CurrentUser, task_id: str, step: str) -> dict:
    if step not in STEPS:
        raise ApiError(400, "不支持的流水线步骤。")
    run = await _get_run(task_id)
    if not run:
        raise ApiError(409, "流水线尚未开始。")
    row = await _step_row(task_id, step)
    if not row:
        raise ApiError(404, "找不到该步骤。")
    if row.get("status") == "running":
        raise ApiError(409, "该步骤正在运行，请稍候。")
    index = STEPS.index(step)
    now = timestamp()
    async with session_factory() as session:
        for later in STEPS[index:]:
            await session.execute(
                text(
                    """
                    UPDATE task_pipeline_steps
                    SET status = 'queued', ai_output = NULL, reason = '', actor = '',
                        started_at = NULL, updated_at = :now
                    WHERE task_id = :task_id AND step = :step
                    """
                ),
                {"task_id": task_id, "step": later, "now": now},
            )
        await session.execute(
            text(
                """
                UPDATE task_pipeline_runs
                SET current_step = :step, revision = revision + 1, updated_at = :now
                WHERE task_id = :task_id
                """
            ),
            {"step": step, "task_id": task_id, "now": now},
        )
        await session.commit()
    try:
        await _start_step(user, task_id, step)
    except ApiError:
        pass
    return await get_pipeline(task_id)


async def creator_candidates(user: CurrentUser, task_id: str, limit: int = 5) -> dict:
    task = await load_task(task_id)
    allowed = kinds_for_permissions(await rbac.permissions_for(user.id))
    query = " ".join(
        part
        for part in [
            str(task.get("productName") or ""),
            str(task.get("specification") or ""),
            "抖音 达人 口播 带货",
        ]
        if part
    )
    references = []
    try:
        found = await search_knowledge(query, limit=8, allowed_kinds=allowed, include_counts=False)
        references = [
            {
                "kind": item.get("kind"),
                "title": item.get("title"),
                "content": str(item.get("content") or "")[:600],
            }
            for item in found.get("results") or []
        ]
    except Exception:  # noqa: BLE001 - generation can run on task material alone
        references = []
    approved = set(task.get("approvedBenchmarkIds") or [])
    evidence = {
        "productName": task.get("productName"),
        "specification": task.get("specification"),
        "brief": task.get("brief"),
        "facts": task.get("facts"),
        "approvedBenchmarks": [
            {
                "title": item.get("title"),
                "role": item.get("role"),
                "reason": item.get("reason"),
            }
            for item in task.get("benchmarks") or []
            if item.get("id") in approved
        ],
        "targetCreators": task.get("creators"),
        "references": references,
    }
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "材料：\n" + json.dumps(evidence, ensure_ascii=False)},
        {
            "role": "user",
            "content": (
                "基于产品任务与已采用对标，推荐 3–5 位适合该产品的抖音带货达人候选。"
                "只写推断依据，不编造粉丝数或作品；候选只是建议，不会自动入库。"
                '输出严格 JSON：{"candidates":[{"name":"","summary":"","style":"","category":"",'
                '"platform":"","persona":"","reason":""}]}'
            ),
        },
    ]
    skill_text = await skills_prompt()
    if skill_text:
        messages.insert(1, {"role": "system", "content": skill_text})
    raw = await llm.chat(messages, json_mode=True)
    data = _extract_json(raw)
    raw_candidates = data.get("candidates") if isinstance(data, dict) else None
    candidates = []
    for item in raw_candidates if isinstance(raw_candidates, list) else []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        summary = str(item.get("summary") or "").strip()
        if not name or not summary:
            continue
        candidates.append(
            {
                "name": name[:80],
                "summary": summary[:4000],
                "style": str(item.get("style") or "")[:2000],
                "category": str(item.get("category") or "")[:80],
                "platform": str(item.get("platform") or "抖音")[:40],
                "persona": str(item.get("persona") or "")[:2000],
                "reason": str(item.get("reason") or "")[:4000],
            }
        )
        if len(candidates) >= max(3, min(5, limit)):
            break
    if not candidates:
        raise ApiError(502, "模型没有返回可用的达人候选，请稍后重试。")
    return {"candidates": candidates}