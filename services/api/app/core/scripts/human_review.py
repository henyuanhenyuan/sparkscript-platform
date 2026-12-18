"""Business review applies to an explicitly manual or research-generated script version."""
import uuid
from sqlalchemy import text

from app.core import rbac
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch
from app.core.scripts.actions import timestamp
from app.core.scripts.library import locked_document


async def check_access(session, user):
    active = (await session.execute(text("SELECT is_active FROM users WHERE id=:id FOR SHARE"), {"id": user.id})).scalar()
    if not active:
        raise ApiError(403, "账号已停用。")
    rights = await rbac.permissions_for(user.id, session)
    if not {"script.read", "script.business_review"}.issubset(rights):
        raise ApiError(403, "没有业务脚本审核权限。")
    return rights


async def source_kind(session, sid):
    return (await session.execute(text("""
        SELECT CASE WHEN EXISTS(SELECT 1 FROM research_script_links WHERE script_id=s.id) THEN 'research'
                    WHEN library_origin='manual' THEN 'manual' END FROM scripts s WHERE id=:sid
    """), {"sid": sid})).scalar()


def run_view(row):
    if row is None:
        return None
    return {"id": row["id"], "status": row["status"], "baseVersion": row["base_version"],
            "newVersion": row["new_version"], "message": row["message"], "createdAt": row["created_at"].isoformat()}


async def describe(session, sid):
    from app.core.scripts.review_runs import expire
    item = (await session.execute(text("""
        SELECT s.version,s.status,l.task_id AS "taskId",l.source_snapshot->'regeneratedFrom' AS "regeneratedFrom",
               l.source_snapshot->>'generationMode' AS "generationMode"
        FROM scripts s LEFT JOIN research_script_links l ON l.script_id=s.id WHERE s.id=:sid
    """), {"sid": sid})).mappings().first()
    if item is None:
        raise ApiError(404, "找不到脚本。")
    await expire(session, sid)
    kind = await source_kind(session, sid)
    rows = (await session.execute(text("""SELECT * FROM script_human_reviews WHERE script_id=:sid
                                          ORDER BY version DESC"""), {"sid": sid})).mappings().all()
    run = (await session.execute(text("""SELECT * FROM script_human_rewrites WHERE script_id=:sid
                                         ORDER BY created_at DESC,id DESC LIMIT 1"""), {"sid": sid})).mappings().first()
    current = next((r for r in rows if r["version"] == item["version"]), None)
    can_rewrite = bool(kind and item["status"] != "approved" and (current is None or current["decision"] == "reject")
                       and (run is None or run["status"] != "running"))
    return {"scriptId": sid, **item, "eligible": bool(kind), "origin": kind, "canRewrite": can_rewrite,
            "rewrite": run_view(run), "history": [{"id": r["id"], "version": r["version"], "decision": r["decision"],
            "reason": r["reason"], "actor": r["actor_name"], "createdAt": r["created_at"].isoformat()} for r in rows]}


async def current_for_review(session, sid, version, user):
    await check_access(session, user)
    doc = await locked_document(session, sid, version)
    if not await source_kind(session, sid):
        raise ApiError(409, "该稿件使用原有管理审核流程。")
    return doc


async def decide_locked(session, doc, user, decision, reason):
    sid, version = doc["id"], doc["version"]
    params = {"sid": sid, "v": version, "decision": decision, "reason": reason.strip(),
              "actor": user.name, "uid": user.id, "now": timestamp(), "id": f"verdict_{uuid.uuid4().hex}",
              "old": doc["status"], "status": "approved" if decision == "approve" else "rejected"}
    existing = (await session.execute(text("SELECT * FROM script_human_reviews WHERE script_id=:sid AND version=:v"),
                                      params)).mappings().first()
    if existing:
        if existing["decision"] == decision and existing["reason"] == params["reason"]:
            return existing["id"]
        raise ApiError(409, "该版本已审核，请刷新查看决定。")
    if doc["status"] == "approved":
        raise ApiError(409, "这一版已定稿，请先编辑生成新版本。")
    if (await session.execute(text("""SELECT EXISTS(SELECT 1 FROM reviews WHERE script_id=:sid AND status='pending')
        OR EXISTS(SELECT 1 FROM feedback WHERE script_id=:sid AND status='submitted')"""), params)).scalar():
        raise ApiError(409, "请先处理此稿件已有的待办反馈与复核。")
    await session.execute(text("""INSERT INTO script_human_reviews(id,script_id,version,decision,reason,actor_id,actor_name)
        VALUES (:id,:sid,:v,:decision,:reason,:uid,:actor)"""), params)
    await session.execute(text("UPDATE scripts SET status=:status,updated_at=:now,mutation_key=:id WHERE id=:sid"), params)
    if decision == "approve":
        await session.execute(text("""INSERT INTO script_confirmations(script_id,version,name,confirmed_at)
            VALUES (:sid,:v,:actor,:now) ON CONFLICT(script_id,version) DO UPDATE
            SET name=excluded.name,confirmed_at=excluded.confirmed_at"""), params)
    else:
        await session.execute(text("""INSERT INTO script_status_events(id,script_id,version,action,previous_status,
            next_status,author_name,created_at) VALUES (:id,:sid,:v,'reject',:old,:status,:actor,:now)"""), params)
    return params["id"]


async def decide(sid, version, user, decision, reason):
    async with session_factory.begin() as session:
        doc = await current_for_review(session, sid, version, user)
        await decide_locked(session, doc, user, decision, reason)
        result = await describe(session, sid)
    touch("human_review")
    return result