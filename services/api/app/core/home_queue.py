"""工作首页三组队列：待选对标 / 脚本待确认 / 处理进度。

规则对齐旧系统 `lib/home-queue.ts`，判断函数复用本仓库的权威实现。
"""

from app.core.product_gate import has_selected_benchmarks
from app.core.product_rules import can_select_benchmarks, search_basis_ready


def _row(kind: str, row_id: str, title: str, detail: str, action: str, panel: str | None = None) -> dict:
    row = {"kind": kind, "id": row_id, "title": title, "detail": detail, "action": action}
    if panel:
        row["panel"] = panel
    return row


def _open_candidates(task: dict) -> tuple[list[dict], dict]:
    approved = set(task.get("approvedBenchmarkIds") or [])
    judgments = {item.get("benchmarkId"): item for item in task.get("benchmarkJudgments") or []}
    open_items = [
        candidate
        for candidate in task.get("benchmarks") or []
        if candidate.get("id") not in approved
        and (judgments.get(candidate.get("id")) or {}).get("candidate") != candidate
    ]
    return open_items, judgments


def _is_complete(task: dict) -> bool:
    creators = task.get("creators") or []
    try:
        script_count = int(task.get("scriptCount") or 0)
    except (TypeError, ValueError):
        script_count = 0
    return task.get("stage") == "completed" or (
        task.get("stage") != "scripts"
        and len(task.get("scriptIds") or []) >= len(creators) * script_count
    )


def _has_rejected(task: dict, judgments: dict, complete: bool) -> bool:
    replacements = task.get("replacementLinks") or {}
    imported_at = (task.get("importedBenchmarks") or {}).get("importedAt")
    for judgment in judgments.values():
        if judgment.get("verdict") != "rejected":
            continue
        if (judgment.get("candidate") or {}).get("source") == "buyin":
            continue
        if replacements.get(judgment.get("benchmarkId")):
            continue
        if complete and imported_at == judgment.get("at"):
            continue
        return True
    return False


def task_entries(task: dict, collection: dict) -> tuple[list[dict], list[dict]]:
    select: list[dict] = []
    waiting: list[dict] = []
    open_items, judgments = _open_candidates(task)
    can_select = can_select_benchmarks(task)
    complete = _is_complete(task)
    approved = task.get("approvedBenchmarkIds") or []
    replacements = set((task.get("replacementLinks") or {}).values())
    to_select = [item for item in open_items if item.get("id") in replacements] if complete else open_items
    title = task.get("productName") or ""

    if to_select and can_select:
        select.append(
            _row("task", task["id"], title, f"{len(to_select)} 条待选 · 已采用 {len(approved)} 条", "选对标", "benchmarks")
        )

    rejected = _has_rejected(task, judgments, complete)
    state = collection.get(task.get("id")) or {}
    status = state.get("status")
    if complete and not rejected and status not in ("active", "blocked"):
        return select, waiting

    collection_panel = "douyin_search" if rejected or search_basis_ready(task) else "selling_points"
    progress = (task.get("pipeline") or {}).get("progress") or {}
    progress_state = progress.get("state")

    if status == "blocked" or (progress_state == "blocked" and status != "active"):
        message = state.get("message") or progress.get("message") or "查看任务详情"
        panel, detail = collection_panel, f"采集受阻 · {message}"
    elif status == "active" or rejected:
        panel = collection_panel
        detail = "AI 已接单采集" if status == "active" else "等待 AI 补选对标"
    elif has_selected_benchmarks(task):
        panel = "scripts" if task.get("creatorAnalysisComplete") else "creator"
        detail = "等待 AI 写稿" if task.get("creatorAnalysisComplete") else "等待 AI 适配达人"
    elif not can_select or not to_select:
        panel = collection_panel
        if progress_state == "running":
            suffix = progress.get("message") or ""
            detail = f"采集进度 · {suffix}"
        elif not can_select:
            detail = "等待 AI 提炼卖点" if collection_panel == "selling_points" else "等待 AI 搜索对标"
        else:
            detail = "候选已判断，待选用"
        if can_select and not to_select:
            select.append(_row("task", task["id"], title, "尚未采用对标", "查看选择", "benchmarks"))
            return select, waiting
    else:
        return select, waiting

    waiting.append(_row("task", task["id"], title, detail, "查看进度", panel))
    return select, waiting


def script_entries(scripts: list[dict], feedback: list[dict], rewrite: dict | None) -> tuple[list[dict], list[dict]]:
    review: list[dict] = []
    waiting: list[dict] = []
    rewrite = rewrite or {}
    jobs = {job.get("scriptId"): job for job in rewrite.get("jobs") or []}
    online = rewrite.get("online")
    pending = {item.get("scriptId") for item in feedback if item.get("status") == "submitted"}

    for script in scripts:
        if script.get("status") in ("approved", "rejected"):
            continue
        job = jobs.get(script.get("id")) or {}
        job_status = job.get("status")
        row = f"{script.get('creator', '')} · V{script.get('version', '')}"
        if job_status == "failed":
            waiting.append(_row("script", script["id"], script.get("title", ""), f"{row} · 改稿受阻", "查看原因"))
        elif script.get("status") == "in_review" or script.get("id") in pending or job_status in ("running", "queued"):
            if online is False:
                phase = "等待接单程序上线"
            elif job_status == "running":
                phase = "AI 正在改稿"
            else:
                phase = "等待 AI 改稿"
            waiting.append(_row("script", script["id"], script.get("title", ""), f"{row} · {phase}", "查看进度"))
        elif script.get("status") in ("revision_ready", "needs_work"):
            suffix = "待审阅初稿" if script.get("status") == "needs_work" else "待确认"
            review.append(_row("script", script["id"], script.get("title", ""), f"{row} · {suffix}", "看改稿"))
    return review, waiting


def build_home_queue(
    tasks: list[dict],
    scripts: list[dict],
    feedback: list[dict],
    rewrite: dict | None,
    collection: dict,
    include_tasks: bool = True,
) -> dict:
    select: list[dict] = []
    waiting: list[dict] = []

    if include_tasks:
        for task in tasks:
            task_select, task_waiting = task_entries(task, collection)
            select.extend(task_select)
            waiting.extend(task_waiting)

    review, script_waiting = script_entries(scripts, feedback, rewrite)
    waiting.extend(script_waiting)
    return {"select": select, "review": review, "waiting": waiting}
