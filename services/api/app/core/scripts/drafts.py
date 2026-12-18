"""按产品任务为每位达人生成脚本草稿。

本地 4B 模型生成一条脚本常需数分钟，所以这里用后台任务：POST 只登记并返回状态，
前端轮询；完成后草稿仍在内存状态里，人工核对后才写入脚本库。
"""

import asyncio
import json
import time
from datetime import datetime, timezone

from sqlalchemy import text

from app.core import llm, rbac
from app.core.ai_drafts import SYSTEM_PROMPT, _extract_json
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.skills_runtime import skills_prompt
from app.core.product_gate import require_selected_task
from app.core.product_tasks import load_task

KEY_PREFIX = "script_drafts:"
RUNNING_STALE_MS = 45 * 60 * 1000
_BACKGROUND: dict[str, tuple[str, asyncio.Task]] = {}

PROMPT = (
    "为指定达人写一条可直接开拍的短视频口播脚本。结构参考已采用的对标视频，"
    "卖点只使用材料中的事实与卖点，不编造价格、赠品或功效。"
    "输出严格 JSON："
    '{"title":"脚本标题","tags":["标签"],"facts":["本稿使用的产品事实"],'
    '"segments":[{"label":"段落名","mode":"口播","speech":"要说的原话","visual":"画面提示"}]}。'
    "segments 只要 3–5 段，每段口播 1–3 句，第一段必须有抓人的开头；不要输出 JSON 以外的内容。 /no_think"
)


def _now_ms() -> int:
    return int(time.time() * 1000)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def _read(task_id: str) -> dict | None:
    async with session_factory() as session:
        raw = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"), {"key": f"{KEY_PREFIX}{task_id}"}
            )
        ).scalar_one_or_none()
    if not raw:
        return None
    try:
        state = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return state if isinstance(state, dict) else None


async def _write(task_id: str, state: dict) -> None:
    async with session_factory() as session:
        await session.execute(
            text(
                """
                INSERT INTO app_meta (key, value) VALUES (:key, :value)
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """
            ),
            {"key": f"{KEY_PREFIX}{task_id}", "value": json.dumps(state, ensure_ascii=False)},
        )
        await session.commit()


async def clear(task_id: str) -> None:
    entry = _BACKGROUND.pop(task_id, None)
    if entry is not None:
        entry[1].cancel()
    async with session_factory() as session:
        await session.execute(
            text("DELETE FROM app_meta WHERE key = :key"), {"key": f"{KEY_PREFIX}{task_id}"}
        )
        await session.commit()


async def recover_interrupted_drafts() -> int:
    recovered = 0
    async with session_factory() as session:
        rows = (
            await session.execute(
                text("SELECT key, value FROM app_meta WHERE key LIKE :prefix"),
                {"prefix": f"{KEY_PREFIX}%"},
            )
        ).mappings().all()
        for row in rows:
            try:
                state = json.loads(row["value"] or "{}")
            except json.JSONDecodeError:
                continue
            if isinstance(state, dict) and state.get("status") == "running":
                state.update(
                    {
                        "status": "failed",
                        "message": "服务重启导致脚本草稿生成中断，请重新发起。",
                        "finishedAt": _now_iso(),
                    }
                )
                await session.execute(
                    text("UPDATE app_meta SET value = :value WHERE key = :key"),
                    {"key": row["key"], "value": json.dumps(state, ensure_ascii=False)},
                )
                recovered += 1
        await session.commit()
    return recovered


async def status(task_id: str) -> dict | None:
    state = await _read(task_id)
    if not state:
        return None
    if state.get("status") == "running":
        try:
            started = int(state.get("startedAtMs") or 0)
        except (TypeError, ValueError):
            started = 0
        if started and _now_ms() - started > RUNNING_STALE_MS:
            state.update({"status": "failed", "message": "脚本草稿任务超时，请重新开始。"})
            state["finishedAt"] = _now_iso()
            await _write(task_id, state)
    return state


