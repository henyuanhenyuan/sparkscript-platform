"""Shared AI script generation used by the pipeline and the HTTP endpoint.

Every generated script is inserted through the same hardened draft path as the
MCP create_script_draft tool, then linked to the task through update_task.
Humans still review, check and confirm every draft.
"""

import json
import uuid
from urllib.parse import urlparse

from sqlalchemy import text

from app.core import llm
from app.core.ai_drafts import SYSTEM_PROMPT, _extract_json
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.skills_runtime import skills_prompt
from app.core.memories import memories_for_script
from app.core.product_tasks import load_task, update_task
from app.core.review_decisions import recent_rejections
from app.core.scripts.actions import create_script_draft

MAX_SEGMENTS = 80


def _http_url(value: object) -> str | None:
    text = str(value or "").strip()
    parsed = urlparse(text)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        return text
    return None


def _approved_references(task: dict) -> list[dict]:
    approved = set(task.get("approvedBenchmarkIds") or [])
    references = []
    for item in task.get("benchmarks") or []:
        if not isinstance(item, dict) or item.get("id") not in approved:
            continue
        url = _http_url(item.get("url"))
        if not url:
            continue
        references.append(
            {
                "name": str(item.get("title") or "参考视频")[:200],
                "url": url[:2000],
                "scope": str(item.get("reason") or item.get("role") or "")[:2000],
            }
        )
    return references


def _benchmark_material(task: dict) -> list[dict]:
    approved = set(task.get("approvedBenchmarkIds") or [])
    return [
        {
            "title": item.get("title"),
            "url": item.get("url"),
            "role": item.get("role"),
            "reason": item.get("reason"),
            "structure": item.get("structure"),
        }
        for item in task.get("benchmarks") or []
        if isinstance(item, dict) and item.get("id") in approved
    ]


