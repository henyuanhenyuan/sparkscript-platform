import json

from sqlalchemy import text

from app.core import product_rules
from app.core.db import session_factory
from app.core.errors import ApiError

BENCHMARK_GATE_MESSAGE = "请先由小伙伴在“当期对标”保存判断并勾选“本次采用”，再进入达人适配和改写；添加候选不等于选定。"
WRITING_MEDIA_MESSAGE = "写新稿前需补齐原片声画材料；已选对标和已有脚本保留。"


async def load_task(task_id: str) -> dict:
    async with session_factory() as session:
        row = (
            await session.execute(
                text("SELECT payload FROM product_tasks WHERE id = :id"),
                {"id": task_id},
            )
        ).mappings().first()
    if not row:
        raise ApiError(404, "找不到这个产品任务。")
    return json.loads(row["payload"])


async def list_tasks() -> list[dict]:
    async with session_factory() as session:
        rows = (
            await session.execute(text("SELECT payload FROM product_tasks ORDER BY updated_at, id"))
        ).mappings().all()
    return [json.loads(row["payload"]) for row in rows]


def adoption_proof(task: dict, benchmark_id: str) -> dict | None:
    proof_id = (task.get("selectionProofs") or {}).get(benchmark_id)
    for item in reversed(task.get("benchmarkJudgments") or []):
        if item.get("benchmarkId") != benchmark_id:
            continue
        if proof_id:
            if item.get("id") == proof_id:
                return item
        elif item.get("at") == task.get("approvedAt") and item.get("actor") == task.get("approvedBy"):
            return item
    return None


def has_recorded_benchmark_selection(task: dict) -> bool:
    ids = task.get("approvedBenchmarkIds") or []
    if not (task.get("benchmarksApproved") and task.get("approvedBy") and task.get("approvedAt") and ids):
        return False
    for benchmark_id in ids:
        candidate = next((item for item in task.get("benchmarks") or [] if item.get("id") == benchmark_id), None)
        judgment = adoption_proof(task, benchmark_id)
        if not candidate or not judgment:
            return False
        if not judgment.get("use") or judgment.get("verdict") == "rejected":
            return False
        if judgment.get("candidate") != candidate:
            return False
        if judgment.get("productName") != task.get("productName"):
            return False
    return True


def candidate_has_search(task: dict, candidate: dict) -> bool:
    return product_rules.candidate_has_search(task, candidate)


def required_benchmark_count(task: dict) -> int:
    try:
        script_count = int(task.get("scriptCount") or 1)
    except (TypeError, ValueError):
        script_count = 1
    creators = len(task.get("creators") or [])
    return max(1, script_count * max(1, creators))


def has_selected_benchmarks(task: dict) -> bool:
    approved = set(task.get("approvedBenchmarkIds") or [])
    return (
        len(approved) >= required_benchmark_count(task)
        and any(
            item.get("id") in approved and candidate_has_search(task, item)
            for item in task.get("benchmarks") or []
        )
        and has_recorded_benchmark_selection(task)
    )


def has_creator_analysis(task: dict) -> bool:
    if not task.get("creatorAnalysisComplete"):
        return False
    analysis = task.get("creatorAnalysis") or []
    for creator in task.get("creators") or []:
        match = next((item for item in analysis if item.get("creator") == creator), None)
        if not match or not (match.get("summary") or "").strip() or not match.get("videoUrls"):
            return False
    return True


def selling_ready(task: dict) -> bool:
    return product_rules.selling_ready(task)


def require_selected_task(task: dict, writing: bool = False) -> None:
    if writing and not selling_ready(task):
        raise ApiError(409, WRITING_MEDIA_MESSAGE)
    if not has_selected_benchmarks(task):
        required = required_benchmark_count(task)
        approved = len(task.get("approvedBenchmarkIds") or [])
        raise ApiError(
            409,
            f"需采用 {required} 条参考视频（当前 {approved} 条）：请由小伙伴在“当期对标”保存判断并勾选“本次采用”，添加候选不等于选定。",
        )
    if writing and not has_creator_analysis(task):
        raise ApiError(409, "已选对标，请先完成本任务的达人适配，再生成或关联脚本。")


async def validate_hook_references(benchmarks: list[dict]) -> list[dict]:
    guards = []
    async with session_factory() as session:
        for item in benchmarks:
            hook_id = item.get("hookLibraryId")
            if not hook_id:
                continue
            row = (
                await session.execute(
                    text("SELECT revision, status, payload FROM hooks WHERE id = :id"),
                    {"id": hook_id},
                )
            ).mappings().first()
            if not row or row["revision"] != item.get("hookRevision") or row["status"] == "archived":
                raise ApiError(409, "开头库来源已更新或归档，请重新关联后再写稿。")
            payload = json.loads(row["payload"]) if row["payload"] else {}
            if (
                item.get("role") != "hook"
                or item.get("source") != "provided"
                or payload.get("sourceUrl") != item.get("url")
                or payload.get("title") != item.get("title")
            ):
                raise ApiError(409, "开头库资料已更新或引用不一致，请从库中重新关联当前版本。")
            guards.append(
                {
                    "id": hook_id,
                    "revision": row["revision"],
                    "url": payload.get("sourceUrl"),
                    "title": payload.get("title"),
                }
            )
    return guards


async def script_rewrite_fence(
    script: dict,
    task_id: str | None = None,
    creating: bool = False,
    skip_selection_gate: bool = False,
) -> list[dict]:
    async with session_factory() as session:
        binding = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"),
                {"key": f"script-task:{script['id']}"},
            )
        ).mappings().first()
    if binding and task_id and binding["value"] != task_id:
        raise ApiError(409, "脚本已属于另一个产品任务。")

    bound_id = (binding["value"] if binding else task_id) or ""
    if bound_id:
        tasks = [await load_task(bound_id)]
    else:
        tasks = [
            task
            for task in await list_tasks()
            if script["id"] in (task.get("scriptIds") or [])
            or (task.get("productName") == script["product"] and script["creator"] in (task.get("creators") or []))
        ]

    if creating and not tasks:
        raise ApiError(409, "请先创建产品任务并由小伙伴选定对标，再添加脚本。")
    if len(tasks) > 1:
        raise ApiError(409, "同商品达人有多份任务，请明确 taskId，不能跨任务套用采用记录。")

    for task in tasks:
        if task.get("productName") != script["product"] or script["creator"] not in (task.get("creators") or []):
            raise ApiError(409, "脚本商品和达人必须与产品任务一致。")
        legacy_feedback = (
            not creating
            and not task_id
            and script["id"] in (task.get("scriptIds") or [])
            and has_recorded_benchmark_selection(task)
        )
        if not legacy_feedback and not skip_selection_gate:
            require_selected_task(task, True)
        selected = [
            item for item in task.get("benchmarks") or []
            if item.get("id") in (task.get("approvedBenchmarkIds") or [])
        ]
        await validate_hook_references(selected)
        reference_urls = {ref.get("url") for ref in script.get("references") or []}
        if not any(item.get("url") in reference_urls for item in selected):
            raise ApiError(409, "脚本参考必须包含本任务已采用的对标，不能用未选视频直接改写。")
        if any(
            item.get("url") in reference_urls
            for item in task.get("benchmarks") or []
            if item.get("id") not in (task.get("approvedBenchmarkIds") or [])
        ):
            raise ApiError(409, "脚本引用了本轮未采用的候选，请按小伙伴选定的对标改写。")

    return tasks
