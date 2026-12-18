import asyncio
import json
import uuid

from sqlalchemy import text

from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge
from app.core.product_gate import adoption_proof, has_recorded_benchmark_selection, validate_hook_references
from app.core.product_rules import (
    REQUIRED_CANDIDATES,
    candidate_has_search,
    can_select_benchmarks,
    pipeline_plan,
    research_blocker,
    search_basis_ready,
    search_candidates,
    search_ready,
    selling_ready,
    validate_buyin,
    validate_douyin,
    validate_selling_search_basis,
)
from app.core.scripts.actions import timestamp

SCRIPT_STAGES = ("scripts", "completed")
BLOCK_RETRY_MS = 1_800_000


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4()}"


def block_is_stale(state: dict, now_ms: int) -> bool:
    released = state.get("releasedAtMs")
    if released is None:
        return True
    try:
        return now_ms - int(released) >= BLOCK_RETRY_MS
    except (TypeError, ValueError):
        return True


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False)


async def _script_rows(ids: list[str] | None = None) -> list[dict]:
    async with session_factory() as session:
        if ids is None:
            rows = (
                await session.execute(text("SELECT id, creator, product, status FROM scripts"))
            ).mappings().all()
        elif not ids:
            return []
        else:
            placeholders = ", ".join(f":sid{index}" for index in range(len(ids)))
            rows = (
                await session.execute(
                    text(
                        f"SELECT id, creator, product, status FROM scripts WHERE id IN ({placeholders})"
                    ),
                    {f"sid{index}": value for index, value in enumerate(ids)},
                )
            ).mappings().all()
    return [dict(row) for row in rows]


def with_current_stage(task: dict, script_rows: list[dict]) -> dict:
    if task.get("pipelineCompleted"):
        return {**task, "stage": "completed"}
    if not has_recorded_benchmark_selection(task):
        if can_select_benchmarks(task):
            return {**task, "stage": "benchmarks"}
        return {**task, "stage": "douyin_search" if search_basis_ready(task) else "selling_points"}
    if not task.get("creatorAnalysisComplete") or any(
        not any(item.get("creator") == creator and (item.get("summary") or "").strip() and item.get("videoUrls") for item in task.get("creatorAnalysis") or [])
        for creator in task.get("creators") or []
    ):
        return {**task, "stage": "creator"}
    if task.get("stage") not in SCRIPT_STAGES:
        return task
    usable = [
        row
        for row in script_rows
        if row["id"] in (task.get("scriptIds") or [])
        and row["status"] != "rejected"
        and row["product"] == task.get("productName")
    ]
    complete = all(
        sum(1 for row in usable if row["creator"] == creator) >= int(task.get("scriptCount") or 0)
        for creator in task.get("creators") or []
    )
    return {**task, "stage": "completed" if complete else "scripts"}


async def load_task(task_id: str) -> dict:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT payload FROM product_tasks WHERE id = :id"), {"id": task_id}
            )
        ).mappings().first()
    if not row:
        raise ApiError(404, "找不到这份产品任务。")
    task = json.loads(row["payload"])
    return with_current_stage(task, await _script_rows(task.get("scriptIds") or []))


PIPELINE_STAGE = {
    "selling_points": "selling_points",
    "search": "douyin_search",
    "screening": "benchmarks",
    "creator": "creator",
    "script": "scripts",
}


async def _list_payloads():
    async with session_factory() as session:
        return (
            await session.execute(
                text("SELECT payload FROM product_tasks ORDER BY updated_at DESC, id DESC")
            )
        ).scalars().all()


async def _pipeline_runs():
    async with session_factory() as session:
        return (
            await session.execute(
                text("SELECT task_id, current_step FROM task_pipeline_runs")
            )
        ).mappings().all()


async def list_tasks() -> list[dict]:
    payloads, runs, rows = await asyncio.gather(_list_payloads(), _pipeline_runs(), _script_rows())
    pipeline_steps = {row["task_id"]: row["current_step"] for row in runs}
    tasks = []
    for payload in payloads:
        try:
            task = with_current_stage(json.loads(payload), rows)
        except json.JSONDecodeError:
            continue
        active = PIPELINE_STAGE.get(pipeline_steps.get(task.get("id")) or "")
        if active:
            task = {**task, "stage": active}
        tasks.append(task)
    return tasks


