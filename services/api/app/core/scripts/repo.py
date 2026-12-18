import asyncio
import hashlib
import json
import re

from sqlalchemy import text

from app.core import rbac
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError

ID_PATTERN = re.compile(r"^[a-zA-Z0-9_\-/]+$")

SCRIPT_SELECTION = """
SELECT s.*,
    (SELECT count(*) FROM feedback f WHERE f.script_id = s.id) AS feedback_count,
    (SELECT version FROM script_status_events e
        WHERE e.script_id = s.id AND e.version = s.version AND e.action = 'reject'
        ORDER BY e.id DESC LIMIT 1) AS rejection_version,
    (SELECT author_name FROM script_status_events e
        WHERE e.script_id = s.id AND e.version = s.version AND e.action = 'reject'
        ORDER BY e.id DESC LIMIT 1) AS rejection_name,
    (SELECT created_at FROM script_status_events e
        WHERE e.script_id = s.id AND e.version = s.version AND e.action = 'reject'
        ORDER BY e.id DESC LIMIT 1) AS rejection_at,
    (SELECT previous_status FROM script_status_events e
        WHERE e.script_id = s.id AND e.version = s.version AND e.action = 'reject'
        ORDER BY e.id DESC LIMIT 1) AS rejection_previous_status,
    (SELECT value FROM app_meta WHERE key = 'script_audit:' || s.id || ':' || s.version) AS audit_json,
    (SELECT value FROM app_meta WHERE key = 'sentence_locks:' || s.id) AS sentence_locks_json,
    (SELECT value FROM app_meta WHERE key = 'sentence_mode:' || s.id) AS sentence_mode,
    (SELECT value FROM app_meta WHERE key = 'pending_audit:' || s.id || ':' || s.version) AS pending_audit_json,
    c.version AS check_version, c.summary AS check_summary, c.checked_at AS check_at,
    cf.version AS confirmation_version, cf.name AS confirmation_name, cf.confirmed_at AS confirmation_at
FROM scripts s
LEFT JOIN script_checks c ON c.script_id = s.id AND c.version = s.version
LEFT JOIN script_confirmations cf ON cf.script_id = s.id AND cf.version = s.version
"""

WORKFLOW_RULES = [
    {
        "id": "workflow-evidence-pipeline",
        "title": "百应提卖点，抖音找对标，两步不能合并",
        "detail": "第一步按近30天结算金额取Top10，从中选3—4条提炼一个主卖点和2—3个辅助卖点，保留达人完整原话与内部时间结构。第二步用这些卖点加产品类目在抖音页面独立搜索，点赞优先，提交链接、开头画面和借鉴理由。百应榜单与历史库都不能冒充当期抖音搜索结果。",
        "example": "由get_product_pipeline返回唯一下一步及缺口；save_product_research校验来源、商品、时间窗口、引用原文、搜索词与版本。只有第二步合格候选交人工采用，之后才能适配改写。未知数据留空并报告缺口，不能伪造材料完成状态。",
    },
    {
        "id": "workflow-benchmark-gate",
        "title": "先选对标，再适配改写，不得跳步",
        "detail": "添加候选、提炼Top10卖点、历史认可都不等于本任务采用。小伙伴在当期对标保存判断并勾选本次采用，才可进入达人适配；适配完成才能生成、关联脚本。候选或任务变更撤回采用后，下游立即暂停。",
        "example": "反馈无需复核不等于取消选对标。AI不能代替员工采用；接口和自动改稿在写入前核对当前任务及采用版本。",
    },
    {
        "id": "workflow-product-scope",
        "title": "多产品可以并行，任务材料必须独立",
        "detail": "通用改写判断可以共用；商品与规格、已采用对标及借鉴范围、达人要求、员工反馈和稿件版本，按产品任务分别处理。一个视频在其他任务被认可，不代表本任务也已采用。跨产品借开头仍然可以，但必须符合本任务的选择与借鉴理由。",
        "example": "改稿与回写前，由 AI 核对当前任务、商品、达人、脚本、版本和反馈归属。发现混用只修正受影响的任务，其他任务继续。员工无需多填表或逐条复核反馈。",
    },
    {
        "id": "workflow-selling-points",
        "title": "通常讲透 2–3 个卖点，让下一段接得上",
        "detail": "核心卖点讲透，再用不同的辅助卖点补充价值。删掉的是重复和废话，不是卖点层次。换部位、换形容词反复讲同一效果，不算增加卖点；价格和促单也不能代替产品价值。",
        "example": "下一段通过因果、递进、回应顾虑或延伸场景接住上一段，并有对应画面。具体卖点组合、顺序和篇幅根据产品事实、对标节奏与达人来选，不固定套用三段，也不靠堆“而且”凑长度。",
    },
]

