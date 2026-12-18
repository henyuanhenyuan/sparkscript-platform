"""Library mutations through ASGI on a disposable migrated PostgreSQL database."""

import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api import creators as creator_api, hooks as hook_api, library_deletion, memories as memory_api, script_library, scripts
from app.core import auth, creators, hooks, memories, rbac
from app.core.config import settings
from app.core.errors import ApiError
from app.core.seed import BUILTIN_ROLES

ORIGIN = "http://library-fixture.test"


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires the migrated disposable PostgreSQL database")
class LibraryOperationsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(engine.dispose)
        self.connection = await engine.connect()
        self.addAsyncCleanup(self.connection.close)
        transaction = await self.connection.begin()
        self.addAsyncCleanup(transaction.rollback)
        factory = async_sessionmaker(self.connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
        for module in (creators, hooks, library_deletion, memories, script_library, scripts):
            self.enterContext(patch.object(module, "session_factory", factory))
        for module in (creators, hooks, memories):
            self.enterContext(patch.object(module, "touch_knowledge"))
        self.enterContext(patch.object(library_deletion.knowledge_sync, "touch"))
        self.enterContext(patch.object(script_library, "touch"))

        async def current_user(request):
            role = request.headers.get("X-Test-Role")
            if role in BUILTIN_ROLES:
                return auth.CurrentUser(role, f"{role}@example.test", role, [role])
            return None

        def permits(role, permission):
            permissions = BUILTIN_ROLES[role][1]
            return permission in permissions or "*" in permissions

        self.enterContext(patch.object(auth, "current_user", current_user))
        self.enterContext(patch.object(rbac, "permits", permits))
        app = FastAPI()
        for module in (creator_api, hook_api, library_deletion, memory_api, scripts):
            app.include_router(module.router, prefix="/api")

        @app.exception_handler(ApiError)
        async def handle_error(_, exc):
            return JSONResponse(status_code=exc.status, content={"error": exc.message, **exc.details})

        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN, "X-Test-Role": "root"},
        ))

    async def create(self, path, key, data):
        response = await self.client.post(f"/api/{path}", json=data)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()[key]

    async def delete(self, library, items, **kwargs):
        return await self.client.post(f"/api/libraries/{library}/delete", json={"items": items}, **kwargs)

    async def index(self, kind, source_id):
        await self.connection.execute(text("""
            INSERT INTO knowledge_documents (id,kind,source_id,title,content,metadata,content_hash,updated_at)
            VALUES (:id,:kind,:id,'索引标题','索引内容','{}','hash','now')
        """), {"id": source_id, "kind": kind})

    async def test_creator_create_filter_archive_and_duplicate_names(self):
        sample = await self.create("creators", "creator", {
            "name": "达人甲", "category": "水具", "style": "示范杯口", "tags": ["生活感"],
        })
        duplicate = await self.client.post("/api/creators", json={"name": sample["name"]})
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        filtered = await self.client.get("/api/creators", params={"q": "示范", "category": "水具"})
        self.assertEqual(filtered.json()["creators"], [sample])
        url = f"/api/creators/{sample['id']}"
        changed = await self.client.patch(url, json={"status": "archived", "expectedRevision": 1})
        self.assertEqual(changed.status_code, 200, changed.text)
        self.assertEqual(changed.json()["creator"]["styleTags"], [{"source": "manual", "label": "生活感"}])
        stale = await self.client.patch(url, json={"status": "active", "expectedRevision": 1})
        self.assertEqual(stale.status_code, 409, stale.text)
        archived = await self.client.get("/api/creators", params={"status": "archived"})
        self.assertEqual([item["id"] for item in archived.json()["creators"]], [sample["id"]])
        restored = await self.client.patch(url, json={"status": "active", "expectedRevision": 2})
        self.assertEqual(restored.json()["creator"]["revision"], 3)

    async def test_hook_readiness_duplicate_url_filters_and_archive(self):
        source = "https://example.test/video/1"
        form = {"title": "称量示范", "sourceUrl": source + "?utm_source=fixture", "sourceProduct": "水杯"}
        draft = await self.create("hooks", "hook", form)
        self.assertEqual(draft["sourceUrl"], source)
        duplicate = await self.client.post("/api/hooks", json={**form, "sourceUrl": source})
        self.assertEqual(duplicate.status_code, 409, duplicate.text)
        url = f"/api/hooks/{draft['id']}"
        self.assertEqual((await self.client.get(url)).json()["hook"], draft)
        update = {**form, "status": "ready", "expectedRevision": 1}
        self.assertEqual((await self.client.patch(url, json=update)).status_code, 400)
        update |= {"openingText": "你信吗？", "visualNotes": "电子秤", "audioNotes": "清晰旁白", "whyItWorks": "反差",
                   "suitableFor": "日用品", "unsuitableFor": "虚构数据", "needs": ["便携"],
                   "videoReviewed": True, "audioReviewed": True,
                   "metrics": {"likes": 0, "observedOn": "2026-12-04", "evidenceUrl": source}}
        ready = await self.client.patch(url, json=update)
        self.assertEqual(ready.status_code, 200, ready.text)
        filtered = await self.client.get("/api/hooks", params={"status": "ready", "need": "便携", "query": "电子秤"})
        self.assertEqual(filtered.json()["hooks"], [ready.json()["hook"]])
        self.assertEqual((await self.client.patch(url, json=update)).status_code, 409)
        archived = await self.client.patch(url, json=update | {"status": "archived", "expectedRevision": 2})
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertEqual(archived.json()["hook"]["status"], "archived")

    async def test_current_hook_list_excludes_archived_payloads(self):
        statuses = ["ready", "pending", *(["archived"] * 50)]
        rows = []
        for i, status in enumerate(statuses):
            hook = {"id": f"hook-{i:02d}", "title": f"测试开头 {i}", "openingText": "演示便携测试" * 16,
                    "status": status, "sourceUrl": f"https://example.test/video/{i}"}
            rows.append({**hook, "payload": json.dumps(hook, ensure_ascii=False)})
        await self.connection.execute(text("""
            INSERT INTO hooks (id,revision,status,title,source_url,payload,created_at,updated_at)
            VALUES (:id,1,:status,:title,:sourceUrl,:payload,'now','now')
        """), rows)
        unfiltered = await self.client.get("/api/hooks")
        current = await self.client.get("/api/hooks", params={"status": "current"})
        self.assertEqual(len(unfiltered.json()["hooks"]), len(statuses))
        self.assertEqual([hook["id"] for hook in current.json()["hooks"]], ["hook-01", "hook-00"],
                         f"Unfiltered response had {len(unfiltered.content)} bytes")
        self.assertLess(len(current.content), len(unfiltered.content) // 10)

    async def test_selected_delete_is_atomic_and_removes_the_corresponding_index(self):
        first = await self.create("memories", "memory", {"scope": "global", "title": "先删", "content": "规则甲"})
        second = await self.create("memories", "memory", {"scope": "global", "title": "后删", "content": "规则乙"})
        for memory in (first, second):
            await self.index("memory", f"memory:{memory['id']}")
        items = [{"id": memory["id"], "revision": memory["revision"]} for memory in (first, second)]
        stale = await self.delete("memory", [items[0], {**items[1], "revision": 2}])
        self.assertEqual(stale.status_code, 409, stale.text)
        response = await self.client.get("/api/memories")
        self.assertEqual({item["id"] for item in response.json()["memories"]}, {first["id"], second["id"]})
        self.assertEqual((await self.delete("memory", items, headers={"X-Test-Role": "employee"})).status_code, 403)
        self.assertEqual((await self.delete("memory", [items[0], items[0]])).status_code, 400)
        self.assertEqual((await self.delete("memory", items[:1])).json(), {"deleted": 1})
        remaining = await self.connection.execute(text("SELECT source_id FROM knowledge_documents"))
        self.assertEqual(remaining.scalars().all(), [f"memory:{second['id']}"])

    async def test_script_delete_removes_versions_index_and_legacy_task_metadata(self):
        script = await self.create("scripts/library", "script", {"title": "演示稿", "product": "水杯",
                                                                  "segments": [{"label": "开头", "speech": "称一下"}]})
        script_id = script["id"]
        await self.index("script", script_id)
        legacy_key = f"script-task:{script_id}"
        await self.connection.execute(text("INSERT INTO app_meta VALUES (:key,'old-task')"), {"key": legacy_key})
        deleted = await self.delete("scripts", [{"id": script_id, "revision": script["version"]}])
        self.assertEqual(deleted.status_code, 200, deleted.text)
        for query in ("SELECT 1 FROM scripts WHERE id=:id", "SELECT 1 FROM script_versions WHERE script_id=:id",
                      "SELECT 1 FROM knowledge_documents WHERE source_id=:id"):
            self.assertIsNone((await self.connection.execute(text(query), {"id": script_id})).scalar())
        stale_link = await self.connection.execute(text("SELECT value FROM app_meta WHERE key=:key"), {"key": legacy_key})
        self.assertIsNone(stale_link.scalar())

    async def test_compact_script_list_keeps_every_searchable_line_and_omits_shot_settings(self):
        visual = "正面近景拍摄，切到杯口和密封圈。" * 30
        script = await self.create("scripts/library", "script", {"title": "验收稿", "product": "水杯", "segments": [
            {"label": "开头", "speech": "杯盖是这样打开的。", "visual": visual},
            {"label": "过场", "visual": visual},
            {"label": "结尾", "speech": "用手指轻轻拨动密封圈。", "visual": visual},
        ]})
        full = await self.client.get("/api/scripts", headers={"X-Test-Role": "employee"})
        compact = await self.client.get("/api/scripts?view=compact", headers={"X-Test-Role": "employee"})
        self.assertEqual((full.status_code, compact.status_code), (200, 200))
        original = next(row for row in full.json()["scripts"] if row["id"] == script["id"])
        projected = next(row for row in compact.json()["scripts"] if row["id"] == script["id"])
        self.assertEqual(original["segments"], script["segments"])
        self.assertEqual(projected, {**{key: value for key, value in original.items() if key != "segments"},
                                    "speechText": "杯盖是这样打开的。\n\n用手指轻轻拨动密封圈。"})
        self.assertLess(len(compact.content), len(full.content) // 2)
