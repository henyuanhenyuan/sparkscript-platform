"""One leased rewrite per script, with transactional version commits and replayable progress."""
import asyncio
import json
import logging
import uuid

from sqlalchemy import text

from app.core.scripts import human_review as review
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch
from app.core.scripts.library import revise
from app.core.scripts.review_agent import rewrite_scope, rewrite_script, verify_rewrite
from app.core.scripts.writing_references import allowed_libraries, prompt_references, scoped_memory, search_sources

workers = set()
log = logging.getLogger(__name__)


async def journal(session, run_id, event, **payload):
    await session.execute(text("""INSERT INTO script_human_rewrite_events(run_id,event,payload)
                                  VALUES (:id,:event,CAST(:body AS jsonb))"""),
                          {"id": run_id, "event": event, "body": json.dumps({"runId": run_id, **payload}, ensure_ascii=False)})


async def finish(session, run_id, status, message, sid, version=None, code=None):
    changed = (await session.execute(text("""UPDATE script_human_rewrites SET status=:status,
        new_version=:version,message=:msg,heartbeat=now() WHERE id=:id AND status='running' RETURNING id"""),
        {"status": status, "version": version, "msg": message, "id": run_id})).scalar()
    if changed:
        await journal(session, run_id, "complete" if status == "done" else "error",
                      scriptId=sid, version=version, message=message, code=code)
    return bool(changed)


async def expire(session, sid):
    stale = (await session.execute(text("""SELECT id FROM script_human_rewrites WHERE script_id=:sid
        AND status='running' AND heartbeat<now()-interval '120 seconds' FOR UPDATE"""), {"sid": sid})).scalars()
    for run_id in stale:
        await finish(session, run_id, "error", "重写进程中断，原版本已保留，可重新发起。", sid, code=503)


async def recover_interrupted_rewrites() -> int:
    async with session_factory.begin() as session:
        rows = (await session.execute(text("""
            SELECT id, script_id FROM script_human_rewrites
            WHERE status = 'running' FOR UPDATE SKIP LOCKED
        """))).mappings().all()
        for row in rows:
            await finish(session, row["id"], "error", "服务已重启，未完成的 AI 重写已中止，可重新发起。", row["script_id"], code=503)
    return len(rows)


def point_snapshot(segments):
    """New research drafts retain the evidence used at generation, even when the task changes."""
    if not any("pointEvidence" in part for part in segments):
        return None
    by_label = {}
    for part in segments:
        for point in part.get("pointEvidence", []):
            quotes = by_label.setdefault(point["label"], [])
            for source in point["quotes"]:
                if source not in quotes:
                    quotes.append(source)
    return [{"label": label, "quotes": quotes} for label, quotes in by_label.items()]


async def rewrite_evidence(session, doc):
    link = (await session.execute(text("""SELECT t.payload,l.source_snapshot FROM research_script_links l
        JOIN product_research t ON t.id=l.task_id WHERE l.script_id=:sid LIMIT 1"""), {"sid": doc["id"]})).mappings().first()
    if link and link["source_snapshot"]:
        return link["source_snapshot"]
    if any(part.get("standardScriptId") for part in doc["segments"]):
        raise ApiError(409, "当前稿件缺少生成时的标准版本，无法定位重写依据。")
    snapshot = point_snapshot(doc["segments"])
    if snapshot is not None:
        return snapshot
    saved = link["payload"] if link else None
    if not saved or saved.get("scriptId") != doc["id"]:
        return []
    urls = {r.get("url") for r in doc["references"] if isinstance(r, dict) and r.get("url")}
    from app.core.research.rankings import analysis_videos
    original_ids = {v["id"] for v in analysis_videos(saved) if v.get("url") in urls}
    return [{"label": p.get("label"), "quotes": [e.get("quote", "") for e in p.get("evidence", [])
             if e.get("videoId") in original_ids][:3]} for p in saved.get("points", [])[:4]]


