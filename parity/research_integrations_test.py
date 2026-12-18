"""Real PostgreSQL transaction and ASGI authorization tests for saved connections."""

import asyncio
import json
import os
import unittest
import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api import integrations as routes
from app.api import mcp_servers, skills
from app.core import assistant, auth, integrations, mcp_registry, model_settings, rbac, skills_runtime
from app.core.research import sources as research_sources
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.errors import ApiError
from research_workflow_test import ORIGIN, PRODUCT, SingleConnectionSessions


class SettingsValidationTests(unittest.IsolatedAsyncioTestCase):
    async def test_skill_character_limit_includes_multibyte_prompts(self):
        records = []

        @asynccontextmanager
        async def edit():
            yield records

        app = FastAPI()
        app.include_router(skills.router, prefix="/api")
        actor = CurrentUser("settings-test", "operator@example.test", "管理者", [])
        app.dependency_overrides[skills.require_manage] = lambda: actor

        @app.exception_handler(ApiError)
        async def error_handler(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        body = {"name": "脚本写作", "description": "拍摄", "prompt": "镜头" * 10_000}
        with patch.object(skills, "edit_skills", edit):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                         headers={"Origin": ORIGIN}) as client:
                response = await client.post("/api/skills", json=body)
                self.assertEqual(response.status_code, 201, response.text)
                record = response.json()["skill"]
                path = "/api/skills/" + record["id"]
                changed = {**body, "prompt": "🙂" * 20_000, "expectedRevision": record["revision"]}
                updated = await client.patch(path, json=changed)
                self.assertEqual(updated.status_code, 200, updated.text)
                self.assertEqual(updated.json()["skill"]["prompt"], changed["prompt"])
                rejected = await client.post("/api/skills", json={**body, "prompt": " "})
                self.assertEqual(rejected.status_code, 400, rejected.text)

    async def test_only_head_405_is_an_unsupported_probe(self):
        requests = []

        def upstream(request):
            requests.append(request.method)
            return httpx.Response(405)

        record = {"enabled": True, "baseUrl": "https://fixture.test/service", "apiKey": ""}
        original = httpx.AsyncClient
        with patch.object(integrations, "get_connection", AsyncMock(side_effect=[
            {**record, "kind": "http"}, {**record, "kind": "llm"},
        ])), patch.object(httpx, "AsyncClient", lambda **kwargs:
                       original(transport=httpx.MockTransport(upstream), **kwargs)):
            head = await integrations.test_saved("fixture-http")
            get = await integrations.test_saved("fixture-model")
        self.assertEqual(requests, ["HEAD", "GET"])
        self.assertTrue(head.get("probeUnsupported"))
        self.assertFalse(get.get("probeUnsupported"))
        self.assertFalse(head["ok"])
        self.assertFalse(get["ok"])

    async def test_mcp_requires_a_service_host_and_a_visible_name(self):
        app = FastAPI()
        app.include_router(mcp_servers.router, prefix="/api")
        actor = CurrentUser("settings-test", "operator@example.test", "管理者", [])
        app.dependency_overrides[mcp_servers.require_manage] = lambda: actor

        @app.exception_handler(ApiError)
        async def error_handler(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        @asynccontextmanager
        async def edit():
            yield []

        valid = {"name": "团队服务", "url": "https://fixture.test/mcp"}
        with patch.object(mcp_registry, "edit_servers", edit):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                         headers={"Origin": ORIGIN}) as client:
                for changes in ({"name": "　 "}, {"url": "https://"}):
                    with self.subTest(changes=changes):
                        response = await client.post("/api/mcp-servers", json=valid | changes)
                        self.assertEqual(response.status_code, 400, response.text)


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "set RESEARCH_TEST_DB=1 for Postgres")
class IntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_skill_saves_preserve_each_entry_and_shared_prompt(self):
        app = FastAPI()
        app.include_router(skills.router, prefix="/api")
        actor = CurrentUser("settings-test", "operator@example.test", "管理者", [])
        app.dependency_overrides[skills.require_manage] = lambda: actor
        app.dependency_overrides[skills.require_read] = lambda: actor

        @app.exception_handler(ApiError)
        async def error_handler(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        schema = "skill_test_" + uuid.uuid4().hex
        engine = create_async_engine(settings.database_url, poolclass=NullPool,
                                     connect_args={"server_settings": {"search_path": schema}})
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
            await conn.execute(text("CREATE TABLE app_meta (key text PRIMARY KEY, value text NOT NULL)"))
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            with patch.object(skills_runtime, "session_factory", factory):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                             headers={"Origin": ORIGIN}) as client:
                    payloads = [{"name": f"团队规则 {i}", "prompt": f"拍法 {i}", "enabled": i == 0} for i in range(8)]
                    writes = await asyncio.gather(*(client.post("/api/skills", json=payload) for payload in payloads))
                    created = [r.raise_for_status().json()["skill"] for r in writes]
                    current = (await client.get("/api/skills")).raise_for_status().json()["skills"]
                    self.assertEqual({s["id"] for s in current}, {s["id"] for s in created})
                    self.assertEqual([s["id"] for s in await skills_runtime.enabled_skills()], [created[0]["id"]])

                    path = "/api/skills/" + created[0]["id"]
                    edits = await asyncio.gather(*(client.patch(path, json={
                        **payloads[0], "name": f"修改 {i}", "enabled": False, "expectedRevision": 1,
                    }) for i in range(2)))
                    self.assertEqual(sorted(r.status_code for r in edits), [200, 409])
                    self.assertEqual(await skills_runtime.skills_prompt(), "")
        finally:
            async with engine.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
            await engine.dispose()

    async def test_legacy_mcp_migrates_once_and_credentials_stay_with_endpoint(self):
        app = FastAPI()
        app.include_router(mcp_servers.router, prefix="/api")
        actor = CurrentUser("settings-test", "operator@example.test", "管理者", [])
        app.dependency_overrides[mcp_servers.require_manage] = lambda: actor
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                await conn.execute(text("CREATE TEMP TABLE app_meta (key text primary key,value text not null)"))
                factory = SingleConnectionSessions(conn)
                with patch.object(mcp_registry, "session_factory", factory), patch.object(model_settings, "session_factory", factory), patch.object(settings, "session_secret", "x" * 40):
                    original = {"id": "legacy", "name":"旧服务", "url":"http://mcp.local/one", "enabled":True,
                                "token":"legacy-demo-value", "tools":[{"name":"old"}]}
                    encrypted = model_settings._encrypt_key("already-demo-value")
                    await conn.execute(text("INSERT INTO app_meta VALUES ('mcp_servers',:rows)"),
                                       {"rows":json.dumps([original, dict(original,id="encrypted",token=encrypted)])})
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin":ORIGIN}) as client:
                        response = await client.get("/api/mcp-servers")
                        self.assertTrue(response.json()["servers"][0]["tokenSet"])
                        for confidential in ["tokenHint", "legacy-demo-value", "enc:"]:
                            self.assertNotIn(confidential, response.text)
                        stored = await mcp_registry.servers()
                        self.assertNotIn("token", stored[0])
                        self.assertEqual(stored[1]["encryptedToken"], encrypted)
                        self.assertEqual((await mcp_registry.servers())[0]["encryptedToken"], stored[0]["encryptedToken"])
                        self.assertEqual((await assistant._mcp_server("legacy"))["token"], "legacy-demo-value")
                        with patch.object(mcp_servers, "safe_url", lambda url:url), patch.object(mcp_servers, "list_tools", AsyncMock(return_value=[])) as endpoint:
                            await client.post("/api/mcp-servers/legacy/test")
                            endpoint.assert_awaited_once_with("http://mcp.local/one", "legacy-demo-value")
                        kept = await client.post("/api/mcp-servers", json=dict(id="legacy",name="同址",url=original["url"],token=""))
                        self.assertTrue(kept.json()["server"]["tokenSet"])
                        self.assertEqual(kept.json()["server"]["status"], "online")
                        cleared = await client.patch("/api/mcp-servers/legacy", json={"token": ""})
                        self.assertFalse(cleared.json()["server"]["tokenSet"])
                        self.assertEqual(cleared.json()["server"]["status"], "unknown")
                        await client.patch("/api/mcp-servers/legacy", json={"token": "legacy-demo-value"})
                        moved = await client.patch("/api/mcp-servers/legacy", json={"url":"http://mcp.local/two"})
                        self.assertFalse(moved.json()["server"]["tokenSet"])
                        self.assertFalse((await assistant._mcp_server("legacy"))["token"])
                        await client.patch("/api/mcp-servers/legacy", json={"token":"replacement-demo"})
                        self.assertEqual((await assistant._mcp_server("legacy"))["token"], "replacement-demo")
                    with patch.object(auth, "log_auth", AsyncMock()), patch.object(model_settings, "model_settings", AsyncMock(return_value={})):
                        await model_settings.save_model_settings(actor, {"provider":"openai-compatible","baseUrl":"http://model.local","apiKey":"model-demo"}, "")
                        self.assertEqual((await model_settings.effective_llm_config())["apiKey"], "model-demo")
                        await model_settings.save_model_settings(actor, {"chatModel":"style"}, "")
                        self.assertEqual((await model_settings.effective_llm_config())["apiKey"], "model-demo")
                        await model_settings.save_model_settings(actor, {"baseUrl":"http://new.local"}, "")
                        self.assertEqual((await model_settings.effective_llm_config())["apiKey"], "")
            finally:
                await transaction.rollback()
                await engine.dispose()

    async def test_admin_scope_encrypted_rotation_and_target_isolation(self):
        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        @app.exception_handler(ApiError)
        async def error_handler(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)
        operator = CurrentUser("settings-test", "operator@example.test", "管理者", ["root"])
        base = "/api/integrations"
        source = {"name": "采集阶段", "kind": "http", "baseUrl": "http://stage.local/read",
                  "enabled": True, "apiKey": "stage-test-value"}
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                await conn.execute(text("CREATE TEMP TABLE app_meta (key text primary key,value text not null)"))
                await conn.execute(text("CREATE TEMP TABLE auth_events (user_id text,action text,ip text)"))
                factory = SingleConnectionSessions(conn)
                with patch.object(integrations, "session_factory", factory), patch.object(settings, "session_secret", "x" * 40):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN,
                                                 headers={"Origin": ORIGIN}) as client:
                        with patch.object(auth, "current_user", AsyncMock(return_value=None)):
                            self.assertEqual((await client.get(base)).status_code, 401)
                        with patch.object(auth, "current_user", AsyncMock(return_value=operator)), patch.object(rbac, "permits", return_value=False):
                            self.assertEqual((await client.put(base + "/discovery", json=source)).status_code, 403)
                        with patch.object(auth, "current_user", AsyncMock(return_value=operator)), patch.object(rbac, "permits", return_value=True):
                            defaults = (await client.get(base)).json()["connections"]
                            self.assertEqual({x["id"] for x in defaults}, {
                                "api-chat", "tikhub", "searxng", "discovery", "buyin", "benchmarks",
                            })
                            self.assertTrue(all(not x["configured"] for x in defaults))
                            self.assertEqual((await client.put(base + "/discovery", json=source, headers={"Origin":"http://foreign.test"})).status_code, 403)
                            with patch.object(settings, "session_secret", "short"):
                                self.assertEqual((await client.put(base + "/discovery", json=source)).status_code, 400)
                            self.assertEqual((await client.put(base + "/discovery", json=source)).status_code, 200)
                            rows = (await conn.execute(text("SELECT value FROM app_meta"))).scalars().all()
                            self.assertNotIn("stage-test-value", "".join(rows))
                            self.assertIn("enc:", "".join(rows))
                            response = await client.get(base)
                            self.assertNotIn("stage-test-value", response.text)
                            no_key = {key: value for key, value in source.items() if key != "apiKey"}
                            preserved = await client.put(base + "/discovery", json=no_key | {"name":"阶段 1"})
                            self.assertTrue(preserved.json()["connection"]["hasKey"])
                            tikhub = dict(source, name="TikHub", kind="source", baseUrl="https://vendor.test", apiKey="vendor-test-value")
                            await client.put(base + "/tikhub", json=tikhub)
                            requests = []
                            def upstream(request):
                                requests.append(request)
                                if request.url.path == "/capabilities/buyin":
                                    return httpx.Response(200,json=dict.fromkeys(("ready","hasSession","hasTemplate","hasBrowser"),True))
                                return httpx.Response(200, json={"rows": [], "warnings":["没有结果"]})
                            original = httpx.AsyncClient
                            def fake_client(**kwargs):
                                return original(transport=httpx.MockTransport(upstream), **kwargs)
                            task = {"productUrl": PRODUCT, "productName":"测试品", "category":"衣服",
                                    "candidateCount":1, "sampleSize":2, "windowStart":"2026-09-02",
                                    "windowEnd":"2026-12-02", "query":"轻薄 衣服"}
                            with patch.object(httpx, "AsyncClient", fake_client), patch.object(settings, "research_source_url", "http://java.local"), patch.object(settings, "research_trusted_bridge_url", "http://java.local"):
                                await research_sources.collect(task, "discovery")
                                self.assertEqual(str(requests[-1].url), source["baseUrl"])
                                self.assertEqual(requests[-1].headers["Authorization"], "Bearer stage-test-value")
                                self.assertNotIn("_connections", json.loads(requests[-1].content))
                                self.assertNotIn(b"vendor-test-value", requests[-1].content)
                                probe = await client.post(base + "/discovery/test")
                                self.assertTrue(probe.json()["ok"])
                                self.assertEqual(requests[-1].method, "HEAD")
                                await research_sources.collect(task, "buyin")
                                self.assertEqual(str(requests[-1].url), "http://java.local/collect/buyin")
                                self.assertNotIn("Authorization", requests[-1].headers)
                                self.assertEqual(json.loads(requests[-1].content)["_connections"]["tikhub"]["apiKey"], "vendor-test-value")
                            moved = await client.put(base + "/discovery", json=no_key | {"baseUrl":"http://other.local/read"})
                            self.assertFalse(moved.json()["connection"]["hasKey"])
                            self.assertEqual((await integrations.get_connection("discovery"))["apiKey"], "")
                            await client.put(base + "/discovery", json=no_key | {"enabled": False})
                            with self.assertRaisesRegex(ApiError, "已停用"):
                                await research_sources.collect(task, "discovery")
                            await client.delete(base + "/discovery")
                            self.assertIsNone(await integrations.get_connection("discovery"))
                            self.assertFalse(next(r for r in (await client.get(base)).json()["connections"] if r["id"]=="discovery")["configured"])
            finally:
                await transaction.rollback()
                await engine.dispose()


if __name__ == "__main__":
    unittest.main()