async def collection_status() -> dict:
    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT key, value FROM app_meta WHERE key LIKE 'collection:%'")
            )
        ).mappings().all()
    now = __import__("time").time() * 1000
    result = {}
    for row in rows:
        try:
            state = json.loads(row["value"])
        except json.JSONDecodeError:
            state = {}
        active = bool(state.get("token")) and float(state.get("until") or 0) > now
        blocked = bool(state.get("blocked")) and not block_is_stale(state, int(now))
        status = "active" if active else ("blocked" if blocked else "idle")
        item = {"status": status}
        if status == "blocked":
            item["message"] = state.get("message")
        result[str(row["key"])[len("collection:") :]] = item
    return result


def invalidate_task_approval(task: dict) -> None:
    task["benchmarksApproved"] = False
    task["approvedBenchmarkIds"] = []
    for key in ("approvedBy", "approvedAt", "selectionProofs"):
        task.pop(key, None)
    task["creatorAnalysisComplete"] = False
    task["scriptIds"] = []


async def _persist(task: dict, expected_revision: int, action: str, user: CurrentUser) -> dict:
    task["revision"] = expected_revision + 1
    task["updatedAt"] = timestamp()
    task.setdefault("events", []).append({"action": action, "actor": user.name, "at": task["updatedAt"]})
    async with session_factory() as session:
        result = await session.execute(
            text(
                """
                UPDATE product_tasks SET payload = :payload, revision = :revision, updated_at = :now
                WHERE id = :id AND revision = :expected
                """
            ),
            {
                "payload": _dump(task),
                "revision": task["revision"],
                "now": task["updatedAt"],
                "id": task["id"],
                "expected": expected_revision,
            },
        )
        await session.commit()
    if not result.rowcount:
        raise ApiError(409, "产品任务已被其他成员更新，本次未覆盖任何资料，请刷新后重试。")
    touch_knowledge("product_tasks")
    return {"task": await load_task(task["id"])}


async def _persist_progress(task_id: str, progress: dict) -> dict:
    """进度是易变状态：原子写入 payload.pipeline.progress，不递增 revision，避免与人工确认冲突。"""
    now = timestamp()
    async with session_factory() as session:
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
                    updated_at = :now
                WHERE id = :id
                """
            ),
            {"progress": _dump(progress), "now": now, "id": task_id},
        )
        await session.commit()
    return {"task": await load_task(task_id)}


async def create_task(user: CurrentUser, fields: dict) -> dict:
    now = timestamp()
    task = {
        "id": _uid("task"),
        **fields,
        "brief": fields.get("brief") or "",
        "candidateTarget": fields.get("candidateTarget") or REQUIRED_CANDIDATES,
        "stage": "selling_points",
        "revision": 1,
        "pipeline": {"version": 1, "sellingRevision": 0},
        "facts": {"summary": "", "evidenceUrls": [], "complete": False},
        "benchmarks": [],
        "benchmarksApproved": False,
        "approvedBenchmarkIds": [],
        "creatorAnalysis": [],
        "creatorAnalysisComplete": False,
        "scriptIds": [],
        "events": [{"action": "created", "actor": user.name, "at": now}],
        "createdBy": user.name,
        "createdAt": now,
        "updatedAt": now,
    }
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO product_tasks (id, revision, payload, created_at, updated_at)
                VALUES (:id, 1, :payload, :now, :now)
                """
            ),
            {"id": task["id"], "payload": _dump(task), "now": now},
        )
        await session.commit()
    touch_knowledge("product_tasks")
    return {"task": await load_task(task["id"])}