async def start(sid, version, user, instructions, segment_ids=None):
    instructions = instructions.strip()
    async with session_factory.begin() as session:
        doc = await review.current_for_review(session, sid, version, user)
        await expire(session, sid)
        active = (await session.execute(text("""SELECT r.*, e.payload->'segmentIds' AS requested_ids
            FROM script_human_rewrites r LEFT JOIN script_human_rewrite_events e ON e.run_id=r.id AND e.event='start'
            WHERE r.script_id=:sid AND r.status='running'"""),
                                        {"sid": sid})).mappings().first()
        if active:
            scope = sorted(segment_ids) if segment_ids is not None else None
            active_request = (active["base_version"], active["actor_id"], active["instructions"], active["requested_ids"])
            if active_request == (version, user.id, instructions, scope):
                return active["id"]
            raise ApiError(409, "这份脚本已有重写任务。")
        if doc["status"] == "approved":
            raise ApiError(409, "已定稿的版本无法直接打回，请先编辑生成新版本。")
        locks = (await session.execute(text("SELECT value FROM app_meta WHERE key=:key"),
                                       {"key": "sentence_locks:" + sid})).scalar()
        locked = {item["segmentId"] for item in json.loads(locks or "[]")}
        evidence = await rewrite_evidence(session, doc)
        if isinstance(evidence, dict) and evidence.get("standardScript"):
            locked.update(p["id"] for p in doc["segments"] if p.get("benchmarkBoundary"))
        elif isinstance(evidence, dict) and evidence.get("generationMode") != "candidates" and doc["segments"]:
            locked.update((doc["segments"][0]["id"], doc["segments"][-1]["id"]))
        editable = rewrite_scope(doc["segments"], locked, segment_ids)
        previous = (await session.execute(text("SELECT * FROM script_human_reviews WHERE script_id=:sid AND version=:v"),
                                          {"sid": sid, "v": version})).mappings().first()
        if previous is None:
            review_id = await review.decide_locked(session, doc, user, "reject", instructions)
            reason = instructions
        elif previous["decision"] == "reject" and doc["status"] == "rejected":
            review_id, reason = previous["id"], previous["reason"]
        else:
            raise ApiError(409, "当前审核决定已改变，请刷新。")
        run_id = "script_run_" + uuid.uuid4().hex
        await session.execute(text("""INSERT INTO script_human_rewrites
            (id,script_id,base_version,review_id,actor_id,instructions,status,message)
            VALUES (:id,:sid,:v,:review,:actor,:instructions,'running','正在准备重写。')"""),
            {"id": run_id, "sid": sid, "v": version, "review": review_id, "actor": user.id, "instructions": instructions})
        await journal(session, run_id, "start", scriptId=sid, version=version,
                      segmentIds=sorted(segment_ids) if segment_ids is not None else None,
                      editableSegmentIds=sorted(editable), message="已收取审核意见，正在准备重写。")
    touch("human_return")
    job = asyncio.create_task(_run(run_id, doc, user, reason, instructions, evidence, editable, segment_ids))
    workers.add(job)
    job.add_done_callback(workers.discard)
    return run_id


async def heartbeat(run_id):
    while True:
        await asyncio.sleep(20)
        try:
            async with session_factory.begin() as session:
                result = await session.execute(text("""UPDATE script_human_rewrites SET heartbeat=now()
                    WHERE id=:id AND status='running'"""), {"id": run_id})
                if not result.rowcount:
                    return
        except Exception:  # noqa: BLE001 - keep heartbeating across transient DB errors
            continue


