"""Memory HTTP contracts, with optional temporary tables in the test PostgreSQL database."""

import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api import memories as api
from app.core import memories
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.errors import ApiError

ORIGIN = "http://memory-library.test"
ACTOR = CurrentUser("memory-editor", "editor@example.test", "资料管理员", ["root"])


def memory_client():
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    app.dependency_overrides[api.require_read] = lambda: ACTOR
    app.dependency_overrides[api.require_write] = lambda: ACTOR

    @app.exception_handler(ApiError)
    async def handle_error(_, exc):
        return JSONResponse(status_code=exc.status, content={"error": exc.message, **exc.details})

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                             base_url=ORIGIN, headers={"Origin": ORIGIN})


class MemoryRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_valid_long_unicode_content_can_be_created_and_edited(self):
        content = "记" * 8000
        fields = {"title": "制作规则", "content": content}
        saved = {"memory": {"id": "memory-fixture"}}
        async with memory_client() as client:
            with patch.object(api, "create_memory", AsyncMock(return_value=saved)) as create:
                response = await client.post("/api/memories", json={**fields, "scope": "global"})
                self.assertEqual(response.status_code, 201, response.text)
                create.assert_awaited_once_with(ACTOR, "global", "", fields["title"], content)
            with patch.object(api, "update_memory", AsyncMock(return_value=saved)) as update:
                response = await client.patch("/api/memories/memory-fixture", json={
                    **fields, "status": "active", "expectedRevision": 1,
                })
                self.assertEqual(response.status_code, 200, response.text)
                update.assert_awaited_once_with(ACTOR, "memory-fixture", fields["title"], content, "active", 1)


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires the migrated disposable PostgreSQL database")
class MemoryWriteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(engine.dispose)
        connection = await engine.connect()
        self.addAsyncCleanup(connection.close)
        transaction = await connection.begin()
        self.addAsyncCleanup(transaction.rollback)
        await connection.execute(text("CREATE TEMP TABLE memories (LIKE public.memories INCLUDING ALL)"))
        factory = async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
        self.enterContext(patch.object(memories, "session_factory", factory))
        self.enterContext(patch.object(memories, "touch_knowledge"))
        self.client = await self.enterAsyncContext(memory_client())

    async def create(self, title, scope="global", scope_value=""):
        response = await self.client.post("/api/memories", json={
            "scope": scope, "scopeValue": scope_value, "title": title, "content": "原始规则",
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()["memory"]

    async def change(self, memory_id, title, status="active", revision=1):
        return await self.client.patch(f"/api/memories/{memory_id}", json={
            "title": title, "content": "修改后的规则", "status": status, "expectedRevision": revision,
        })

    async def test_duplicate_title_in_the_same_scope_is_a_conflict_and_keeps_revision(self):
        await self.create("已有规则")
        original = await self.create("待修改规则")
        conflict = await self.change(original["id"], "已有规则")
        self.assertEqual(conflict.status_code, 409, conflict.text)
        self.assertIn("同名记忆", conflict.json()["error"])
        listed = await self.client.get("/api/memories", params={"q": "待修改"})
        self.assertEqual(listed.json()["memories"], [original])
        renamed = await self.change(original["id"], "新名称")
        self.assertEqual(renamed.status_code, 200, renamed.text)
        self.assertEqual(renamed.json()["memory"]["revision"], 2)

    async def test_scope_filter_archive_restore_and_stale_revisions(self):
        await self.create("共用规则")
        product = await self.create("共用规则", "product", "水杯")
        archive = await self.change(product["id"], product["title"], "archived")
        self.assertEqual(archive.status_code, 200, archive.text)
        self.assertEqual(archive.json()["memory"]["status"], "archived")
        active = await self.client.get("/api/memories", params={"scope": "product", "status": "active"})
        self.assertEqual(active.json()["memories"], [])
        archived = await self.client.get("/api/memories", params={"scope": "product", "status": "archived"})
        self.assertEqual([item["id"] for item in archived.json()["memories"]], [product["id"]])
        stale = await self.change(product["id"], product["title"])
        self.assertEqual(stale.status_code, 409, stale.text)
        restored = await self.change(product["id"], product["title"], revision=2)
        self.assertEqual(restored.status_code, 200, restored.text)
        self.assertEqual((restored.json()["memory"]["status"], restored.json()["memory"]["revision"]), ("active", 3))