async def update_task(
    user: CurrentUser, task_id: str, payload: dict, channel: str = "human", expected_revision: int | None = None
) -> dict:
    action = payload.get("action")
    expected = expected_revision if expected_revision is not None else payload.get("expectedRevision")
    if channel == "mcp" and action in ("judge_benchmarks", "approve_benchmarks"):
        raise ApiError(403, "对标判断与采用必须由小伙伴在网页提交，AI不能代写人工判断。")
    task = await load_task(task_id)
    if action != "research_progress" and int(task.get("revision") or 0) != int(expected or 0):
        raise ApiError(409, "产品任务已被其他成员更新，请刷新后再保存。")
    now = timestamp()
    raw = dict(task)

    if action == "research_selling_basis":
        basis = _validate(lambda: validate_selling_search_basis(payload.get("payload"), raw.get("productUrl", "")))
        if raw.get("pipeline", {}).get("searchBasis") == basis:
            return {"task": task}
        if raw.get("pipeline", {}).get("searchBasis") or raw.get("pipeline", {}).get("buyin"):
            raise ApiError(409, "已有卖点依据，请保留本轮来源；变更产品时重新采集。")
        raw["pipeline"] = {"version": 1, "sellingRevision": 1, "searchBasis": basis}
        raw["stage"] = "douyin_search"
    elif action == "research_buyin":
        research = _validate(lambda: validate_buyin(payload.get("payload"), raw.get("productUrl", "")))
        if raw.get("pipeline", {}).get("buyin") == research:
            return {"task": task}
        if raw.get("approvedBenchmarkIds") or raw.get("benchmarkJudgments") or raw.get("scriptIds"):
            raise ApiError(409, "已有员工判断或脚本；同批声画请用 supplement_media 补录。")
        raw["pipeline"] = {
            "version": 1,
            "sellingRevision": int(raw.get("pipeline", {}).get("sellingRevision") or 0) + 1,
            "buyin": research,
        }
        invalidate_task_approval(raw)
        raw["stage"] = "douyin_search"
    elif action == "research_douyin":
        if not search_basis_ready(raw) or not raw.get("pipeline"):
            raise ApiError(409, research_blocker(raw))
        research = _validate(lambda: validate_douyin(payload.get("payload"), raw.get("pipeline") or {}))
        if raw.get("pipeline", {}).get("douyin") == research:
            return {"task": task}
        if raw.get("pipeline", {}).get("douyin"):
            raw.setdefault("searchBatches", []).append(raw["pipeline"]["douyin"])
        raw["pipeline"] = {**raw["pipeline"], "douyin": research}
        raw["pipeline"].pop("progress", None)
        remaining = [
            judgment
            for judgment in {item.get("benchmarkId"): item for item in raw.get("benchmarkJudgments") or []}.values()
            if judgment.get("verdict") == "rejected"
            and (judgment.get("candidate") or {}).get("source") != "buyin"
            and not (raw.get("replacementLinks") or {}).get(judgment.get("benchmarkId"))
        ]
        raw["replacementLinks"] = dict(raw.get("replacementLinks") or {})
        for candidate in search_candidates(research):
            if not any(item.get("url") == candidate["url"] for item in raw.get("benchmarks") or []):
                raw.setdefault("benchmarks", []).append(candidate)
                if remaining:
                    denied = remaining.pop(0)
                    raw["replacementLinks"][denied.get("benchmarkId")] = candidate["id"]
        if not raw.get("benchmarksApproved") and not raw.get("scriptIds"):
            raw["stage"] = "benchmarks"
        try:
            from app.core.pipeline import sync_search_step

            await sync_search_step(task_id, raw, user.name)
        except Exception:  # noqa: BLE001 - refreshing the step is best effort
            pass
    elif action == "research_progress":
        expected_step = (
            "selling_points" if not search_basis_ready(raw) else "douyin_search" if not search_ready(raw) else None
        )
        if (payload.get("payload") or {}).get("step") != expected_step:
            raise ApiError(409, "请记录当前未完成步骤的进展，不能跨步报完成。")
        raw["pipeline"] = {
            **(raw.get("pipeline") or {"version": 1, "sellingRevision": 0}),
            "progress": {**(payload.get("payload") or {}), "at": now, "actor": user.name},
        }
    elif action == "candidate_target":
        try:
            target = int(payload.get("candidateTarget") or 0)
        except (TypeError, ValueError):
            target = 0
        if not 1 <= target <= 200:
            raise ApiError(400, "候选目标数需要在 1–200 之间。")
        if raw.get("scriptIds"):
            raise ApiError(409, "已有脚本关联，不能再改候选目标数。")
        if int(raw.get("candidateTarget") or REQUIRED_CANDIDATES) == target:
            return {"task": task}
        raw["candidateTarget"] = target
    elif action == "brief":
        fields = {
            "productName": payload.get("productName"),
            "productUrl": payload.get("productUrl"),
            "specification": payload.get("specification"),
            "creators": payload.get("creators"),
            "scriptCount": payload.get("scriptCount"),
            "candidateTarget": payload.get("candidateTarget")
            or raw.get("candidateTarget")
            or REQUIRED_CANDIDATES,
            "brief": payload.get("brief") or "",
        }
        if [raw.get(key) for key in fields] == [fields.get(key) for key in fields]:
            return {"task": task}
        raw.update(fields)
        raw["facts"]["complete"] = False
        raw["pipeline"] = {
            "version": 1,
            "sellingRevision": int(raw.get("pipeline", {}).get("sellingRevision") or 0) + 1,
        }
        invalidate_task_approval(raw)
        raw["stage"] = "benchmarks"
    elif action == "facts":
        facts = {
            "summary": payload.get("summary") or "",
            "evidenceUrls": payload.get("evidenceUrls") or [],
            "complete": bool(payload.get("complete")),
        }
        if facts["complete"] and (not facts["summary"] or not facts["evidenceUrls"]):
            raise ApiError(400, "完成商品核实需要填写事实摘要，并提供至少一个证据链接。")
        if raw.get("facts") == facts and raw.get("stage") != "facts":
            return {"task": task}
        raw["facts"] = facts
        invalidate_task_approval(raw)
        raw["stage"] = "benchmarks"
    elif action == "benchmarks":
        if not search_ready(raw):
            raise ApiError(409, research_blocker(raw))
        items = payload.get("items") or []
        if any(item.get("source") == "buyin" for item in items):
            raise ApiError(400, "百应Top10用于第一步卖点提炼，不能直接充当第二步抖音搜索对标。")
        if any(item.get("source") == "douyin" and not candidate_has_search(raw, item) for item in items):
            raise ApiError(400, "抖音候选须来自本轮保存的搜索结果；修改搜索材料后再同步候选。")
        hook_ids = [item.get("hookLibraryId") for item in items if item.get("hookLibraryId")]
        if len(set(hook_ids)) != len(hook_ids):
            raise ApiError(400, "同一开头库条目不能重复加入候选。")
        await validate_hook_references(items)
        if raw.get("benchmarks") == items:
            return {"task": task}
        append_only = all(
            any(item == old for item in items) for old in raw.get("benchmarks") or []
        )
        raw["benchmarks"] = items
        if not append_only:
            invalidate_task_approval(raw)
        if not raw.get("benchmarksApproved"):
            raw["stage"] = "benchmarks"
    elif action in ("approve_benchmarks", "judge_benchmarks"):
        if not can_select_benchmarks(raw):
            raise ApiError(409, research_blocker(raw))
        decisions = (
            payload.get("decisions") or []
            if action == "judge_benchmarks"
            else [
                {
                    "benchmarkId": benchmark_id,
                    "verdict": "accepted",
                    "use": True,
                    "reason": "【理由来源：候选原理由】",
                }
                for benchmark_id in payload.get("approvedIds") or []
            ]
        )
        candidate_ids = [item.get("benchmarkId") for item in decisions]
        known = {item.get("id") for item in raw.get("benchmarks") or []}
        if any(benchmark_id not in known for benchmark_id in candidate_ids):
            raise ApiError(400, "只能判断本任务中当前保存的真实候选。")
        for decision in decisions:
            reason = str(decision.get("reason") or "").strip()[:4000]
            if action == "judge_benchmarks" and decision.get("verdict") == "rejected" and not reason:
                raise ApiError(400, "不认可的候选需要写清理由，理由会写入团队记忆。")
            decision["reason"] = reason or "人工认可，采用。"
        for decision in decisions:
            if action != "judge_benchmarks":
                candidate = next(item for item in raw.get("benchmarks") or [] if item.get("id") == decision["benchmarkId"])
                explicit = payload.get("approvedIds") or []
                if decision["benchmarkId"] in explicit and not decision.get("reason", "").startswith("【理由来源"):
                    decision["reason"] = "【理由来源：候选原理由】" + (candidate.get("reason") or "")[:4000 - 9]
        removed = payload.get("removedIds") or [] if action == "judge_benchmarks" else []
        if (not decisions and not removed) or any(
            benchmark_id not in raw.get("approvedBenchmarkIds", []) or benchmark_id in candidate_ids
            for benchmark_id in removed
        ):
            raise ApiError(400, "请核对本次选择和取消的候选。")
        previous = list(raw.get("approvedBenchmarkIds") or [])
        adopted = set(previous)
        for decision in decisions:
            if decision.get("use"):
                adopted.add(decision.get("benchmarkId"))
            else:
                adopted.discard(decision.get("benchmarkId"))
        for benchmark_id in removed:
            adopted.discard(benchmark_id)
        adopted_list = list(
            dict.fromkeys(
                benchmark_id for benchmark_id in [*previous, *candidate_ids] if benchmark_id in adopted
            )
        )
        if adopted_list and not any(
            item.get("id") in adopted_list and candidate_has_search(raw, item)
            for item in raw.get("benchmarks") or []
        ):
            raise ApiError(400, "本次采用至少包含一条本轮抖音搜索候选，不能只从历史认可库或百应Top10选取。")
        await validate_hook_references(
            [item for item in raw.get("benchmarks") or [] if item.get("id") in adopted_list]
        )
        judgments = []
        for decision in decisions:
            candidate = next(item for item in raw.get("benchmarks") or [] if item.get("id") == decision.get("benchmarkId"))
            judgments.append(
                {
                    **decision,
                    "id": _uid("judgment"),
                    "actor": user.name,
                    "at": now,
                    "taskRevision": expected,
                    "candidate": dict(candidate),
                    "productName": raw.get("productName"),
                    "creators": list(raw.get("creators") or []),
                }
            )
        selection_changed = set(previous) != set(adopted_list)
        raw["benchmarkJudgments"] = [*(raw.get("benchmarkJudgments") or []), *judgments]
        if selection_changed:
            invalidate_task_approval(raw)
        proofs = {
            benchmark_id: (adoption_proof(raw, benchmark_id) or {}).get("id")
            for benchmark_id in previous
        }
        for judgment in judgments:
            proofs[judgment["benchmarkId"]] = judgment["id"]
        raw["selectionProofs"] = {}
        for benchmark_id in adopted_list:
            if not proofs.get(benchmark_id):
                raise ApiError(409, "原采用记录缺少对应判断，请重新核对该条候选。")
            raw["selectionProofs"][benchmark_id] = proofs[benchmark_id]
        raw["approvedBenchmarkIds"] = adopted_list
        raw["benchmarksApproved"] = bool(adopted_list)
        if adopted_list:
            raw["approvedBy"] = user.name
            raw["approvedAt"] = now
        if selection_changed or not adopted_list:
            raw["stage"] = "creator" if adopted_list else "benchmarks"
    elif action == "creator":
        _require_selected(raw)
        new_creators = payload.get("creators")
        if new_creators is not None:
            names = [str(name).strip() for name in new_creators if str(name).strip()]
            if not names or len(names) > 5 or len(set(names)) != len(names):
                raise ApiError(400, "达人名单需要 1–5 位且不能重复。")
            if set(names) != set(raw.get("creators") or []) and raw.get("scriptIds"):
                raise ApiError(409, "已有脚本关联，不能再改达人名单。")
            raw["creators"] = names
        items = payload.get("items") or []
        if any(item.get("creator") not in (raw.get("creators") or []) for item in items):
            raise ApiError(400, "适配分析只能填写本任务指定的达人。")
        complete = bool(payload.get("complete"))
        if complete and any(
            not any(
                item.get("creator") == creator and (item.get("summary") or "").strip() and item.get("videoUrls")
                for item in items
            )
            for creator in raw.get("creators") or []
        ):
            raise ApiError(400, "每位目标达人都需要适配摘要，以及至少一个达人自身视频链接。")
        if raw.get("creatorAnalysis") == items and bool(raw.get("creatorAnalysisComplete")) == complete:
            return {"task": task}
        raw["creatorAnalysis"] = items
        raw["creatorAnalysisComplete"] = complete
        raw["stage"] = "scripts" if complete else "creator"
    elif action == "scripts":
        if channel != "pipeline":
            _require_selected(raw, writing=True)
        script_ids = payload.get("scriptIds") or []
        selected = await _script_rows(script_ids)
        if len(selected) != len(script_ids):
            raise ApiError(400, "部分关联脚本不存在，请刷新脚本列表后重试。")
        if any(row["product"] != raw.get("productName") or row["creator"] not in (raw.get("creators") or []) for row in selected):
            raise ApiError(400, "关联脚本的商品名称必须完全一致，达人必须属于本任务。")
        if any(row["status"] == "rejected" and row["id"] not in (raw.get("scriptIds") or []) for row in selected):
            raise ApiError(400, "已否决稿不能作为新的可用稿关联；原有关联保留以便追溯。")
        complete = all(
            sum(
                1
                for row in selected
                if row["creator"] == creator and row["status"] != "rejected"
            )
            >= int(raw.get("scriptCount") or 0)
            for creator in raw.get("creators") or []
        )
        if sorted(raw.get("scriptIds") or []) == sorted(script_ids) and raw.get("stage") == (
            "completed" if complete else "scripts"
        ):
            return {"task": task}
        raw["scriptIds"] = script_ids
        raw["stage"] = "completed" if complete else "scripts"
    else:
        raise ApiError(400, "请求内容格式不正确。")

    if action == "research_progress":
        return await _persist_progress(task_id, raw["pipeline"]["progress"])
    result = await _persist(raw, int(expected or 0), action, user)
    if action == "judge_benchmarks":
        await _remember_rejections(raw, user, payload.get("memories") or [])
    return result


