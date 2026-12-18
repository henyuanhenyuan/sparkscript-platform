"""Transaction boundaries shared by the HTTP workflow and agent results."""

import json
import uuid
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import text

from app.core import knowledge_sync
from app.core.scripts.benchmark import suggest_quotes
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.research.evidence import (
    CHINA,
    current_step,
    independent_materials,
    lead_format_summary,
    refresh_discovery,
    refresh_query,
    summarize,
    window,
)
from app.core.research.policy import settlement_preview_allowed
from app.core.research.rankings import analysis_basis, analysis_videos
from app.core.research.stages import ResearchProgress


def timestamp():
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def candidate_input_hash(task: dict) -> str:
    chosen = task.get("generationBenchmarkIds")
    accepted = set(task.get("acceptedIds") or [])
    ids = sorted(accepted if chosen is None else [vid for vid in accepted if vid in chosen])
    points = [{
        "label": point.get("label"),
        "quotes": sorted(entry.get("quote") for entry in point.get("evidence") or []
                         if entry.get("field") == "transcript" and entry.get("quote")),
    } for point in (task.get("points") or [])[:3]]
    mode = "ai" if task.get("creatorMode") == "ai" else "library"
    profile = task.get("aiCreator") if mode == "ai" and isinstance(task.get("aiCreator"), dict) else None
    if mode == "ai":
        all_tags = [str(tag) for tag in (profile or {}).get("tags") or []]
        selected = (profile or {}).get("selectedTags")
        style = sorted(str(tag) for tag in (selected if isinstance(selected, list) else all_tags))
        creator_id = None
        creator_name = str((profile or {}).get("name") or "")
        ai_profile = {"name": creator_name, "style": str((profile or {}).get("style") or ""),
                      "tags": sorted(all_tags), "selectedTags": style,
                      "sourceVideoIds": sorted(str(item) for item in (profile or {}).get("sourceVideoIds") or [])}
    else:
        style = sorted((item.get("label"), item.get("source")) for item in task.get("creatorStyleTags") or []
                       if isinstance(item, dict) and item.get("label"))
        creator_id = task.get("creatorId")
        creator_name = task.get("creatorName") or task.get("creator")
        ai_profile = None
    identity = {
        "benchmarkIds": ids,
        "creatorMode": mode,
        "creatorId": creator_id,
        "creatorName": creator_name,
        "styleTags": style,
        "aiCreator": ai_profile,
        "productName": task.get("productName"),
        "category": task.get("category"),
        "points": points,
        "sourceFrameVersion": 1,
    }
    return sha256(dump(identity).encode()).hexdigest()


def candidate_batch_stale(task: dict) -> bool:
    batch = task.get("scriptCandidateBatch")
    return bool(isinstance(batch, dict) and batch.get("inputHash")
                and batch["inputHash"] != candidate_input_hash(task))


def public(task: dict, *, include_report_details: bool = True) -> dict:
    # Library IDs and titles can originate in a narrower RBAC scope than task.read.
    result = {key: value for key, value in task.items()
              if key not in {"discoveryPool", "removedIds", "generation", "creationInputHash", "settlementPreview"}}
    from app.core.benchmark_carts import pending, selection_status
    from app.core.benchmark_linked import replaceable
    result["benchmarks"] = [{**v, **suggest_quotes(v), "cartSelectionStatus": selection_status(task, v)}
                            for v in task.get("benchmarks", [])]
    result["benchmarkCartPending"]=len(pending(task))
    result["benchmarkLinkedPending"]=len(replaceable(task))
    progress = ResearchProgress.from_task(task)
    result.update(settlement=task.get("settlement") or [],analysisBasis=analysis_basis(task))
    discovery = dict(result.get("discovery") or {})
    discovery.update(lead_format_summary((task.get("sourceReports") or {}).get("discovery", {}).get("leads") or []))
    result["discovery"] = discovery
    if settlement_preview_allowed(task):
        from app.core.research.settlement_preview import overview
        result["settlementPreview"] = overview(task)
    ranked = analysis_videos(task)
    adopted = task.get("settlementAnalysis")
    if adopted:
        result["settlementAnalysis"] = {key: value for key, value in adopted.items() if key != "videos"}
    if adopted:
        result["analysisVideos"] = ranked
    if ranked:
        result["analysisIndependentTotal"] = len(set(independent_materials(ranked).values()))
    batch = result.get("scriptCandidateBatch")
    if isinstance(batch, dict):
        # Knowledge excerpts and benchmark transcripts are rewriting material, not task data for every reader.
        current_hash = candidate_input_hash(task)
        batch_stale = bool(batch.get("inputHash") and batch["inputHash"] != current_hash)
        public_batch = {key: value for key, value in batch.items() if key != "materials"}
        public_batch["candidates"] = [
            {**{key: value for key, value in candidate.items()
                if key not in {"references", "knowledgeReferences", "writingReferences", "plan"}},
             "stale": batch_stale if not candidate.get("inputHash") else candidate["inputHash"] != current_hash}
            for candidate in batch.get("candidates") or [] if isinstance(candidate, dict)
        ]
        public_batch["stale"] = batch_stale or any(
            candidate.get("stale") for candidate in public_batch["candidates"])
        result["scriptCandidateBatch"] = public_batch
    result.update(step=progress.step(), stageAccess=progress.access())
    if not include_report_details:
        result["sourceReports"] = {
            stage: {**{key: value for key, value in report.items() if key not in {"leads", "searches"}},
                    "leadCount": len(report.get("leads") or []), "searchCount": len(report.get("searches") or [])}
            for stage, report in (task.get("sourceReports") or {}).items() if isinstance(report, dict)
        }
    return result


