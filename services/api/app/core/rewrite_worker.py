import asyncio
import hashlib
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.audit import output_hash, validate_receipt
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.memories import memories_for_script
from app.core.model_settings import worker_model_config
from app.core.product_gate import script_rewrite_fence
from app.core.review_decisions import recent_rejections
from app.core.rewrite_failure import FAILURE_MESSAGES, MANUALLY_RETRYABLE, STOPS_IMMEDIATELY
from app.core.scripts.actions import save_revision, timestamp
from app.core.scripts.repo import WORKFLOW_RULES, detail, load_script

SERVICE_USER = CurrentUser(
    id="automatic-rewrite-service", email="", name="自动改稿", roles=[]
)
LEASE_MS = 120_000
PROGRESS_LABELS = {
    "local_generation": "本地生成中",
    "local_review": "本地初审中",
    "local_revision": "本地返修中",
    "local_audit": "本地终审中",
    "codex_review": "Codex审核中（本轮仅一次）",
    "saving": "审核通过，保存并核对中",
}


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4()}"


def _now_ms() -> int:
    return int(datetime.now(timezone.utc).timestamp() * 1000)


async def _worker_seen() -> None:
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO app_meta (key, value) VALUES ('rewrite_worker_seen', :value)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """
            ),
            {"value": str(_now_ms())},
        )
        await session.commit()


async def _lease_job(session, script_id: str, lease_token: str) -> dict:
    row = (
        await session.execute(
            text(
                """
                SELECT * FROM rewrite_jobs
                WHERE script_id = :sid AND status = 'running'
                  AND lease_token = :token AND lease_until > :now
                """
            ),
            {"sid": script_id, "token": lease_token, "now": _now_ms()},
        )
    ).mappings().first()
    if not row:
        raise ApiError(409, "改稿任务已被接续，请重新领取。")
    return dict(row)


async def _tasks_for(script_id: str) -> list[dict]:
    async with session_factory() as session:
        payloads = (
            await session.execute(text("SELECT payload FROM product_tasks ORDER BY updated_at, id"))
        ).scalars().all()
    tasks = []
    for payload in payloads:
        try:
            task = json.loads(payload)
        except json.JSONDecodeError:
            continue
        if script_id in (task.get("scriptIds") or []):
            tasks.append(task)
    return tasks


def _reference_structure(tasks: list[dict]) -> list[dict]:
    items = []
    for task in tasks:
        approved = set(task.get("approvedBenchmarkIds") or [])
        for bench in task.get("benchmarks") or []:
            if bench.get("id") in approved and bench.get("structure"):
                items.append(
                    {
                        "benchmarkId": bench["id"],
                        "title": bench.get("title", ""),
                        "structure": bench["structure"],
                    }
                )
    return items


def _rejection_guidance(tasks: list[dict]) -> list[dict]:
    items = []
    for task in tasks:
        latest = {judgment.get("benchmarkId"): judgment for judgment in task.get("benchmarkJudgments") or []}
        for benchmark_id, judgment in latest.items():
            if judgment.get("verdict") == "rejected" and (judgment.get("reason") or "").strip():
                items.append({"benchmarkId": benchmark_id, "reason": judgment["reason"]})
    return items


async def _knowledge_references(script: dict, bundle: dict) -> list[dict]:
    from app.core.knowledge import search_knowledge

    reasons = " ".join(
        str(item.get("reason") or "")[:120]
        for item in bundle.get("feedback") or []
        if item.get("status") == "submitted"
    )[:600]
    query = f"{script.get('product') or ''} {script.get('creator') or ''} {reasons}".strip()
    if not query:
        return []
    try:
        found = await search_knowledge(
            query,
            limit=8,
            allowed_kinds=["collection", "creator", "hook", "rule", "standard", "method", "case", "feedback", "script", "task"],
            include_counts=False,
        )
    except Exception:  # noqa: BLE001 - retrieval is best effort; rewriting still runs on the bundle
        return []
    return [
        {"kind": item.get("kind"), "title": item.get("title"), "content": str(item.get("content") or "")[:600]}
        for item in found.get("results") or []
    ]


async def claim(wait_seconds: int = 20) -> dict:
    await _worker_seen()
    deadline = _now_ms() + wait_seconds * 1000
    while True:
        now = _now_ms()
        async with session_factory() as session:
            await session.execute(
                text(
                    """
                    UPDATE rewrite_jobs
                    SET status = 'idle', lease_token = NULL, lease_until = 0
                    WHERE status != 'idle' AND NOT EXISTS (
                        SELECT 1 FROM feedback f JOIN scripts s ON s.id = f.script_id
                        WHERE f.script_id = rewrite_jobs.script_id
                          AND f.status = 'submitted' AND s.status != 'rejected'
                    )
                    """
                )
            )
            timed_out = (
                await session.execute(
                    text(
                        """
                        UPDATE rewrite_jobs
                        SET status = 'failed', lease_token = NULL, lease_until = 0,
                            last_error = '接单程序多次中断，反馈已保留。', updated_at = :updated_at
                        WHERE status = 'running' AND lease_until < :now AND attempts >= 3
                        RETURNING script_id
                        """
                    ),
                    {"now": now, "updated_at": timestamp()},
                )
            ).scalars().all()
            for failed_sid in timed_out:
                script_ver = (
                    await session.execute(
                        text("SELECT version FROM scripts WHERE id = :sid"),
                        {"sid": failed_sid},
                    )
                ).scalar_one_or_none()
                if script_ver is None:
                    continue
                pending_fids = [
                    str(item)
                    for item in (
                        await session.execute(
                            text(
                                """
                                SELECT id FROM feedback
                                WHERE script_id = :sid AND status = 'submitted'
                                """
                            ),
                            {"sid": failed_sid},
                        )
                    ).scalars().all()
                ]
                await session.execute(
                    text(
                        """
                        INSERT INTO app_meta (key, value) VALUES (:key, :value)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                        """
                    ),
                    {
                        "key": f"rewrite_failure:{failed_sid}",
                        "value": json.dumps(
                            {
                                "reason": "generation_failed",
                                "version": int(script_ver),
                                "feedbackIds": pending_fids,
                                "at": timestamp(),
                            },
                            ensure_ascii=False,
                        ),
                    },
                )
            lease_token = _uid("lease")
            job = (
                await session.execute(
                    text(
                        """
                        UPDATE rewrite_jobs
                        SET status = 'running', lease_token = :token, lease_until = :until,
                            attempts = attempts + 1, updated_at = :updated_at
                        WHERE script_id = (
                            SELECT j.script_id FROM rewrite_jobs j
                            JOIN scripts s ON s.id = j.script_id
                            WHERE s.status != 'rejected' AND j.attempts < 3
                              AND j.available_at <= :now
                              AND (
                                  j.status = 'queued'
                                  OR (j.status = 'running' AND j.lease_until < :now)
                              )
                              AND EXISTS (
                                  SELECT 1 FROM feedback
                                  WHERE script_id = j.script_id AND status = 'submitted'
                              )
                            ORDER BY j.updated_at, j.script_id LIMIT 1
                            FOR UPDATE OF j SKIP LOCKED
                        )
                        AND (status = 'queued' OR lease_until < :now)
                        RETURNING script_id
                        """
                    ),
                    {
                        "token": lease_token,
                        "until": now + LEASE_MS,
                        "updated_at": timestamp(),
                        "now": now,
                    },
                )
            ).mappings().first()
            await session.commit()

        if job:
            script_id = str(job["script_id"])
            try:
                bundle = await detail(script_id, SERVICE_USER)
                try:
                    await script_rewrite_fence(bundle["script"])
                except ApiError as error:
                    async with session_factory() as session:
                        await session.execute(
                            text(
                                """
                                UPDATE rewrite_jobs
                                SET status = 'queued', lease_token = NULL, lease_until = 0,
                                    attempts = 0, available_at = :later, last_error = :message
                                WHERE script_id = :sid AND lease_token = :token
                                """
                            ),
                            {
                                "later": _now_ms() + 30_000,
                                "message": error.message,
                                "sid": script_id,
                                "token": lease_token,
                            },
                        )
                        await session.commit()
                    await asyncio.sleep(1)
                    if _now_ms() >= deadline:
                        break
                    continue
                feedback_ids = [
                    item["id"] for item in bundle["feedback"] if item["status"] == "submitted"
                ][:50]
                task_payloads = await _tasks_for(script_id)
                bound_task_id = None
                for payload in task_payloads:
                    if script_id in (payload.get("scriptIds") or []):
                        bound_task_id = payload.get("id")
                        break
                if bound_task_id is None and task_payloads:
                    bound_task_id = task_payloads[0].get("id")
                model_cfg = await worker_model_config()
                return {
                    "job": {
                        "scriptId": script_id,
                        "leaseToken": lease_token,
                        "leaseUntil": now + LEASE_MS,
                    },
                    "bundle": bundle,
                    "tasks": task_payloads,
                    "referenceStructure": _reference_structure(task_payloads),
                    "rejectionGuidance": _rejection_guidance(task_payloads),
                    "memories": await memories_for_script(
                        str(bundle["script"].get("product") or ""),
                        str(bundle["script"].get("creator") or ""),
                    ),
                    "knowledgeReferences": await _knowledge_references(bundle["script"], bundle),
                    "feedbackIds": feedback_ids,
                    "rules": WORKFLOW_RULES,
                    "model": model_cfg["chatModel"],
                    "modelConfig": model_cfg,
                    "negativeConstraints": await recent_rejections(
                        limit=8, target_id=bound_task_id
                    ),
                }
            except Exception:
                async with session_factory() as session:
                    await session.execute(
                        text(
                            """
                            UPDATE rewrite_jobs
                            SET status = 'queued', lease_token = NULL, lease_until = 0,
                                attempts = GREATEST(attempts - 1, 0), updated_at = :updated_at
                            WHERE script_id = :sid AND lease_token = :token
                            """
                        ),
                        {"sid": script_id, "token": lease_token, "updated_at": timestamp()},
                    )
                    await session.commit()
                raise

        if _now_ms() >= deadline:
            break
        await asyncio.sleep(1)
    return {"job": None}


async def resume(payload: dict) -> dict:
    await _worker_seen()
    script = await load_script(payload["scriptId"])
    if script["version"] != payload["expectedVersion"] or script["status"] == "rejected":
        raise ApiError(409, "稿件状态已变化，不恢复旧任务。")
    await script_rewrite_fence(script)
    async with session_factory() as session:
        pending = (
            await session.execute(
                text(
                    """
                    SELECT id FROM feedback
                    WHERE script_id = :sid AND status = 'submitted'
                    """
                ),
                {"sid": payload["scriptId"]},
            )
        ).scalars().all()
    pending_ids = sorted(str(item) for item in pending)
    if pending_ids != sorted(set(payload["feedbackIds"])):
        raise ApiError(409, "反馈集合已变化，请重新核对。")
    reason_hash = hashlib.sha256(payload["reason"].encode("utf-8")).hexdigest()
    recovery_key = f"rewrite_resumed:{payload['scriptId']}:{payload['expectedVersion']}:{reason_hash}"
    mark = f"已修复后续接：{_uid('resume')}"
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE rewrite_jobs
                SET status = 'queued', attempts = 0, available_at = 0,
                    last_error = :mark, updated_at = :now
                WHERE script_id = :sid AND status = 'failed'
                  AND NOT EXISTS (SELECT 1 FROM app_meta WHERE key = :recovery_key)
                  AND EXISTS (
                      SELECT 1 FROM scripts
                      WHERE id = :sid AND version = :version AND status != 'rejected'
                  )
                """
            ),
            {
                "mark": mark,
                "now": timestamp(),
                "sid": payload["scriptId"],
                "recovery_key": recovery_key,
                "version": payload["expectedVersion"],
            },
        )
        if result.rowcount:
            await session.execute(
                text(
                    """
                    INSERT INTO app_meta (key, value)
                    SELECT :key, :value FROM rewrite_jobs
                    WHERE script_id = :sid AND last_error = :mark
                    """
                ),
                {
                    "key": recovery_key,
                    "value": json.dumps(
                        {
                            "reason": payload["reason"],
                            "feedbackIds": pending_ids,
                            "at": timestamp(),
                        },
                        ensure_ascii=False,
                    ),
                    "sid": payload["scriptId"],
                    "mark": mark,
                },
            )
        await session.commit()
    if not result.rowcount:
        raise ApiError(409, "任务不在失败状态，或同一修复原因已经续接过。")
    return {"queued": True, "scriptId": payload["scriptId"], "version": script["version"]}


