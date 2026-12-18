"""Durable progress journal for a run that continues independently of the SSE connection."""

import asyncio
import logging
import uuid
from contextvars import ContextVar

from sqlalchemy import text

from app.core import rbac
from app.core.research import store as store
from app.core.errors import ApiError
from app.core.research.evidence import refresh_discovery, require_stage
from app.core.research.operations import execute_action
from app.core.research.sources import buyin_status
from app.core.research.stages import ResearchProgress
from app.core.research.stream import notify

log = logging.getLogger(__name__)
current_run = ContextVar("research_run", default=None)
workers = set()
TERMINAL = {"completed", "error"}
LABELS = {
    "workflow.stage": "正在继续当前任务。", "workflow.checkpoint": "本环节结果已保存。",
    "source.request": "正在请求数据源", "source.received": "已收到来源报告", "source.verified": "已完成来源校验",
    "evidence.start": "开始核对本次研究的视频原文", "evidence.video": "已分析视频原文", "evidence.rank": "已完成卖点排序",
    "evidence.merge": "正在合并同义卖点", "evidence.ground": "已逐句核对卖点名称与原文", "script.start": "已加载当期人工筛选结果",
    "evidence.merge.retry": "正在重新逐项核对同义卖点",
    "evidence.brief": "正在将卖点和原话整理成写稿要点",
    "evidence.ground.retry": "正在逐条核对原句中的实际片段",
    "speech.start": "正在从原视频提取口播和逐句画面",
    "speech.links.start": "正在原百应窗口核对真实作品链接",
    "speech.links": "已核对原榜作品链接",
    "speech.video": "已完成一条作品的口播检查",
    "script.plan": "已制定检索计划", "script.retrieve": "已检索知识库", "script.tool": "已调用资料工具",
    "script.reason": "正在核对本轮资料",
    "script.references": "已准备送入写稿模型的资料",
    "script.segment": "已生成脚本段落", "script.draft": "已生成脚本初稿", "script.save": "正在写入脚本库",
}


def view(row):
    if row is None:
        return None
    return {"id": row["id"], "taskId": row["task_id"], "action": row["action"], "status": row["status"],
            "revision": row["revision"], "error": row["error"], "createdAt": row["created_at"].isoformat(),
            "finishedAt": row["finished_at"].isoformat() if row["finished_at"] else None}


async def journal(session, row, event, message, **details):
    payload = {**details, "runId": row["id"], "taskId": row["task_id"], "action": row["action"], "message": message}
    await session.execute(text("""
        INSERT INTO research_run_events (run_id,event,payload) VALUES (:id,:event,CAST(:payload AS jsonb))
    """), {"id": row["id"], "event": event, "payload": store.dump(payload)})


async def transition(session, run_id, status, message, **details):
    # A stopped flow must not keep presenting a running state after reconnect or restart.
    if status == "error":
        await session.execute(text("""
            UPDATE product_research t
            SET revision=t.revision+1, updated_at=now(),
                payload=t.payload || jsonb_build_object('revision',t.revision+1,'updatedAt',now(),
                    'flow',(t.payload->'flow') || jsonb_build_object(
                        'status','error','waitReason','error','reason',CAST(:message AS text)))
            FROM research_runs r
            WHERE r.id=:id AND r.action='continue' AND r.status IN ('queued','running')
                AND t.id=r.task_id AND t.payload#>>'{flow,runId}'=r.id
                AND t.payload#>>'{flow,status}'='running'
        """), {"id":run_id, "message":message})
    row = (await session.execute(text("""
        UPDATE research_runs SET status=:status, heartbeat=now(), finished_at=now(), error=:error
        WHERE id=:id AND status IN ('queued','running') RETURNING *
    """), {"id": run_id, "status": status, "error": message if status == "error" else None})).mappings().first()
    if row:
        await journal(session, row, status, message, status=status, **details)
    return bool(row)