def new_task(product_url, name, category, candidate_count, sample_size):
    now = timestamp()
    start, end = window(datetime.now(CHINA).date())
    return {"id": f"research_{uuid.uuid4().hex}", "revision": 1, "productUrl": product_url,
            "productName": name, "category": category, "candidateCount": candidate_count,
            "sampleSize": sample_size, "createdAt": now, "updatedAt": now, "step": "discovery",
            "windowStart": start, "windowEnd": end, "discoveryPool": [],
            "discovery": summarize([], sample_size), "buyin": [], "settlement": [], "points": [], "query": "",
            "benchmarks": [], "batchPresented": False, "removedIds": [], "acceptedIds": [],
            "reviewed": False, "reviewedBy": None, "reviewedAt": None, "scriptId": None,
            "creatorId": None, "creatorName": None,
            "lastImport": None, "sourceReports": {}}


async def create(task: dict, *, request_id=None, actor_id=None):
    if request_id:
        identity = [task[key] for key in ("productUrl", "productName", "category", "candidateCount", "sampleSize")]
        task["id"] = "research_" + uuid.uuid5(uuid.NAMESPACE_URL, f"daren-v2/research/{actor_id}/{request_id}").hex
        task["creationInputHash"] = sha256(dump(identity).encode()).hexdigest()
    async with session_factory.begin() as session:
        result = await session.execute(text("""
            INSERT INTO product_research (id, revision, payload, updated_at)
            VALUES (:id, 1, CAST(:payload AS jsonb), now())
            ON CONFLICT (id) DO NOTHING RETURNING id
        """), {"id": task["id"], "payload": dump(task)})
        if result.scalar_one_or_none() is None:
            previous = await lock_task(session, task["id"])
            if not request_id or previous.get("creationInputHash") != task["creationInputHash"]:
                raise ApiError(409, "提交标识已用于另一份商品研究，请重新提交。")
            task = previous
    return public(task)


async def listing():
    async with session_factory() as session:
        results = await session.execute(text("""
            SELECT (overview->'task') - ARRAY[
                       'settlementAnalysis', 'settlementPreview', 'scriptCandidateBatch',
                       'analysisVideos', 'analysisIndependentTotal'
                   ] AS task,
                   overview->'progress'
            FROM product_research WHERE overview IS NOT NULL
            ORDER BY updated_at DESC, id
        """))
    listing = []
    for record, facts in results:
        progress = ResearchProgress(**facts)
        listing.append({**record, "step": progress.step(), "stageAccess": progress.access()})
    return listing


async def read(task_id: str, revision: int | None = None):
    async with session_factory() as session:
        task = (await session.execute(text("""
            SELECT payload FROM product_research WHERE id=:id AND payload->>'deletedAt' IS NULL
        """), {"id": task_id})).scalar_one_or_none()
    if task is None:
        raise ApiError(404, "找不到该研究任务。")
    if revision is not None and task["revision"] != revision:
        raise ApiError(409, "任务已更新，请刷新后重试。")
    refresh_discovery(task)
    refresh_query(task)
    task["step"] = current_step(task)
    return task


async def require_task(task_id: str):
    async with session_factory() as session:
        present = (await session.execute(text("""
            SELECT 1 FROM product_research WHERE id=:id AND payload->>'deletedAt' IS NULL
        """), {"id": task_id})).scalar_one_or_none()
    if not present:
        raise ApiError(404, "找不到该研究任务。")


async def source_report(task_id: str, stage: str) -> dict:
    async with session_factory() as session:
        row = (await session.execute(text("""
            SELECT payload->'sourceReports'->CAST(:stage AS text) FROM product_research
            WHERE id=:id AND payload->>'deletedAt' IS NULL
        """), {"id": task_id, "stage": stage})).first()
    if row is None:
        raise ApiError(404, "找不到该研究任务。")
    return row[0] or {}