async def _approved_hooks(task: dict) -> list[dict]:
    approved = set(task.get("approvedBenchmarkIds") or [])
    hook_ids = [
        str(item.get("hookLibraryId"))
        for item in task.get("benchmarks") or []
        if isinstance(item, dict)
        and item.get("id") in approved
        and item.get("hookLibraryId")
    ]
    if not hook_ids:
        return []
    placeholders = ", ".join(f":hook{index}" for index in range(len(hook_ids)))
    params = {f"hook{index}": value for index, value in enumerate(hook_ids)}
    try:
        async with session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT id, title, status, payload FROM hooks
                        WHERE id IN ({placeholders}) AND status <> 'archived'
                        """
                    ),
                    params,
                )
            ).mappings().all()
    except Exception:  # noqa: BLE001 - hooks are optional material
        return []
    hooks = []
    for row in rows:
        try:
            payload = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        hooks.append(
            {
                "title": row["title"],
                "status": row["status"],
                "openingText": str(payload.get("openingText") or "")[:2000],
                "visualNotes": str(payload.get("visualNotes") or "")[:1000],
                "whyItWorks": str(payload.get("whyItWorks") or "")[:1000],
            }
        )
    return hooks


def _facts(task: dict) -> list[str]:
    facts = task.get("facts") or {}
    summary = str(facts.get("summary") or "").strip()
    values = [summary[:4000]] if summary else []
    for url in facts.get("evidenceUrls") or []:
        text = _http_url(url)
        if text and len(values) < 20:
            values.append(f"证据链接：{text}"[:4000])
    return values


def _creator_analysis(task: dict, creator: str) -> dict:
    return next(
        (item for item in task.get("creatorAnalysis") or [] if item.get("creator") == creator),
        {},
    )


def _normalize_segments(draft: dict) -> list[dict]:
    raw = draft.get("segments") if isinstance(draft, dict) else None
    if not isinstance(raw, list) or not raw:
        raise ApiError(502, "模型没有返回可用的分段脚本。")
    segments = []
    for index, item in enumerate(raw[:MAX_SEGMENTS]):
        if not isinstance(item, dict):
            continue
        speech = str(item.get("speech") or "").strip()
        visual = str(item.get("visual") or "").strip()
        if not speech and not visual:
            continue
        segments.append(
            {
                "id": f"seg_{index + 1}_{uuid.uuid4().hex[:8]}",
                "label": str(item.get("label") or f"第{index + 1}段").strip()[:120],
                "mode": str(item.get("mode") or "口播").strip()[:120],
                "speech": speech[:12000],
                "visual": visual[:6000],
            }
        )
    if not segments:
        raise ApiError(502, "模型返回的分段脚本为空。")
    return segments


async def _draft_segments(
    task: dict, creator: str, index: int, references: list[dict], negative: list[dict]
) -> list[dict]:
    analysis = _creator_analysis(task, creator)
    memories = await memories_for_script(
        str(task.get("productName") or ""), creator
    )
    evidence = {
        "product": task.get("productName"),
        "specification": task.get("specification"),
        "brief": task.get("brief"),
        "creator": creator,
        "creatorSummary": analysis.get("summary"),
        "creatorVideoUrls": analysis.get("videoUrls") or [],
        "approvedBenchmarks": _benchmark_material(task),
        "approvedHooks": await _approved_hooks(task),
        "facts": _facts(task),
        "memories": [
            {"title": item.get("title"), "content": item.get("content")}
            for item in memories
        ],
        "avoidRepeating": [item["reason"] for item in negative],
        "draftIndex": index + 1,
        "scriptCount": task.get("scriptCount"),
    }
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": "材料：\n" + json.dumps(evidence, ensure_ascii=False),
        },
        {
            "role": "user",
            "content": (
                "按已采用参考视频的结构，为这位达人写一条完整口播脚本。"
                "逐段给出画面与口播，开头要借用已采用对标的手法，卖点来自产品事实与团队记忆；"
                "不编造价格、赠品或产品事实。"
                '输出严格 JSON：{"segments":[{"label":"","mode":"口播方式","speech":"","visual":""}]}'
            ),
        },
    ]
    skill_text = await skills_prompt()
    if skill_text:
        messages.insert(1, {"role": "system", "content": skill_text})
    raw = await llm.chat(messages, json_mode=True)
    return _normalize_segments(_extract_json(raw))


async def generate_task_scripts(user: CurrentUser, task_id: str) -> dict:
    task = await load_task(task_id)
    creators = [str(name) for name in task.get("creators") or [] if str(name).strip()]
    if not creators:
        raise ApiError(409, "产品任务还没有目标达人。")
    try:
        script_count = max(1, min(20, int(task.get("scriptCount") or 1)))
    except (TypeError, ValueError):
        script_count = 1
    references = _approved_references(task)
    if not references:
        raise ApiError(409, "本任务还没有人工采用的参考视频，不能生成脚本。")
    negative = await recent_rejections(limit=6, target_id=task_id)

    created: list[dict] = []
    for creator in creators:
        for index in range(script_count):
            segments = await _draft_segments(task, creator, index, references, negative)
            payload = {
                "taskId": task_id,
                "scriptId": f"script_{uuid.uuid4()}",
                "title": f"{task.get('productName') or '产品'} · {creator} · 草稿{index + 1}"[:160],
                "creator": creator[:80],
                "product": str(task.get("productName") or "")[:160],
                "segments": segments,
                "references": references,
                "facts": _facts(task),
            }
            result = await create_script_draft(user, payload, skip_selection_gate=True)
            created.append(result["script"])

    new_ids = [script["id"] for script in created]
    for attempt in range(2):
        latest = task if attempt == 0 else await load_task(task_id)
        script_ids = list(dict.fromkeys([*(latest.get("scriptIds") or []), *new_ids]))
        try:
            await update_task(
                user,
                task_id,
                {
                    "action": "scripts",
                    "scriptIds": script_ids,
                    "expectedRevision": latest.get("revision"),
                },
                channel="pipeline",
            )
            break
        except ApiError as exc:
            if exc.status != 409 or attempt == 1:
                raise
    return {"scripts": created, "task": await load_task(task_id)}