EXCLUSION_TITLE_PREFIX = "对标排除｜"


async def _remember_rejections(task: dict, user: CurrentUser, memories: list) -> None:
    product_name = str(task.get("productName") or "").strip()
    if not product_name:
        return
    drafts = []
    for item in memories:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        content = str(item.get("content") or "").strip()[:6000]
        if not title or not content:
            continue
        if not title.startswith(EXCLUSION_TITLE_PREFIX):
            title = EXCLUSION_TITLE_PREFIX + title
        drafts.append((title[:200], content))
    if not drafts:
        return
    now = timestamp()
    async with session_factory() as session:
        for title, content in drafts:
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
    touch_knowledge("memories")


def _validate(action) -> dict:
    try:
        return action()
    except ValueError as error:
        raise ApiError(400, str(error))


def _require_selected(task: dict, writing: bool = False) -> None:
    if writing and not selling_ready(task):
        raise ApiError(409, "写新稿前需补齐原片声画材料；已选对标和已有脚本保留。")
    if not has_recorded_benchmark_selection(task):
        raise ApiError(409, "请先由小伙伴在“当期对标”保存判断并勾选“本次采用”，再进入达人适配和改写；添加候选不等于选定。")
    if writing and (
        not task.get("creatorAnalysisComplete")
        or any(
            not any(
                item.get("creator") == creator and (item.get("summary") or "").strip() and item.get("videoUrls")
                for item in task.get("creatorAnalysis") or []
            )
            for creator in task.get("creators") or []
        )
    ):
        raise ApiError(409, "已选对标，请先完成本任务的达人适配，再生成或关联脚本。")