async def task_product(task_id: str):
    async with session_factory() as session:
        row = (await session.execute(text("""SELECT payload->>'productUrl', payload->>'resolvedProductUrl',
            payload#>>'{sourceReports,buyin,lastSnapshotId}',payload#>>'{sourceReports,buyin,acceptedAt}',
            payload#>'{sourceReports,buyin,rankings}', payload->>'productResolution',
            payload->>'manualSku', payload->>'buyinPromotionId'
            FROM product_research WHERE id=:id AND payload->>'deletedAt' IS NULL"""), {"id": task_id})).first()
    if not row:
        raise ApiError(404, "找不到该研究任务。")
    return {"id": task_id, "productUrl": row[0], "resolvedProductUrl": row[1],
            "productResolution": row[5], "manualSku": row[6], "buyinPromotionId": row[7],
            "sourceReports":{"buyin":{"lastSnapshotId":row[2],"acceptedAt":row[3],**({"rankings":row[4]} if row[4] else {})}}}


async def lock_task(session, task_id: str):
    task = (await session.execute(text("""
        SELECT payload FROM product_research WHERE id=:id AND payload->>'deletedAt' IS NULL FOR UPDATE
    """), {"id": task_id})).scalar_one_or_none()
    if task is None:
        raise ApiError(404, "找不到该研究任务。")
    return task


async def delete(task_id: str, revision: int):
    from app.core.research.runs import expire

    async with session_factory.begin() as session:
        task = await lock_task(session, task_id)
        if task["revision"] != revision:
            raise ApiError(409, "研究记录已更新，请重新选择后再删除。")
        if await expire(session, task_id, locked=True):
            task = await lock_task(session, task_id)
        active = (await session.execute(text("""
            SELECT 1 FROM research_runs WHERE task_id=:id AND status IN ('queued','running')
        """), {"id": task_id})).scalar_one_or_none()
        if active:
            raise ApiError(409, "该研究正在执行，请等待本次运行结束后再删除。")
        # Linked scripts still need the original research evidence for rewrites.
        task["deletedAt"] = timestamp()
        refresh_knowledge = await _update(session, task)
    if refresh_knowledge:
        knowledge_sync.touch("research_benchmarks")


def stamp_run_flow(task: dict, run_id: str) -> None:
    """Bind every persist inside a run to that run, even when a domain helper
    replaced the flow dict without carrying its id forward."""
    flow = task.get("flow")
    if not isinstance(flow, dict):
        flow = {}
    flow["runId"] = run_id
    task["flow"] = flow


async def _update(session, task: dict, *, checkpoint=False):
    from app.core.research.runs import current_run
    execution = current_run.get()
    if execution:
        stamp_run_flow(task, execution[0])
    expected = task["revision"]
    task.update(revision=expected + 1, step=current_step(task), updatedAt=timestamp())
    result = await session.execute(text("""
        WITH previous AS (
            SELECT id, payload FROM product_research WHERE id=:id AND revision=:expected
        )
        UPDATE product_research AS t SET revision=t.revision+1, payload=CAST(:payload AS jsonb), updated_at=now()
        FROM previous WHERE t.id=previous.id AND t.revision=:expected
        RETURNING t.id, (
            (coalesce(t.payload->'acceptedIds', '[]'::jsonb) <> '[]'::jsonb
             OR coalesce(previous.payload->'acceptedIds', '[]'::jsonb) <> '[]'::jsonb)
            AND (t.payload->'acceptedIds' IS DISTINCT FROM previous.payload->'acceptedIds'
                 OR t.payload->'benchmarks' IS DISTINCT FROM previous.payload->'benchmarks'
                 OR t.payload->>'productName' IS DISTINCT FROM previous.payload->>'productName'
                 OR t.payload->>'deletedAt' IS DISTINCT FROM previous.payload->>'deletedAt')
        ) AS refresh_knowledge
    """), {"id": task["id"], "expected": expected, "payload": dump(task)})
    saved = result.first()
    if saved is None:
        raise ApiError(409, "研究数据在本次操作期间已更新，请刷新后重试。")
    if execution is None:
        # An explicit edit during a live background run is legitimate; align
        # only non-stale running journals without refreshing heartbeat, so a
        # crashed zombie lease is never resurrected for another 90 seconds.
        await session.execute(text(
            "UPDATE research_runs SET revision=:rev "
            "WHERE task_id=:task AND status='running' AND heartbeat >= now() - interval '90 seconds'"
        ), {"rev": expected + 1, "task": task["id"]})
    from app.core.research.runs import checkpoint_with_task, complete_with_task
    await (checkpoint_with_task if checkpoint else complete_with_task)(session, task)
    return saved.refresh_knowledge


async def persist(task: dict, *, checkpoint: bool = False) -> dict:
    async with session_factory.begin() as session:
        refresh_knowledge = await _update(session, task, checkpoint=checkpoint)
    if refresh_knowledge:
        knowledge_sync.touch("research_benchmarks")
    return task


async def save(task: dict) -> dict:
    return public(await persist(task))