async def progress(payload: dict) -> dict:
    await _worker_seen()
    async with session_factory() as session:
        await _lease_job(session, payload["scriptId"], payload["leaseToken"])
        await session.execute(
            text(
                """
                UPDATE rewrite_jobs SET last_error = :label, updated_at = :now
                WHERE script_id = :sid AND status = 'running' AND lease_token = :token
                """
            ),
            {
                "label": PROGRESS_LABELS[payload["phase"]],
                "now": timestamp(),
                "sid": payload["scriptId"],
                "token": payload["leaseToken"],
            },
        )
        await session.commit()
    return {"ok": True}


async def heartbeat(payload: dict) -> dict:
    await _worker_seen()
    now = _now_ms()
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE rewrite_jobs SET lease_until = :until, updated_at = :now
                WHERE script_id = :sid AND status = 'running'
                  AND lease_token = :token AND lease_until > :now_ms
                """
            ),
            {
                "until": now + LEASE_MS,
                "now": timestamp(),
                "sid": payload["scriptId"],
                "token": payload["leaseToken"],
                "now_ms": now,
            },
        )
        await session.commit()
    if not result.rowcount:
        raise ApiError(409, "改稿任务已被接续。")
    return {"ok": True}


async def _release_job(script_id: str, lease_token: str) -> None:
    async with session_factory() as session:
        await session.execute(
            text(
                """
                UPDATE rewrite_jobs
                SET status = CASE WHEN EXISTS (
                        SELECT 1 FROM feedback
                        WHERE script_id = :sid AND status = 'submitted'
                    ) THEN 'queued' ELSE 'idle' END,
                    lease_token = NULL, lease_until = 0, attempts = 0,
                    available_at = 0, last_error = NULL, updated_at = :now
                WHERE script_id = :sid AND lease_token = :token
                """
            ),
            {"sid": script_id, "token": lease_token, "now": timestamp()},
        )
        await session.commit()


async def complete(payload: dict) -> dict:
    await _worker_seen()
    revision = payload["revision"]
    script_id = payload["scriptId"]
    if revision.get("scriptId") != script_id or revision.get("reviewId") or not revision.get("feedbackIds"):
        raise ApiError(400, "只能修改本次领取的稿件。")
    audit = validate_receipt(payload["audit"])
    expected = output_hash(
        script_id, revision["expectedVersion"], revision["feedbackIds"], revision["segments"]
    )
    if audit["outputHash"] != expected:
        raise ApiError(400, "审核记录不属于本次稿件内容或反馈版本。")

    persisted = await load_script(script_id)
    if persisted["version"] == revision["expectedVersion"] + 1:
        stored = (persisted.get("aiCheck") or {}).get("audit") or {}
        if stored.get("outputHash") == audit["outputHash"] and persisted["segments"] == revision["segments"]:
            ids = revision["feedbackIds"]
            placeholders = ", ".join(f":fid{index}" for index in range(len(ids)))
            async with session_factory() as session:
                unresolved = (
                    await session.execute(
                        text(
                            f"SELECT id FROM feedback WHERE id IN ({placeholders}) AND status != 'resolved'"
                        ),
                        {f"fid{index}": value for index, value in enumerate(ids)},
                    )
                ).first()
            if not unresolved:
                await _release_job(script_id, payload["leaseToken"])
                return {"script": persisted, "idempotent": True}

    async with session_factory() as session:
        await _lease_job(session, script_id, payload["leaseToken"])
    result = await save_revision(SERVICE_USER, revision, audit)
    await _release_job(script_id, payload["leaseToken"])
    return result


async def fail(payload: dict) -> dict:
    await _worker_seen()
    script_id = payload["scriptId"]
    async with session_factory() as session:
        job = await _lease_job(session, script_id, payload["leaseToken"])

    failure_version = payload.get("expectedVersion")
    if not failure_version:
        failure_version = (await load_script(script_id))["version"]
    failure_ids = payload.get("feedbackIds")
    if not failure_ids:
        async with session_factory() as session:
            failure_ids = [
                str(item)
                for item in (
                    await session.execute(
                        text(
                            """
                            SELECT id FROM feedback
                            WHERE script_id = :sid AND status = 'submitted'
                            """
                        ),
                        {"sid": script_id},
                    )
                ).scalars().all()
            ]
    now = timestamp()
    message = FAILURE_MESSAGES[payload["reason"]]
    detail = payload.get("detail")
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO app_meta (key, value) VALUES (:key, :value)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """
            ),
            {
                "key": f"rewrite_failure:{script_id}",
                "value": json.dumps(
                    {
                        "reason": payload["reason"],
                        "version": failure_version,
                        "feedbackIds": failure_ids,
                        "at": now,
                    },
                    ensure_ascii=False,
                ),
            },
        )
        if payload.get("candidate") and payload.get("expectedVersion"):
            await session.execute(
                text(
                    """
                    INSERT INTO app_meta (key, value)
                    SELECT 'pending_audit:' || id || ':' || version, :value
                    FROM scripts WHERE id = :sid AND version = :version
                    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                    """
                ),
                {
                    "value": json.dumps(
                        {
                            "segments": payload["candidate"],
                            "reason": detail or message,
                            "phase": payload["reason"],
                            "feedbackIds": failure_ids,
                            "at": now,
                        },
                        ensure_ascii=False,
                    ),
                    "sid": script_id,
                    "version": payload["expectedVersion"],
                },
            )
        stopped = int(job["attempts"]) >= 3 or payload["reason"] in STOPS_IMMEDIATELY
        await session.execute(
            text(
                """
                UPDATE rewrite_jobs
                SET status = :status, lease_token = NULL, lease_until = 0,
                    available_at = :later, last_error = :message, updated_at = :now
                WHERE script_id = :sid AND lease_token = :token
                """
            ),
            {
                "status": "failed" if stopped else "queued",
                "later": _now_ms() + 10_000,
                "message": f"{message} {detail}" if detail else message,
                "now": now,
                "sid": script_id,
                "token": payload["leaseToken"],
            },
        )
        await session.commit()
    return {"ok": True, "retry": not stopped}