async def checkpoint_with_task(session, task):
    execution = current_run.get()
    if not execution:
        return
    run_id, user_id, action, scope = execution
    await require_worker_access(session, user_id, action, scope)
    row = (await session.execute(text("""
        UPDATE research_runs SET revision=:revision,heartbeat=now()
        WHERE id=:id AND status='running' AND revision=:previous RETURNING *
    """), {"id":run_id,"revision":task["revision"],"previous":task["revision"]-1})).mappings().first()
    if not row:
        raise ApiError(409, "任务已更新，无法保存本次口播检查结果，请刷新后重试。")
    await journal(session, row, "progress", "口播原文及逐句切片已保存，正在继续卖点分析。",
                  stage="speech.saved", revision=task["revision"])


async def complete_with_task(session, task):
    execution = current_run.get()
    if not execution:
        return
    run_id, user_id, action, scope = execution
    await require_worker_access(session, user_id, action, scope)
    if action == "continue":
        flow = task.get("flow", {})
        row = (await session.execute(text("""
            UPDATE research_runs SET revision=:rev,heartbeat=now()
            WHERE id=:id AND status='running' AND revision=:previous RETURNING *
        """), {"id":run_id, "previous":task["revision"]-1, "rev":task["revision"]})).mappings().first()
        if not row or flow.get("runId") != run_id:
            raise ApiError(409, "该任务已被更新，请从已保存的环节继续。")
        if flow.get("status") in ("waiting", "completed"):
            await transition(session, run_id, "completed", flow["reason"], revision=task["revision"],
                             step=task["step"], workflowStage=flow["stage"], workflowStatus=flow["status"],
                             waitReason=flow.get("waitReason"), scriptId=task.get("scriptId"))
        else:
            await journal(session, row, "progress", "当前环节已保存。", stage="workflow.checkpoint",
                          workflowStage=task["step"], revision=task["revision"])
        return
    successor_id = None
    if should_resume(task, action) and await has_permissions(user_id, "continue", session=session):
        successor_id = "run_" + uuid.uuid4().hex
    details = {"continuedRunId": successor_id} if successor_id else {}
    if not await transition(session, run_id, "completed", "本次执行已完成。",
                            revision=task["revision"], step=task["step"], scriptId=task.get("scriptId"), **details):
        raise ApiError(409, "本次执行已过期，请刷新研究任务。")
    if successor_id:
        # The completed event and its successor become visible in the same commit.
        next_run, _ = await enqueue(session, successor_id, task["id"], user_id, "continue", task["revision"])
        task["continuedRun"] = next_run


async def has_permissions(user_id, action, scope=(), session=None):
    required = {"task.read", "script.create" if action in ("generate", "rewrite_candidate") else "task.write", *scope}
    if action=="continue":
        required.add("script.create")
    return required.issubset(await rbac.permissions_for(user_id,session))


async def generation_scope(user_id, action, session):
    if action not in ("generate", "rewrite_candidate", "continue"):
        return []
    codes = await rbac.permissions_for(user_id,session)
    if "knowledge.read" not in codes:
        return ["knowledge.apply","script.read"] if "knowledge.apply" in codes and "script.read" in codes else []
    return [code for code in ("knowledge.read","script.read", "memory.read", "creator.read", "hook.read") if code in codes]


async def require_worker_access(session, user_id, action, scope):
    enabled = (await session.execute(text("SELECT is_active FROM users WHERE id=:id FOR SHARE"),
                                     {"id": user_id})).scalar_one_or_none()
    if not enabled or not await has_permissions(user_id, action, scope, session):
        raise ApiError(403, "账号或研究操作权限已变更，本次执行已停止。")


async def recover_interrupted_runs() -> int:
    async with store.session_factory.begin() as session:
        rows = (await session.execute(text("""
            SELECT id FROM research_runs
            WHERE status IN ('queued','running') FOR UPDATE SKIP LOCKED
        """))).scalars().all()
        for run_id in rows:
            await transition(session, run_id, "error", "执行服务已重启，可从当前已保存的研究阶段重试。")
        # Also clear orphaned flow.status='running' rows whose runId is no longer active.
        await session.execute(text("""
            UPDATE product_research t
            SET payload = jsonb_set(
                jsonb_set(
                    jsonb_set(t.payload, '{flow,status}', '"waiting"'::jsonb, true),
                    '{flow,reason}', '"执行服务已重启，可从当前已保存的研究阶段重试。"'::jsonb, true
                ),
                '{flow,waitReason}', '"interrupted"'::jsonb, true
            ),
            updated_at = now()
            WHERE t.payload->>'deletedAt' IS NULL
              AND t.payload#>>'{flow,status}' = 'running'
              AND NOT EXISTS (
                  SELECT 1 FROM research_runs r
                  WHERE r.task_id = t.id AND r.status IN ('queued','running')
              )
        """))
    return len(rows)