MANUALLY_RETRYABLE = {
    "generation_failed",
    "invalid_output",
    "local_review_unavailable",
    "review_evidence_invalid",
    "save_failed",
}


def validate_id(value: str) -> str:
    if not value or len(value) > 100 or not ID_PATTERN.match(value):
        raise ApiError(400, "编号格式不正确。")
    return value


def _json(value, default):
    return json.loads(value) if value else default


def script_document(row) -> dict:
    segments = _json(row["segments"], [])
    word_count = sum(len(re.sub(r"\s", "", part.get("speech", ""))) for part in segments)
    return {
        "id": row["id"],
        "title": row["title"],
        "creator": row["creator"],
        "product": row["product"],
        "status": row["status"],
        "version": row["version"],
        "segments": segments,
        "references": _json(row["references"], []),
        "tags": _json(row["tags"], []),
        "facts": _json(row["facts"], []),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "wordCount": word_count,
    }


def script_from(row) -> dict:
    script = script_document(row)
    script.update(sentenceMode=row["sentence_mode"] == "true",
                  sentenceLocks=_json(row["sentence_locks_json"], []),
                  feedbackCount=int(row["feedback_count"]))
    if row["status"] == "rejected" and row["rejection_version"] is not None:
        script["rejection"] = {
            "version": row["rejection_version"],
            "name": row["rejection_name"],
            "rejectedAt": row["rejection_at"],
            "previousStatus": row["rejection_previous_status"],
        }
    if row["pending_audit_json"]:
        script["pendingAudit"] = json.loads(row["pending_audit_json"])
    if row["check_version"] is not None:
        check = {
            "version": row["check_version"],
            "summary": row["check_summary"],
            "checkedAt": row["check_at"],
        }
        if row["audit_json"]:
            check["audit"] = json.loads(row["audit_json"])
        script["aiCheck"] = check
    if row["confirmation_version"] is not None:
        script["confirmation"] = {
            "version": row["confirmation_version"],
            "name": row["confirmation_name"],
            "confirmedAt": row["confirmation_at"],
        }
    return script