def employee_retry_key(script_id: str, state: dict) -> str:
    payload = json.dumps(
        {
            "reason": state["reason"],
            "version": state["version"],
            "feedbackIds": sorted(state["feedbackIds"]),
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"employee_retry:{script_id}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


async def retry(user: CurrentUser, script_id: str, expected_version: int) -> dict:
    script = await load_script(script_id)
    if script["version"] != expected_version or script["status"] == "rejected":
        raise ApiError(409, "稿件已变化，请先同步当前稿。")
    await script_rewrite_fence(script)

    failure_key = f"rewrite_failure:{script_id}"
    async with session_factory() as session:
        raw = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"), {"key": failure_key}
            )
        ).scalar_one_or_none()
        pending = (
            await session.execute(
                text(
                    """
                    SELECT id FROM feedback
                    WHERE script_id = :sid AND status = 'submitted'
                    """
                ),
                {"sid": script_id},
            )
        ).scalars().all()
    if not raw:
        raise ApiError(409, "请先处理具体审核意见或资料缺口；不会重复调用终审。")
    try:
        state = json.loads(raw)
    except json.JSONDecodeError:
        state = None
    if not state or state.get("reason") not in MANUALLY_RETRYABLE:
        raise ApiError(409, "请先处理具体审核意见或资料缺口；不会重复调用终审。")
    pending_ids = sorted(str(item) for item in pending)
    if (
        state.get("version") != script["version"]
        or not pending_ids
        or sorted(state.get("feedbackIds") or []) != pending_ids
    ):
        raise ApiError(409, "反馈集合已变化，请同步后继续。")

    key = employee_retry_key(script_id, state)
    mark = _uid("employee_retry")
    now = timestamp()
    placeholders = ", ".join(f":rid{index}" for index in range(len(pending_ids)))
    params = {
        "mark": mark,
        "now": now,
        "sid": script_id,
        "version": script["version"],
        "key": key,
        "failure_key": failure_key,
        "failure_value": raw,
        "count": len(pending_ids),
        **{f"rid{index}": value for index, value in enumerate(pending_ids)},
    }
    async with session_factory() as session:
        result = await session.execute(
            text(
                f"""
                UPDATE rewrite_jobs
                SET status = 'queued', attempts = 0, available_at = 0,
                    last_error = :mark, updated_at = :now
                WHERE script_id = :sid AND status = 'failed'
                  AND NOT EXISTS (SELECT 1 FROM app_meta WHERE key = :key)
                  AND EXISTS (
                      SELECT 1 FROM scripts
                      WHERE id = :sid AND version = :version AND status != 'rejected'
                  )
                  AND EXISTS (
                      SELECT 1 FROM app_meta WHERE key = :failure_key AND value = :failure_value
                  )
                  AND (
                      SELECT count(*) FROM feedback
                      WHERE script_id = :sid AND status = 'submitted'
                  ) = :count
                  AND NOT EXISTS (
                      SELECT 1 FROM feedback
                      WHERE script_id = :sid AND status = 'submitted'
                        AND id NOT IN ({placeholders})
                  )
                """
            ),
            params,
        )
        if result.rowcount:
            await session.execute(
                text(
                    """
                    INSERT INTO app_meta (key, value)
                    SELECT :key, :value FROM rewrite_jobs
                    WHERE script_id = :sid AND last_error = :mark
                    """
                ),
                {
                    "key": key,
                    "value": json.dumps({"by": user.name, "at": now}, ensure_ascii=False),
                    "sid": script_id,
                    "mark": mark,
                },
            )
        await session.commit()
    if not result.rowcount:
        raise ApiError(409, "任务已恢复或本轮已重试，请先核对失败原因。")
    return {"queued": True, "scriptId": script_id}