async def expire(session, task_id, *, locked=False):
    # Lock before declaring a lease dead, also in multiple API processes.
    if not locked:
        present = (await session.execute(text("""
            SELECT id FROM product_research WHERE id=:task AND payload->>'deletedAt' IS NULL FOR UPDATE
        """), {"task": task_id})).scalar_one_or_none()
        if present is None:
            raise ApiError(404, "找不到该研究任务。")
    rows = (await session.execute(text("""
        SELECT id FROM research_runs WHERE task_id=:task AND status IN ('queued','running')
        AND heartbeat < now() - interval '90 seconds' FOR UPDATE
    """), {"task": task_id})).scalars().all()
    for run_id in rows:
        await transition(session, run_id, "error", "执行服务已中断，可从当前已保存的研究阶段重试。")
    return bool(rows)


def should_resume(task, changed):
    if changed in ("benchmark_carts","benchmark_linked"):
        return False
    flow = task.get("flow") or {}
    step = task["step"]
    if changed == "buyin" and step == "analysis" and not task.get("points") and ResearchProgress.from_task(task).analysis_ready:
        return True
    if step == "complete" or flow.get("status") != "waiting":
        return False
    if step != flow.get("stage"):
        return True
    if changed == "analyze" and step == "benchmarks" and task.get("query") and not task.get("batchPresented"):
        return True
    if changed == "benchmarks" and step == "benchmarks" and flow.get("waitReason") == "evidence":
        return len(task["benchmarks"]) >= task["candidateCount"]
    return False


async def resume_after_input(task, user, *, changed=None, authorization=False):
    if authorization:
        async with store.session_factory.begin() as session:
            if await expire(session, task["id"]):
                task = await store.read(task["id"])
        flow = task.get("flow") or {}
        if task["step"] != "buyin" or flow.get("status") in ("running", "completed"):
            return task
        from app.core.research import sources as research_sources
        source = await research_sources.buyin_status(task)
        if not source["ready"]:
            raise research_sources.BuyinSourceUnavailable(503, source["reason"])
    elif not should_resume(task, changed):
        return task
    if await has_permissions(user.id, "continue"):
        for attempt in range(2):
            try:
                continued = await start(task["id"], "continue", task["revision"], user)
                return {**task, "continuedRun": continued}
            except ApiError as exc:
                if exc.status != 409:
                    raise
                if authorization:
                    raise
                if attempt == 0 and "任务已更新" in exc.message:
                    task = await store.read(task["id"])
                    if should_resume(task, changed):
                        continue
                break
    return task


async def enqueue(session, run_id, task_id, user_id, action, revision, ranking_metric=None, generation=None):
    row = (await session.execute(text("""
        INSERT INTO research_runs (id,task_id,user_id,action,revision,status)
        VALUES (:id,:task,:user,:action,:revision,'queued') RETURNING *
    """), {"id":run_id, "task":task_id, "user":user_id, "action":action, "revision":revision})).mappings().one()
    scope = await generation_scope(user_id, action, session)
    await journal(session, row, "start", "执行请求已保存。", status="queued", scope=scope,
                  **({"rankingMetric": ranking_metric} if ranking_metric else {}), **(generation or {}))
    return view(row), scope


def dispatch(queued, user, scope, ranking_metric=None,
             candidate_count=None, candidate_id=None, candidate_reason=None):
    worker = asyncio.create_task(run(queued["id"], queued["taskId"], queued["action"], queued["revision"],
                                     user, scope, ranking_metric,
                                     candidate_count, candidate_id, candidate_reason))
    workers.add(worker)
    worker.add_done_callback(workers.discard)


