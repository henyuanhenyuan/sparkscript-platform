"""Delete the explicitly selected library records as one version-checked operation."""

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.api.research import body
from app.core import auth, knowledge_sync
from app.core.research import store as research_store
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.request import check_origin

router = APIRouter(prefix="/libraries", tags=["libraries"],
                   dependencies=[Depends(auth.require_permission("library.delete"))])
Library = Literal["scripts", "creators", "memory", "hooks"]
# SQL identifiers are always picked from this closed mapping.
TABLES = {"scripts": ("scripts", "version", "script"), "creators": ("creators", "revision", "creator"),
          "memory": ("memories", "revision", "memory"), "hooks": ("hooks", "revision", "hook")}


class Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=200)
    revision: int = Field(gt=0)


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    items: list[Item] = Field(min_length=1)


async def unlink_scripts(session, ids):
    params = {"ids": ids}
    rewriting = (await session.execute(text("""
        SELECT 1 FROM script_human_rewrites WHERE script_id=ANY(CAST(:ids AS text[]))
        AND status='running' AND heartbeat >= now()-interval '120 seconds' LIMIT 1
    """), params)).scalar()
    if rewriting:
        raise ApiError(409, "选中的脚本正在由 AI 重写，请在本次重写结束后删除。")
    # A removed result can be regenerated from its saved research. Earlier materials stay intact.
    tasks = (await session.execute(text("""
        SELECT payload FROM product_research WHERE payload->>'scriptId'=ANY(CAST(:ids AS text[]))
            OR id IN (SELECT task_id FROM research_script_links WHERE script_id=ANY(CAST(:ids AS text[])))
        ORDER BY id FOR UPDATE
    """), params)).scalars().all()
    for task in tasks:
        changed = False
        if "scriptResults" in task:
            kept = [r for r in task["scriptResults"] if r["scriptId"] not in ids]
            if len(kept) != len(task["scriptResults"]):
                if kept:
                    task["scriptResults"] = kept
                else:
                    task.pop("scriptResults", None)
                accepted = set(task.get("acceptedIds") or [])
                covered = {r.get("benchmarkId") for r in kept}
                complete = bool(kept) and (not accepted or accepted.issubset(covered))
                task["scriptId"] = kept[0]["scriptId"] if complete else None
                changed = True
        if task.get("scriptId") in ids:
            task["scriptId"] = None
            changed = True
        if not changed:
            continue
        task.pop("generation", None)
        await research_store._update(session, task)

    await session.execute(text("""
        UPDATE product_tasks SET revision=revision+1, updated_at=:now,
            payload=CAST((CAST(payload AS jsonb) || jsonb_build_object(
                'revision',revision+1, 'updatedAt',CAST(:now AS text), 'pipelineCompleted',false,
                'scriptIds',(CAST(payload AS jsonb)->'scriptIds') - CAST(:ids AS text[]))) AS text)
        WHERE (CAST(payload AS jsonb)->'scriptIds') ?| CAST(:ids AS text[])
    """), {**params, "now": research_store.timestamp()})
    await session.execute(text("""
        DELETE FROM knowledge_documents WHERE kind='feedback' AND source_id IN
            (SELECT id FROM feedback WHERE script_id=ANY(CAST(:ids AS text[])))
    """), params)
    for child in ("feedback", "reviews", "script_status_events", "script_confirmations",
                  "script_checks", "rewrite_jobs", "script_versions"):
        await session.execute(text(f"DELETE FROM {child} WHERE script_id=ANY(CAST(:ids AS text[]))"), params)
    await session.execute(text("""
        DELETE FROM app_meta WHERE split_part(key,':',1) IN
           ('script-task','script_audit','pending_audit','sentence_locks','sentence_mode','review_direction_locks_v19')
           AND split_part(key,':',2)=ANY(CAST(:ids AS text[]))
    """), params)


@router.post("/{library}/delete")
async def delete_selected(library: Library, request: Request):
    check_origin(request)
    selection = await body(request, Selection, 4_000_000)
    expected = {item.id: item.revision for item in selection.items}
    if len(expected) != len(selection.items):
        raise ApiError(400, "请勿重复选择同一条资料。")
    table, version_column, kind = TABLES[library]
    ids = sorted(expected)
    async with session_factory.begin() as session:
        # A concurrent rebuild must finish before removing cached source chunks.
        await session.execute(text("SELECT pg_advisory_xact_lock(734509112)"))
        rows = await session.execute(text(f"""
            SELECT id,{version_column} FROM {table}
            WHERE id=ANY(CAST(:ids AS text[])) ORDER BY id FOR UPDATE
        """), {"ids": ids})
        if dict(rows.all()) != expected:
            raise ApiError(409, "选中的资料已被修改或删除，请刷新列表后重新选择。")
        if library == "scripts":
            await unlink_scripts(session, ids)
        source_ids = [f"memory:{item}" for item in ids] if library == "memory" else ids
        await session.execute(text("""
            DELETE FROM knowledge_documents WHERE kind=:kind AND source_id=ANY(CAST(:ids AS text[]))
        """), {"kind": kind, "ids": source_ids})
        await session.execute(text(f"DELETE FROM {table} WHERE id=ANY(CAST(:ids AS text[]))"), {"ids": ids})
    knowledge_sync.touch("library_delete")
    return {"deleted": len(ids)}