def feedback_from(row, user_id: str) -> dict:
    item = {
        "id": row["id"],
        "scriptId": row["script_id"],
        "segmentId": row["segment_id"],
        "baseVersion": row["base_version"],
        "originalText": row["original_text"],
        "proposedText": row["proposed_text"],
        "proposedVisual": row["proposed_visual"],
        "reason": row["reason"],
        "tags": _json(row["tags"], []),
        "referenceUrl": row["reference_url"] or "",
        "authorName": row["author_name"],
        "status": row["status"],
        "revision": row["revision"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
        "canEdit": row["author_session_id"] == user_id and row["status"] == "draft",
        "canReview": row["author_session_id"] == user_id and row["status"] in ("draft", "submitted"),
    }
    if row.get("script_title"):
        item["scriptTitle"] = row["script_title"]
    if row.get("segment_label"):
        item["segmentLabel"] = row["segment_label"]
    if row.get("resolution"):
        item["resolution"] = row["resolution"]
    return item


def review_from(row) -> dict:
    item = {
        "id": row["id"],
        "scriptId": row["script_id"],
        "authorName": row["author_name"],
        "status": row["status"],
        "feedbackIds": _json(row["feedback_ids"], []),
        "createdAt": row["created_at"],
    }
    if row.get("script_title"):
        item["scriptTitle"] = row["script_title"]
    if row.get("completed_at"):
        item["completedAt"] = row["completed_at"]
    if row.get("summary"):
        item["summary"] = row["summary"]
    return item


def version_from(row) -> dict:
    version = {
        "id": row["id"],
        "number": row["number"],
        "segments": _json(row["segments"], []),
        "summary": row["summary"],
        "authorName": row["author_name"],
        "createdAt": row["created_at"],
    }
    if row.get("metadata_snapshot"):
        version["metadata"] = row["metadata_snapshot"]
    return version


async def load_script(script_id: str) -> dict:
    validate_id(script_id)
    async with session_factory() as session:
        row = (
            await session.execute(
                text(f"{SCRIPT_SELECTION} WHERE s.id = :id"),
                {"id": script_id},
            )
        ).mappings().first()
    if not row:
        raise ApiError(404, "找不到这份脚本。")
    return script_from(row)


async def user_payload(user: CurrentUser) -> dict:
    return {
        "authenticated": True,
        "name": user.name,
        "isAdmin": await rbac.allowed(user.id, "user.manage"),
        "selfHosted": settings.self_hosted,
    }


async def _fetch(sql: str, params: dict | None = None):
    async with session_factory() as session:
        return (await session.execute(text(sql), params or {})).mappings().all()


async def _value(value):
    return value


async def detail(script_id: str, user: CurrentUser) -> dict:
    script, versions, feedback, reviews, events = await asyncio.gather(
        load_script(script_id),
        _fetch(
            "SELECT * FROM script_versions WHERE script_id = :id ORDER BY number DESC",
            {"id": script_id},
        ),
        _fetch(
            "SELECT * FROM feedback WHERE script_id = :id ORDER BY created_at DESC, id DESC",
            {"id": script_id},
        ),
        _fetch(
            "SELECT * FROM reviews WHERE script_id = :id ORDER BY created_at DESC, id DESC",
            {"id": script_id},
        ),
        _fetch(
            "SELECT * FROM script_status_events WHERE script_id = :id ORDER BY id DESC",
            {"id": script_id},
        ),
    )
    return {
        "script": script,
        "versions": [version_from(row) for row in versions],
        "feedback": [feedback_from(row, user.id) for row in feedback],
        "reviews": [review_from(row) for row in reviews],
        "statusHistory": [
            {
                "id": row["id"],
                "version": row["version"],
                "action": row["action"],
                "previousStatus": row["previous_status"],
                "nextStatus": row["next_status"],
                "authorName": row["author_name"],
                "createdAt": row["created_at"],
            }
            for row in events
        ],
        "user": await user_payload(user),
    }


async def get_workbench(user: CurrentUser) -> dict:
    scripts, feedback, reviews, rules = await asyncio.gather(
        _fetch(f"{SCRIPT_SELECTION} ORDER BY s.updated_at DESC, s.id"),
        _fetch(
            """
            SELECT f.*, s.title AS script_title,
                (SELECT elem->>'label'
                 FROM jsonb_array_elements(v.segments::jsonb) elem
                 WHERE elem->>'id' = f.segment_id LIMIT 1) AS segment_label
            FROM feedback f
            JOIN scripts s ON s.id = f.script_id
            LEFT JOIN script_versions v ON v.script_id = f.script_id AND v.number = f.base_version
            ORDER BY f.created_at DESC, f.id
            """
        ),
        _fetch(
            """
            SELECT r.*, s.title AS script_title
            FROM reviews r JOIN scripts s ON s.id = r.script_id
            ORDER BY r.created_at DESC, r.id
            """
        ),
        _fetch("SELECT * FROM rules ORDER BY id"),
    )

    workflow_ids = {rule["id"] for rule in WORKFLOW_RULES}
    db_rules = [
        {
            "id": row["id"],
            "title": row["title"],
            "detail": row["detail"],
            "example": row["example"] if row["example"] else None,
        }
        for row in rules
        if row["id"] not in workflow_ids
    ]
    # product_tasks imports script_actions, which imports this module; import lazily.
    from app.core.home_queue import build_home_queue
    from app.core.product_tasks import collection_status, list_tasks

    can_read_tasks = await rbac.allowed(user.id, "task.read")
    script_items = [script_from(row) for row in scripts]
    feedback_items = [feedback_from(row, user.id) for row in feedback]
    tasks, collection, rewrite, userinfo = await asyncio.gather(
        list_tasks() if can_read_tasks else _value([]),
        collection_status() if can_read_tasks else _value({}),
        automatic_rewrite_status(),
        user_payload(user),
    )
    queues = build_home_queue(
        tasks=tasks,
        scripts=script_items,
        feedback=feedback_items,
        rewrite=rewrite,
        collection=collection,
        include_tasks=can_read_tasks,
    )
    return {
        "scripts": script_items,
        "feedback": feedback_items,
        "reviews": [review_from(row) for row in reviews],
        "rules": WORKFLOW_RULES + db_rules,
        "queues": queues,
        "user": userinfo,
        "project": {"name": "脚本共创工作台", "subtitle": "反馈保存即待修改 · 保留每个版本"},
        "automaticRewrite": rewrite,
    }


def employee_retry_key(script_id: str, state: dict) -> str:
    payload = json.dumps(
        {
            "reason": state["reason"],
            "version": state["version"],
            "feedbackIds": sorted(state["feedbackIds"]),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return f"employee_retry:{script_id}:{hashlib.sha256(payload.encode()).hexdigest()}"


async def automatic_rewrite_status() -> dict:
    enabled = bool(settings.rewrite_worker_token)
    if not enabled:
        return {"enabled": False, "online": False, "jobs": []}

    async with session_factory() as session:
        seen = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = 'rewrite_worker_seen'")
            )
        ).mappings().first()
        jobs = (
            await session.execute(
                text("SELECT script_id, status, last_error FROM rewrite_jobs WHERE status != 'idle'")
            )
        ).mappings().all()
        states = {}
        used = {}
        if jobs:
            failure_keys = [f"rewrite_failure:{job['script_id']}" for job in jobs]
            failures = {
                row["key"]: json.loads(row["value"])
                for row in (
                    await session.execute(
                        text("SELECT key, value FROM app_meta WHERE key = ANY(:keys)"),
                        {"keys": failure_keys},
                    )
                ).mappings().all()
            }
            states = {
                job["script_id"]: failures.get(f"rewrite_failure:{job['script_id']}")
                for job in jobs
            }
            retry_keys = {
                employee_retry_key(script_id, state): script_id
                for script_id, state in states.items()
                if state
            }
            used = {job["script_id"]: False for job in jobs}
            if retry_keys:
                for row in (
                    await session.execute(
                        text("SELECT key FROM app_meta WHERE key = ANY(:keys)"),
                        {"keys": list(retry_keys)},
                    )
                ).mappings().all():
                    script_id = retry_keys.get(row["key"])
                    if script_id:
                        used[script_id] = True

    now_ms = int(__import__("time").time() * 1000)
    result = []
    for job in jobs:
        state = states.get(job["script_id"])
        can_retry = (
            job["status"] == "failed"
            and state is not None
            and state.get("reason") in MANUALLY_RETRYABLE
            and not used.get(job["script_id"])
        )
        reason = state.get("reason") if state else None
        if can_retry:
            hint = "可继续处理已保存反馈，无需重新提交。"
        elif reason == "local_review_failed":
            hint = "请查看候选稿及具体未落实意见，补充修改意见后继续。"
        elif reason == "audit_failed":
            hint = "请查看终审原因；当前稿不会自动重复终审。"
        elif used.get(job["script_id"]):
            hint = "本轮已人工恢复过；请先修正失败原因或补充意见。"
        else:
            hint = None
        item = {
            "scriptId": job["script_id"],
            "status": job["status"],
            "lastError": job["last_error"],
            "failureReason": reason,
            "canRetry": can_retry,
        }
        if hint:
            item["retryHint"] = hint
        result.append(item)

    return {
        "enabled": True,
        "online": int(seen["value"]) > now_ms - 90_000 if seen and seen["value"] else False,
        "jobs": result,
    }