async def start(task_id, action, revision, user, *, ranking_metric=None,
                benchmark_ids=None, candidate_count=None, candidate_id=None,
                candidate_reason=None, auto_mode=False):
    run_id = "run_" + uuid.uuid4().hex
    if action == "generate":
        generation = {"benchmarkIds": benchmark_ids, "candidateCount": candidate_count}
    elif action == "rewrite_candidate":
        generation = {"candidateId": candidate_id, "candidateReason": candidate_reason}
    else:
        generation = None
    # Probe outside the task lock. Active-run replay and stale revisions still take precedence.
    source = None
    if action == "buyin":
        product = await store.task_product(task_id)
        if ranking_metric:
            product["requestedRankingMetric"] = ranking_metric
        source = await buyin_status(product)
    async with store.session_factory.begin() as session:
        task = await store.lock_task(session, task_id)
        if await expire(session, task_id, locked=True) and task["revision"] == revision:
            # This transaction only changed the stopped worker's status. The caller's evidence is current.
            task = await store.lock_task(session, task_id)
            revision = task["revision"]
        active = (await session.execute(text("""
            SELECT r.*, (SELECT e.payload FROM research_run_events e WHERE e.run_id=r.id AND e.event='start'
                         ORDER BY e.id LIMIT 1) AS start_payload
            FROM research_runs r WHERE task_id=:task AND status IN ('queued','running')
        """), {"task": task_id})).mappings().first()
        if active:
            if action in ("continue", "benchmarks") and active["action"] == "benchmark_speech":
                if revision != task["revision"]:
                    raise ApiError(409, "任务已更新，请刷新后重试。")
                # Manual review wins over a long background transcript extraction.
                await transition(session, active["id"], "error",
                                 "已按新的人工操作继续，未完成的对标口播提取已停止。")
                await store._update(session, task)
                revision = task["revision"]
            else:
                prior = active["start_payload"] or {}
                if (active["user_id"] == user.id and active["action"] == action and (active["revision"] == revision or action == "continue")
                        and (not ranking_metric or ranking_metric == prior.get("rankingMetric"))
                        and (generation is None or all(prior.get(key) == value for key, value in generation.items()))):
                    return view(active)
                raise ApiError(409, "该研究已有正在执行的操作，请等待完成。")
        if revision != task["revision"]:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        if auto_mode and not task.get("autoMode"):
            task["autoMode"] = True
            await store._update(session, task)
            revision = task["revision"]
        refresh_discovery(task)
        if action != "continue":
            require_stage(task, {"analyze": "analysis", "generate": "script", "rewrite_candidate": "script"}.get(action, action))
        if source is not None and not source["ready"]:
            raise ApiError(503 if source["mode"] == "unavailable" else 409, source["reason"])
        if action == "generate":
            if candidate_count is None:
                raise ApiError(422, "请先生成脚本候选并指定候选数量。")
            from app.core.research.script_candidates import (
                MAX_CANDIDATE_COUNT,
                MIN_CANDIDATE_COUNT,
                selected_candidate_benchmarks,
            )
            if not MIN_CANDIDATE_COUNT <= candidate_count <= MAX_CANDIDATE_COUNT:
                raise ApiError(422, "候选数量必须在 1–5 份之间。")
            selected = [video["id"] for video in selected_candidate_benchmarks(task)]
            if (not benchmark_ids or len(benchmark_ids) != len(set(benchmark_ids))
                    or set(benchmark_ids) != set(selected)):
                raise ApiError(409, "本次使用的对标已变化，请刷新后重试。")
        elif action == "rewrite_candidate":
            if not candidate_id:
                raise ApiError(422, "请指定要重写的候选。")
            if not (task.get("scriptCandidateBatch") or {}).get("candidates"):
                raise ApiError(409, "当前没有可重写的候选，请先生成候选。")
        queued, scope = await enqueue(session, run_id, task_id, user.id, action, revision, ranking_metric, generation)
    dispatch(queued, user, scope, ranking_metric,
             candidate_count, candidate_id, candidate_reason)
    return queued


async def progress(run_id, stage, payload):
    async with store.session_factory.begin() as session:
        row = (await session.execute(text("""
            UPDATE research_runs r SET heartbeat=now() FROM product_research t
            WHERE r.id=:id AND r.status='running' AND t.id=r.task_id AND r.revision=t.revision RETURNING r.*
        """), {"id": run_id})).mappings().first()
        if not row:
            raise ApiError(409, "任务已更新或本次执行已结束，请刷新后重试。")
        await require_worker_access(session, row["user_id"], row["action"], current_run.get()[3])
        await journal(session, row, "progress", LABELS.get(stage, "已更新执行进度。"), **payload, stage=stage)
    notify(run_id)


