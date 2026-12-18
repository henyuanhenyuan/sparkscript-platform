"""Business script review over HTTP, PostgreSQL, real SSE and an optional local inference service.

Set REVIEW_TEST_DATABASE_URL to an explicitly disposable review_e2e_* database migrated to head.
"""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import uuid
from urllib.parse import urlsplit
from unittest.mock import patch

import httpx


async def main():
    url = os.environ["REVIEW_TEST_DATABASE_URL"]
    parsed = urlsplit(url)
    if parsed.hostname not in ("localhost", "127.0.0.1") or not parsed.path.startswith("/review_e2e_"):
        raise RuntimeError("A separate local review_e2e_* database is required")
    os.environ["DATABASE_URL"] = url
    os.environ["SESSION_SECRET"] = secrets.token_urlsafe(40)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))
    from sqlalchemy import text
    from app.main import app
    from app.core import knowledge_sync, rbac, seed
    from app.core.scripts import review_runs as runs
    from app.core.db import engine, session_factory
    from app.core.errors import ApiError
    from app.core.llm import close_client
    from app.core.security import hash_password

    assert "/api/scripts/{sid}/human-review" in app.openapi()["paths"]
    await rbac.init_rbac()
    await seed.seed_rbac()
    uid = uuid.uuid4().hex
    email, password = uid + "@example.com", secrets.token_urlsafe(22)
    async with session_factory.begin() as session:
        assert (await session.execute(text("SELECT current_database()"))).scalar() == parsed.path[1:]
        await session.execute(text("INSERT INTO users(id,email,name,password_hash,role) VALUES (:id,:email,'员工测试',:pw,'employee')"),
                              {"id": uid, "email": email, "pw": hash_password(password)})
    headers = {"Origin": "http://business.test"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=headers["Origin"], headers=headers) as client:
        response = await client.post("/api/session", json={"email": email, "password": password})
        assert response.status_code == 200, response.text
        async def create(parts=None):
            response = await client.post("/api/scripts/library", json={"title": "业务验收", "product": "测试水杯", "creator": "绑定达人",
                "segments": parts or [{"id": "s1", "label": "开头", "speech": "欢迎来到我的直播间。", "visual": "展示水杯"}]})
            assert response.status_code == 201, response.text
            return response.json()["script"]["id"]

        plain = await create()
        plain_rejected = await client.post(f"/api/scripts/{plain}/human-review",
                                           json={"expectedVersion": 1, "decision": "reject"})
        assert plain_rejected.status_code == 200 and plain_rejected.json()["status"] == "rejected", plain_rejected.text
        assert plain_rejected.json()["history"][0]["reason"] == ""

        sid = await create()
        base = f"/api/scripts/{sid}"
        rejected = await client.post(base + "/human-review", json={"expectedVersion": 1, "decision": "reject", "reason": "第一句改成喝水场景的问题。"})
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["status"] == "rejected" and rejected.json()["rewrite"] is None
        assert (await client.post(base + "/human-review", json={"expectedVersion": 1, "decision": "approve"})).status_code == 409

        async def failing(*args):
            raise ApiError(503, "测试模型未就绪。")
        with patch.object(runs, "rewrite_script", failing):
            out = await client.post(base + "/human-rewrite", json={"expectedVersion": 1})
        assert "event: error" in out.text and "event: complete" not in out.text, out.text
        retry = (await client.get(base + "/human-review")).json()
        assert retry["version"] == 1 and retry["canRewrite"] and retry["rewrite"]["status"] == "error"

        direct = await create()
        with patch.object(runs, "rewrite_script", failing):
            direct_out = await client.post(f"/api/scripts/{direct}/human-rewrite", json={"expectedVersion": 1})
        assert "event: start" in direct_out.text and "event: error" in direct_out.text, direct_out.text
        direct_state = (await client.get(f"/api/scripts/{direct}/human-review")).json()
        assert direct_state["version"] == 1 and direct_state["canRewrite"]
        assert direct_state["history"][0]["reason"] == ""

        async def successful(doc, reason, instructions, evidence, locked, progress):
            await progress("segment", "测试改稿", index=0)
            return [{**doc["segments"][0], "speech": "工作时也常忘记喝水吗？"}]
        if os.getenv("REVIEW_LIVE_MODEL") == "1":
            success = await client.post(base + "/human-rewrite", json={"expectedVersion": 1})
            live_empty = await create()
            live_base = f"/api/scripts/{live_empty}"
            empty_out = await client.post(live_base + "/human-rewrite",
                                          json={"expectedVersion": 1, "segmentIds": ["s1"]})
            assert "event: complete" in empty_out.text and "event: error" not in empty_out.text, empty_out.text
            empty_script = (await client.get(live_base)).json()["script"]
            assert empty_script["version"] == 2
            assert empty_script["segments"][0]["speech"] != "欢迎来到我的直播间。"
        else:
            with patch.object(runs, "rewrite_script", successful):
                success = await client.post(base + "/human-rewrite", json={"expectedVersion": 1})
        assert "event: start" in success.text and "event: progress" in success.text and "event: complete" in success.text, success.text
        updated = (await client.get(base)).json()["script"]
        assert (updated["version"], updated["creator"], updated["status"]) == (2, "绑定达人", "needs_work")
        assert updated["segments"][0]["id"] == "s1" and updated["segments"][0]["speech"] != "欢迎来到我的直播间。"
        replay = await client.get(base + "/human-rewrite/" + success.headers["X-Run-ID"] + "/events")
        assert "event: complete" in replay.text
        approved = await client.post(base + "/human-review", json={"expectedVersion": 2, "decision": "approve"})
        assert approved.json()["status"] == "approved" and len(approved.json()["history"]) == 2
        async with session_factory() as session:
            assert (await session.execute(text("SELECT count(*) FROM script_confirmations WHERE script_id=:id AND version=2"),
                                         {"id": sid})).scalar() == 1
        assert (await client.post(base + "/human-review", json={"expectedVersion": 1, "decision": "approve"})).status_code == 409
        assert (await client.post(base + "/human-rewrite", json={"expectedVersion": 2, "instructions": "无效"})).status_code == 409

        sid = await create()
        base = f"/api/scripts/{sid}"
        ready, release = asyncio.Event(), asyncio.Event()
        async def delayed(doc, *rest):
            ready.set()
            await release.wait()
            return [{**doc["segments"][0], "speech": "过期的模型输出"}]
        with patch.object(runs, "rewrite_script", delayed):
            req = asyncio.create_task(client.post(base + "/human-rewrite", json={"expectedVersion": 1, "instructions": "改开头"}))
            await asyncio.wait_for(ready.wait(), 6)
            conflict = await client.post(base + "/human-rewrite", json={"expectedVersion": 1, "instructions": "另一条不同意见"})
            assert conflict.status_code == 409
            edited = await client.patch(base + "/content", json={"expectedVersion": 1, "title": "人工最新版本"})
            assert edited.status_code == 200, edited.text
            release.set()
            stale = await req
            assert "event: error" in stale.text and "event: complete" not in stale.text
        new = (await client.get(base)).json()["script"]
        assert new["version"] == 2 and new["title"] == "人工最新版本" and new["segments"][0]["speech"] != "过期的模型输出"
        async with session_factory.begin() as session:
            snapshots = (await session.execute(text("SELECT number,metadata_snapshot,segments FROM script_versions WHERE script_id=:id ORDER BY number"),
                                               {"id": sid})).mappings().all()
            assert [v["number"] for v in snapshots] == [1,2]
            assert snapshots[0]["metadata_snapshot"]["creator"] == "绑定达人"
            await session.execute(text("UPDATE scripts SET library_origin=NULL WHERE id=:sid"), {"sid":sid})
        assert not (await client.get(base + "/human-review")).json()["eligible"]
        denied = await client.post(base + "/human-review",json={"expectedVersion":2,"decision":"approve"})
        assert denied.status_code == 409
        link = "https://example.com/fixture-video"
        reference = {"name":"测试来源","url":link,"scope":"百应原文"}
        async with session_factory.begin() as session:
            # Model a linked historical research draft from the persisted source snapshot.
            test_task = "review_" + uuid.uuid4().hex
            study = {"scriptId":sid,"buyin":[{"id":"e1","url":link}],"points":[{"label":"便于携带",
                     "evidence":[{"videoId":"e1","quote":"出门随身带"}]}]}
            await session.execute(text("INSERT INTO product_research(id,revision,payload,updated_at) VALUES (:id,1,CAST(:body AS jsonb),now())"),
                                  {"id":test_task,"body":json.dumps(study)})
            await session.execute(text('UPDATE scripts SET "references"=:refs WHERE id=:sid'),
                                  {"sid":sid,"refs":json.dumps([reference])})
            await session.execute(text("INSERT INTO research_script_links(task_id,script_id) VALUES (:tid,:sid)"), {"tid":test_task,"sid":sid})
        assert (await client.get(base + "/human-review")).json()["origin"] == "research"
        async def research_rewrite(doc, reason, instructions, evidence, locked, progress):
            assert doc["references"] == [reference] and evidence[0]["quotes"] == ["出门随身带"]
            return await successful(doc, reason, instructions, evidence, locked, progress)
        with patch.object(runs, "rewrite_script", research_rewrite):
            research_out = await client.post(base + "/human-rewrite",json={"expectedVersion":2,"instructions":"依据便携卖点改写"})
        assert "event: complete" in research_out.text
        latest = (await client.get(base)).json()["script"]
        assert (latest["version"],latest["references"],latest["creator"]) == (3,[reference],"绑定达人")
        parts = [{"id": "hook", "label": "开头", "speech": "开头已锁定。"},
                 {"id": "body", "label": "产品", "speech": "请改这段。"},
                 {"id": "end", "label": "结尾", "speech": "保留收尾。"}]
        sid = await create(parts)
        base = f"/api/scripts/{sid}"
        async with session_factory.begin() as session:
            await session.execute(text("INSERT INTO app_meta(key,value) VALUES (:key,:locks)"),
                                  {"key": "sentence_locks:" + sid, "locks": json.dumps([{"segmentId": "hook"}])})
        request = {"expectedVersion": 1, "instructions": "写得口语些", "segmentIds": ["body"]}
        for ids, status in (([], 400), (["body", "body"], 422), (["missing"], 422), (["hook"], 409)):
            invalid = await client.post(base + "/human-rewrite", json={**request, "segmentIds": ids})
            assert invalid.status_code == status, (ids, invalid.status_code, invalid.text)
        assert (await client.get(base + "/human-review")).json()["history"] == []
        ready, release = asyncio.Event(), asyncio.Event()
        async def out_of_scope(doc, reason, instructions, evidence, protected, progress, *, selected_ids):
            assert protected == {"hook", "end"}
            assert selected_ids == ["body"]
            ready.set()
            await release.wait()
            return [*doc["segments"][:2], {**doc["segments"][2], "speech": "越界改动"}]
        with patch.object(runs, "rewrite_script", out_of_scope):
            running = asyncio.create_task(client.post(base + "/human-rewrite", json=request))
            await asyncio.wait_for(ready.wait(), 6)
            other = await client.post(base + "/human-rewrite", json={**request, "segmentIds": ["end"]})
            assert other.status_code == 409
            release.set()
            failed = await running
        assert "event: error" in failed.text
        assert (await client.get(base)).json()["script"]["version"] == 1
        async def selected_only(doc, *args, selected_ids):
            assert selected_ids == ["body"]
            return [doc["segments"][0], {**doc["segments"][1], "speech": "口语表达。"}, doc["segments"][2]]
        with patch.object(runs, "rewrite_script", selected_only):
            scoped = await client.post(base + "/human-rewrite", json=request)
        assert "event: complete" in scoped.text
        replay = await client.get(base + "/human-rewrite/" + scoped.headers["X-Run-ID"] + "/events")
        first = next(json.loads(line[6:]) for line in replay.text.splitlines() if line.startswith("data: "))
        assert first["segmentIds"] == ["body"] and first["editableSegmentIds"] == ["body"]
        assert [p["speech"] for p in (await client.get(base)).json()["script"]["segments"]] == [
            "开头已锁定。", "口语表达。", "保留收尾。"]
        print("PASS manual/research eligibility, independent rejection, failed retry, same-ID rewrite, approval, stale versions, SSE replay")
    await runs.shutdown()
    await knowledge_sync.stop()
    await close_client()
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())