async def task_detail(task_id: str) -> dict:
    task = await load_task(task_id)
    product_name = str(task.get("productName") or "").strip()
    memories: list[dict] = []
    if product_name:
        async with session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, title, content, updated_at FROM memories
                        WHERE scope = 'product' AND scope_value = :product AND status = 'active'
                          AND (title LIKE '对标排除｜%' OR title LIKE '改稿避免｜%')
                        ORDER BY updated_at DESC, id LIMIT 30
                        """
                    ),
                    {"product": product_name},
                )
            ).mappings().all()
        memories = [
            {
                "id": str(row["id"]),
                "title": row["title"],
                "content": row["content"],
                "updatedAt": row["updated_at"],
            }
            for row in rows
        ]
    from app.core import rpa_jobs

    rpa = await rpa_jobs.status(task_id)
    if rpa:
        runtime = {
            "agentOnline": bool(rpa.get("agentOnline")),
            "yingdaoOnline": bool(rpa.get("yingdaoOnline")),
        }
    else:
        runtime = {
            "agentOnline": await rpa_jobs.agent_online(),
            "yingdaoOnline": await rpa_jobs.yingdao_online(),
        }
    return {
        "task": task,
        "pipeline": pipeline_plan(task),
        "exclusionMemories": memories,
        "rpa": rpa,
        "rpaRuntime": runtime,
    }