async def heartbeat(run_id):
    while True:
        await asyncio.sleep(15)
        try:
            async with store.session_factory.begin() as session:
                await session.execute(text("UPDATE research_runs SET heartbeat=now() WHERE id=:id AND status='running'"),
                                      {"id": run_id})
        except Exception:  # noqa: BLE001 - keep heartbeating across transient DB errors
            continue


async def run(run_id, task_id, action, revision, user, scope, ranking_metric=None,
              candidate_count=None, candidate_id=None, candidate_reason=None):
    token = current_run.set((run_id, user.id, action, scope))
    lease = asyncio.create_task(heartbeat(run_id))
    try:
        async with store.session_factory.begin() as session:
            await require_worker_access(session, user.id, action, scope)
            changed = (await session.execute(text("""
                UPDATE research_runs SET status='running',heartbeat=now() WHERE id=:id AND status='queued' RETURNING id
            """), {"id": run_id})).scalar_one_or_none()
        if not changed:
            return
        async def report(stage, payload):
            await progress(run_id, stage, payload)
        if action == "continue":
            from app.core.research.flow import advance
            await advance(task_id, revision, user, run_id, execute_action, report)
            return
        options = {"ranking_metric": ranking_metric}
        if candidate_count is not None:
            options["candidate_count"] = candidate_count
        if candidate_id:
            options["candidate_id"] = candidate_id
            options["candidate_reason"] = candidate_reason or ""
        task = await execute_action(task_id, action, revision, user, report, **options)
        if queued := task.get("continuedRun"):
            try:
                successor = await owned(task_id, queued["id"], user.id)
                dispatch(queued, user, successor["scope"])
            except BaseException:
                try:
                    async with store.session_factory.begin() as session:
                        await transition(session, queued["id"], "error", "后续任务派发中断，请从当前研究阶段重试。")
                except Exception:  # noqa: BLE001
                    pass
                raise
            return
        # Already-generated scripts have no task mutation to attach the terminal event to.
        async with store.session_factory.begin() as session:
            await transition(session, run_id, "completed", "本次执行已完成。",
                             revision=task["revision"], step=task["step"], scriptId=task.get("scriptId"))
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, ApiError):
            message = exc.message
        elif isinstance(exc, asyncio.CancelledError):
            message = "执行服务正在重启，可从已保存的研究阶段重试。"
        else:
            log.exception("Research run %s failed", run_id)
            message = "执行失败，请检查本地服务后重试。"
        async with store.session_factory.begin() as session:
            await transition(session, run_id, "error", message, code=getattr(exc, "status", 503))
    finally:
        notify(run_id)
        lease.cancel()
        await asyncio.gather(lease, return_exceptions=True)
        current_run.reset(token)


async def shutdown():
    pending = list(workers)
    for worker in pending:
        worker.cancel()
    await asyncio.gather(*pending, return_exceptions=True)


async def active(task_id, user_id):
    async with store.session_factory.begin() as session:
        await expire(session, task_id)
        row = (await session.execute(text("""
            SELECT * FROM research_runs WHERE task_id=:task AND user_id=:user ORDER BY created_at DESC,id LIMIT 1
        """), {"task": task_id, "user": user_id})).mappings().first()
        recent = view(row)
        return {"run": recent if recent and recent["status"] not in TERMINAL else None, "recent": recent}


async def owned(task_id, run_id, user_id):
    async with store.session_factory() as session:
        row = (await session.execute(text("""
            SELECT r.*, (SELECT e.payload->'scope' FROM research_run_events e WHERE e.run_id=r.id
                AND e.event='start' ORDER BY e.id LIMIT 1) AS scope FROM research_runs r
            JOIN product_research t ON t.id=r.task_id AND t.payload->>'deletedAt' IS NULL
            WHERE r.task_id=:task AND r.id=:id AND r.user_id=:user
        """), {"task": task_id, "id": run_id, "user": user_id})).mappings().first()
    if not row:
        raise ApiError(404, "找不到此执行记录。")
    return {**view(row), "scope": row["scope"] or []}