async def _run(run_id, doc, user, reason, instructions, evidence, editable, selected_ids=None):
    sid, version = doc["id"], doc["version"]
    lease = asyncio.create_task(heartbeat(run_id))

    async def progress(stage, message, **data):
        async with session_factory.begin() as session:
            await review.check_access(session, user)
            active = (await session.execute(text("""UPDATE script_human_rewrites SET heartbeat=now(),message=:msg
                WHERE id=:id AND status='running' RETURNING id"""), {"msg": message, "id": run_id})).scalar()
            if not active:
                raise ApiError(409, "重写执行已失效。")
            await journal(session, run_id, "progress", scriptId=sid, stage=stage, message=message, **data)

    try:
        protected = {part["id"] for part in doc["segments"]} - editable
        options = {"selected_ids": selected_ids} if selected_ids is not None else {}
        async with session_factory() as session:
            permissions = await review.check_access(session, user)
        if "memory" in allowed_libraries(permissions):
            product, creator = doc["product"], doc["creator"]
            query = " ".join(filter(None, (product, creator, instructions or reason)))
            try:
                memories = await search_sources("memory", query, ["memory"], product, creator)
            except ApiError as error:
                if error.status < 500:
                    raise
                memories = await scoped_memory(product, creator)
                await progress("references", "记忆向量检索暂不可用，已核对本商品和达人的现行记忆。")
            if memories:
                options["writing_material"] = prompt_references(memories)
                await progress("references", "已准备重写参考。", memoryReferences=len(memories))
        segments = await rewrite_script(doc, reason, instructions, evidence, protected, progress, **options)
        async with session_factory.begin() as session:
            current = await review.current_for_review(session, sid, version, user)
            if current["status"] != "rejected":
                raise ApiError(409, "审核状态已改变，旧重写结果未覆盖新稿。")
            verify_rewrite(current["segments"], segments, editable)
            if not await finish(session, run_id, "done", "新版已保存，等待人工复核。", sid, version + 1):
                raise ApiError(409, "此重写已失效。")
            await revise(session, current, title=current["title"], product=current["product"], creator=current["creator"],
                         segments=segments, author=user.name, summary=f"依据第 {version} 版人工审核意见完成 AI 重写。")
        touch("human_rewrite")
    except (Exception, asyncio.CancelledError) as exc:
        if isinstance(exc, ApiError):
            message, code = exc.message, exc.status
        elif isinstance(exc, asyncio.CancelledError):
            message, code = "服务重启，本次重写已停止。", 503
        else:
            log.exception("Script rewrite %s failed", run_id)
            message, code = "重写暂未完成，请检查模型服务后重试。", 503
        async with session_factory.begin() as session:
            await finish(session, run_id, "error", message, sid, code=code)
    finally:
        lease.cancel()
        await asyncio.gather(lease, return_exceptions=True)


async def exists(sid, run_id):
    async with session_factory() as session:
        return bool((await session.execute(text("SELECT 1 FROM script_human_rewrites WHERE id=:id AND script_id=:sid"),
                                           {"sid": sid, "id": run_id})).scalar())


async def events(sid, run_id, cursor, still_allowed):
    while True:
        if not await still_allowed():
            yield {"event": "error", "data": json.dumps({"code": 403, "message": "会话或操作权限已变更。"})}
            return
        async with session_factory.begin() as session:
            await expire(session, sid)
            rows = (await session.execute(text("""SELECT id,event,payload FROM script_human_rewrite_events
                WHERE run_id=:id AND id>:cursor ORDER BY id LIMIT 100"""), {"id": run_id, "cursor": cursor})).mappings().all()
            status = (await session.execute(text("SELECT status FROM script_human_rewrites WHERE id=:id"), {"id": run_id})).scalar()
        for row in rows:
            cursor = row["id"]
            yield {"id": str(cursor), "event": row["event"], "data": json.dumps(row["payload"], ensure_ascii=False)}
            if row["event"] in ("complete", "error"):
                return
        if not rows and status != "running":
            # The terminal write may have landed between the two reads. Drain it once.
            async with session_factory() as session:
                has_more = (await session.execute(text("""SELECT 1 FROM script_human_rewrite_events
                    WHERE run_id=:id AND id>:cursor LIMIT 1"""), {"id": run_id, "cursor": cursor})).scalar()
            if not has_more:
                return
        if len(rows) < 100:
            await asyncio.sleep(.6)


async def shutdown():
    pending = list(workers)
    for job in pending:
        job.cancel()
    await asyncio.gather(*pending, return_exceptions=True)