def _text(value: object, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _normalize(draft: dict, task: dict, creator: str) -> dict:
    product = _text(task.get("productName"), 160)
    title = _text(draft.get("title"), 160) or f"{product} · {creator} · AI 初稿"
    raw_segments = draft.get("segments")
    if not isinstance(raw_segments, list):
        raise ApiError(502, "模型没有返回可用的脚本段落。")
    segments = []
    for index, item in enumerate(raw_segments[:8]):
        if not isinstance(item, dict):
            continue
        speech = _text(item.get("speech"), 12000)
        if not speech:
            continue
        segments.append(
            {
                "id": f"segment-{index + 1}",
                "label": _text(item.get("label"), 120) or f"段落 {index + 1:02d}",
                "mode": _text(item.get("mode"), 120) or "口播",
                "speech": speech,
                "visual": _text(item.get("visual"), 6000),
            }
        )
    if len(segments) < 2:
        raise ApiError(502, "模型生成的脚本段落不足，请重试。")
    tags = [
        _text(tag, 40)
        for tag in (draft.get("tags") if isinstance(draft.get("tags"), list) else [])
        if _text(tag, 40)
    ]
    facts = [
        _text(fact, 4000)
        for fact in (draft.get("facts") if isinstance(draft.get("facts"), list) else [])
        if _text(fact, 4000)
    ]
    for fallback in ("AI草稿", product):
        if not tags and fallback:
            tags = [fallback]
    approved = [
        item
        for item in task.get("benchmarks") or []
        if item.get("id") in (task.get("approvedBenchmarkIds") or []) and item.get("url")
    ]
    references = [
        {
            "name": _text(item.get("title"), 200) or "已采用对标",
            "url": item.get("url"),
            "scope": "本任务已采用对标",
        }
        for item in approved[:10]
    ]
    return {
        "taskId": task.get("id"),
        "product": product,
        "creator": creator,
        "title": title,
        "tags": tags[:12],
        "facts": facts[:80],
        "segments": segments,
        "references": references,
    }


def _compact_material(task: dict, creator: str) -> dict:
    pipeline = task.get("pipeline") or {}
    basis = pipeline.get("buyin") or pipeline.get("searchBasis") or {}
    approved = [
        item
        for item in task.get("benchmarks") or []
        if item.get("id") in (task.get("approvedBenchmarkIds") or [])
    ]
    profile = next(
        (item for item in task.get("creatorAnalysis") or [] if item.get("creator") == creator),
        {},
    )
    return {
        "productName": task.get("productName"),
        "specification": task.get("specification"),
        "brief": str(task.get("brief") or "")[:500],
        "facts": str((task.get("facts") or {}).get("summary") or "")[:2000],
        "sellingPoints": [
            {
                "name": str(point.get("name") or ""),
                "searchTerm": str(point.get("searchTerm") or ""),
                "rationale": str(point.get("rationale") or "")[:200],
            }
            for point in (basis.get("points") or [])[:4]
        ],
        "approvedBenchmarks": [
            {
                "title": item.get("title"),
                "role": item.get("role"),
                "reason": str(item.get("reason") or "")[:300],
                "url": item.get("url"),
            }
            for item in approved[:5]
        ],
        "creator": creator,
        "creatorProfile": {
            "summary": str(profile.get("summary") or "")[:1000],
            "videoUrls": (profile.get("videoUrls") or [])[:3],
        },
        "scriptCount": task.get("scriptCount") or 1,
    }


def _targets(task: dict, creators: list[str] | None) -> list[str]:
    names = task.get("creators") or []
    return [name for name in (creators or names) if name in names]


async def start(user: CurrentUser, task_id: str, creators: list[str] | None = None) -> dict:
    if not await rbac.allowed(user.id, "task.read") or not await rbac.allowed(user.id, "script.create"):
        raise ApiError(403, "需要产品任务读取与脚本创建权限。")
    task = await load_task(task_id)
    require_selected_task(task, True)
    targets = _targets(task, creators)
    if not targets:
        raise ApiError(400, "请至少指定一位本任务的达人。")
    existing = await status(task_id)
    if existing and existing.get("status") == "running":
        return {"job": existing}
    import uuid
    run_id = uuid.uuid4().hex
    state = {
        "taskId": task_id,
        "runId": run_id,
        "status": "running",
        "message": f"正在写脚本（0/{len(targets)}）…",
        "requestedBy": user.name,
        "total": len(targets),
        "done": 0,
        "drafts": [],
        "startedAt": _now_iso(),
        "startedAtMs": _now_ms(),
    }
    await _write(task_id, state)
    job = asyncio.create_task(_run(task_id, run_id, targets))
    _BACKGROUND[task_id] = (run_id, job)

    def _cleanup(_: asyncio.Task) -> None:
        current = _BACKGROUND.get(task_id)
        if current and current[0] == run_id:
            _BACKGROUND.pop(task_id, None)

    job.add_done_callback(_cleanup)
    return {"job": state}


async def _run(task_id: str, run_id: str, targets: list[str]) -> None:
    async def _owned_state() -> dict | None:
        state = await _read(task_id)
        if not state or state.get("runId") != run_id:
            return None
        return state

    try:
        task = await load_task(task_id)
        for index, creator in enumerate(targets, start=1):
            state = await _owned_state()
            if state is None:
                return
            state.update({"message": f"正在写 {creator}（{index}/{len(targets)}）…"})
            await _write(task_id, state)
            payload = _compact_material(task, creator)
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"材料：\n{json.dumps(payload, ensure_ascii=False)}"},
                {"role": "user", "content": f"达人：{creator}\n{PROMPT}"},
            ]
            skill_text = await skills_prompt()
            if skill_text:
                messages.insert(1, {"role": "system", "content": skill_text})
            raw = await llm.chat(messages, json_mode=True, timeout=600.0)
            draft = _normalize(_extract_json(raw), task, creator)
            state = await _owned_state()
            if state is None:
                return
            drafts = [item for item in state.get("drafts") or [] if item.get("creator") != creator]
            drafts.append(draft)
            state.update({"drafts": drafts, "done": index, "message": f"已完成 {index}/{len(targets)}"})
            await _write(task_id, state)
        state = await _owned_state()
        if state is None:
            return
        state.update(
            {
                "status": "done",
                "message": "草稿已生成，请核对后写入脚本库。",
                "finishedAt": _now_iso(),
            }
        )
        await _write(task_id, state)
    except asyncio.CancelledError:
        try:
            state = await _owned_state()
            if state is not None:
                state.update(
                    {
                        "status": "failed",
                        "message": "服务重启或取消导致脚本草稿生成中断，请重新发起。",
                        "finishedAt": _now_iso(),
                    }
                )
                await _write(task_id, state)
        except Exception:  # noqa: BLE001
            pass
        raise
    except Exception as error:  # noqa: BLE001 - report any model/prompt failure to the UI
        state = await _owned_state()
        if state is not None:
            state.update(
                {
                    "status": "failed",
                    "message": str(error) or "脚本草稿生成失败。",
                    "finishedAt": _now_iso(),
                }
            )
            await _write(task_id, state)


async def shutdown() -> None:
    tasks = [entry[1] for entry in list(_BACKGROUND.values())]
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)