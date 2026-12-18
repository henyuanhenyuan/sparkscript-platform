"""Human-directed whole-script AI rewrite.

The human supplies an instruction and a reason. The model rewrites the full
script, locked sentences are restored verbatim, a new version is written, and
the decision is recorded for later retrieval.
"""

import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app.core import llm
from app.core.ai_drafts import SYSTEM_PROMPT, _extract_json
from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.skills_runtime import skills_prompt
from app.core.knowledge_sync import touch as touch_knowledge
from app.core.memories import memories_for_script
from app.core.review_decisions import insert_decision, recent_rejections
from app.core.scripts.repo import detail, load_script

MAX_SEGMENTS = 80


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _normalize(raw: dict, original: list[dict], locks: list[dict]) -> list[dict]:
    items = raw.get("segments") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not items:
        raise ApiError(502, "模型没有返回可用的改写分段。")
    original_by_id = {
        str(segment.get("id")): segment
        for segment in original
        if isinstance(segment, dict) and segment.get("id")
    }
    locked_ids = {
        str(lock.get("segmentId"))
        for lock in locks
        if isinstance(lock, dict) and lock.get("segmentId")
    }
    result: list[dict] = []
    for index, item in enumerate(items[:MAX_SEGMENTS]):
        if not isinstance(item, dict):
            continue
        speech = str(item.get("speech") or "").strip()
        visual = str(item.get("visual") or "").strip()
        if not speech and not visual:
            continue
        base = original[index] if index < len(original) else {}
        base = base if isinstance(base, dict) else {}
        segment_id = str(item.get("id") or base.get("id") or f"seg_{index + 1}_{uuid.uuid4().hex[:8]}")
        source = original_by_id.get(segment_id)
        if source is None and index < len(original) and isinstance(original[index], dict):
            source = original[index]
        segment = {
            **(source if isinstance(source, dict) else {}),
            "id": segment_id,
            "label": str(item.get("label") or base.get("label") or f"第{index + 1}段")[:120],
            "mode": str(item.get("mode") or base.get("mode") or "口播")[:120],
            "speech": speech[:12000],
            "visual": visual[:6000],
        }
        if source and str(source.get("id")) in locked_ids:
            segment = dict(source)
        result.append(segment)
    if not result:
        raise ApiError(502, "模型返回的改写分段为空。")
    seen_ids: set[str] = set()
    for seg in result:
        sid = str(seg.get("id") or "")
        if sid in seen_ids:
            raise ApiError(502, "模型返回了重复的分段编号，已放弃本次改写，请重试。")
        seen_ids.add(sid)
    result_ids = seen_ids
    missing_locked = [
        segment
        for segment in original
        if isinstance(segment, dict)
        and str(segment.get("id")) in locked_ids
        and str(segment.get("id")) not in result_ids
    ]
    if missing_locked:
        raise ApiError(502, "模型输出遗漏了已锁定的句子，已放弃本次改写，请重试。")
    return result


async def rewrite_script(
    user: CurrentUser, script_id: str, instruction: str, reason: str
) -> dict:
    instruction = instruction.strip()
    reason = reason.strip()
    if not instruction or not reason:
        raise ApiError(400, "改写要求和改写理由都必须填写。")
    if len(instruction) > 4000 or len(reason) > 4000:
        raise ApiError(400, "改写要求或理由过长，请精简后重试。")

    script = await load_script(script_id)
    if script.get("status") == "rejected":
        raise ApiError(409, "这条脚本已否决，不能直接改写；请先恢复或新建草稿。")
    if script.get("status") == "approved":
        raise ApiError(409, "这条脚本已定稿通过，不能直接整篇改写。")
    async with session_factory() as session:
        lock_row = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"),
                {"key": f"sentence_locks:{script_id}"},
            )
        ).scalar_one_or_none()
    lock_snapshot = lock_row if lock_row is not None else "[]"

    memories = await memories_for_script(
        str(script.get("product") or ""), str(script.get("creator") or "")
    )
    negative = await recent_rejections(limit=8, target_id=script_id)
    evidence = {
        "title": script.get("title"),
        "product": script.get("product"),
        "creator": script.get("creator"),
        "currentSegments": script.get("segments") or [],
        "references": script.get("references") or [],
        "facts": script.get("facts") or [],
        "memories": [
            {"title": item.get("title"), "content": item.get("content")} for item in memories
        ],
        "avoidRepeating": [item.get("reason") for item in negative],
        "instruction": instruction,
        "reason": reason,
    }
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "材料：\n" + json.dumps(evidence, ensure_ascii=False)},
        {
            "role": "user",
            "content": (
                "按改写要求重写整条脚本。保持分镜顺序与原有编号，保留每段的 label/mode；"
                "被锁定的句子必须逐字保留；不编造价格、赠品或产品事实；"
                "改写要回应改写理由，避免重复团队记忆里已被否决的写法。"
                '输出严格 JSON：{"segments":[{"id":"","label":"","mode":"","speech":"","visual":""}]}'
            ),
        },
    ]
    skill_text = await skills_prompt()
    if skill_text:
        messages.insert(1, {"role": "system", "content": skill_text})
    try:
        active_locks = json.loads(lock_snapshot)
    except json.JSONDecodeError:
        active_locks = []
    if not isinstance(active_locks, list):
        active_locks = []
    raw = await llm.chat(messages, json_mode=True)
    segments = _normalize(_extract_json(raw), script.get("segments") or [], active_locks)

    now = _now()
    mutation = f"rewrite_{uuid.uuid4()}"
    summary = f"AI 改写：{instruction[:180]}"
    async with session_factory() as session:
        updated = await session.execute(
            text(
                """
                UPDATE scripts
                SET version = version + 1, segments = :segments, status = 'revision_ready',
                    updated_at = :now, mutation_key = :mutation
                WHERE id = :sid AND version = :expected AND status NOT IN ('rejected', 'approved')
                  AND COALESCE(
                      (SELECT value FROM app_meta WHERE key = 'sentence_locks:' || :sid), '[]'
                  ) = :locks
                """
            ),
            {
                "segments": json.dumps(segments, ensure_ascii=False, separators=(",", ":")),
                "now": now,
                "mutation": mutation,
                "sid": script_id,
                "expected": script.get("version"),
                "locks": lock_snapshot,
            },
        )
        if not updated.rowcount:
            raise ApiError(409, "脚本已产生新版本，请刷新后再改写。")
        await session.execute(
            text(
                """
                INSERT INTO script_versions (
                    id, script_id, number, segments, summary, author_name, created_at
                )
                SELECT :vid, id, version, segments, :summary, :author, :now
                FROM scripts WHERE id = :sid AND mutation_key = :mutation
                """
            ),
            {
                "vid": f"version_{uuid.uuid4()}",
                "summary": summary,
                "author": f"AI 改写 · {user.name}",
                "now": now,
                "sid": script_id,
                "mutation": mutation,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO script_checks (script_id, version, summary, checked_at)
                SELECT id, version, :summary, :now FROM scripts
                WHERE id = :sid AND mutation_key = :mutation
                """
            ),
            {"summary": summary, "now": now, "sid": script_id, "mutation": mutation},
        )
        await session.commit()

    await insert_decision(
        user.name,
        "script",
        script_id,
        "ai_rewrite",
        "pass",
        reason,
        {"instruction": instruction, "summary": summary, "ai": True},
    )
    touch_knowledge("scripts")
    return await detail(script_id, user)