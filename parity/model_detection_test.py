"""Model discovery and switching regressions; all upstream requests stay offline."""
import asyncio
import json
import os
import sys
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "api"))
from app.api.research_model import ModelChoice
from app.api import integrations as connection_routes, model_settings as settings_routes, research_model as model_routes
from app.core import llm, model_settings
from app.core.research import model as research_model, model_selection as selection
from app.core import auth, integrations, rbac
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.errors import ApiError

LOCAL = {"provider": "ollama", "baseUrl": "http://local.test", "chatModel": "chat:latest",
         "embedModel": "bge:latest", "apiKey": ""}
REMOTE = {"provider": "openai-compatible", "baseUrl": "http://remote.test/v1",
          "chatModel": "business", "apiKey": "test-credential"}


class DiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def client(self, upstream):
        original = httpx.AsyncClient
        return patch.object(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(upstream), **kwargs))

    async def test_native_catalog_separates_chat_and_embeddings_and_reports_dimensions(self):
        def upstream(request):
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": name} for name in
                                      ["chat:latest", "bge:latest", "small:latest"]]})
            import json
            name = json.loads(request.content)["model"]
            return httpx.Response(200, json={
                "capabilities": ["completion"] if name == "chat:latest" else ["embedding"],
                "model_info": {"test.embedding_length": 768 if name == "small:latest" else 1024},
            })
        with self.client(upstream):
            result = await model_settings.available_models(LOCAL)
        self.assertTrue(result["online"])
        self.assertEqual([row["name"] for row in result["models"]], ["chat:latest"])
        self.assertEqual([(row["name"], row["dimensions"]) for row in result["embeddingModels"]],
                         [("bge:latest", 1024), ("small:latest", 768)])

    async def test_embedding_only_server_never_offers_embedding_as_a_chat_model(self):
        with self.client(lambda request: httpx.Response(200, json=(
                {"models": [{"name": "bge"}]} if request.url.path == "/api/tags" else
                {"capabilities": ["embedding"]}))):
            result = await model_settings.available_models(LOCAL)
        self.assertEqual(result["models"], [])

    async def test_readiness_only_describes_the_selected_ollama_model(self):
        requests = []

        def upstream(request):
            requests.append((request.url.path, json.loads(request.content) if request.content else None))
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": name} for name in
                    ("chat:latest", "bge:latest", "other:latest", "vision:latest")]})
            capabilities = ["embedding"] if json.loads(request.content)["model"] == "bge:latest" else ["completion"]
            return httpx.Response(200, json={"capabilities": capabilities})

        with self.client(upstream), patch.object(selection, "active_mode", AsyncMock(return_value="test")), \
                patch.object(selection, "effective_llm_config", AsyncMock(return_value=LOCAL)) as config:
            self.assertTrue(await selection.selected_model_ready())
            self.assertEqual(requests, [("/api/tags", None), ("/api/show", {"model": "chat:latest"})])
            requests.clear()
            config.return_value = {**LOCAL, "chatModel": "bge:latest"}
            self.assertFalse(await selection.selected_model_ready())
            self.assertEqual(requests, [("/api/tags", None), ("/api/show", {"model": "bge:latest"})])
            requests.clear()
            config.return_value = {**LOCAL, "chatModel": "not-installed:latest"}
            self.assertFalse(await selection.selected_model_ready())
            self.assertEqual(requests, [("/api/tags", None)])

    async def test_openai_compatible_catalog_uses_bearer_auth_and_deduplicates_ids(self):
        def upstream(request):
            self.assertEqual(str(request.url), "http://remote.test/v1/models")
            self.assertEqual(request.headers["Authorization"], "Bearer test-credential")
            return httpx.Response(200, json={"data": [{"id": "business"}, {"id": "business"},
                {"id": "text-embedding-local"}, {"id": ""}]})
        with self.client(upstream):
            result = await model_settings.available_models(REMOTE)
        self.assertEqual([m["name"] for m in result["models"]], ["business"])
        self.assertEqual([m["name"] for m in result["embeddingModels"]], ["text-embedding-local"])

    async def test_compatible_gateway_can_verify_an_embedding_missing_from_the_catalog(self):
        config = {**REMOTE, "embedModel": "bge-m3:latest"}
        paths = []

        def upstream(request):
            paths.append(request.url.path)
            self.assertEqual(request.headers["Authorization"], "Bearer test-credential")
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "business"}]})
            self.assertEqual(request.url.path, "/v1/embeddings")
            self.assertEqual(json.loads(request.content)["model"], config["embedModel"])
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.5] * 1024}]})

        with self.client(upstream):
            catalog = await model_settings.available_models(config)
            readiness = await model_settings.available_models(config, selected_name="business")
        self.assertEqual([(row["name"], row["dimensions"]) for row in catalog["embeddingModels"]],
                         [("bge-m3:latest", 1024)])
        self.assertEqual([row["name"] for row in readiness["models"]], ["business"])
        self.assertEqual(paths, ["/v1/models", "/v1/embeddings", "/v1/models"])

    async def test_failed_embedding_probe_preserves_the_chat_catalog(self):
        config = {**REMOTE, "embedModel": "bge-m3:latest"}

        def upstream(request):
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "business"}]})
            return httpx.Response(404)

        with self.client(upstream):
            catalog = await model_settings.available_models(config)
        self.assertTrue(catalog["online"])
        self.assertEqual([row["name"] for row in catalog["models"]], ["business"])
        self.assertEqual(catalog["embeddingModels"], [])

    async def test_bad_credentials_are_reported_without_echoing_secret_or_upstream_body(self):
        with self.client(lambda request: httpx.Response(401, text="private upstream diagnostic")):
            result = await model_settings.available_models(REMOTE)
        self.assertFalse(result["online"])
        self.assertIn("鉴权", result["message"])
        self.assertNotIn("test-credential", str(result))
        self.assertNotIn("private upstream", str(result))

    async def test_namespaced_embedding_and_reranking_models_are_not_offered_for_chat(self):
        with self.client(lambda request: httpx.Response(200, json={"data": [{"id": name} for name in
                ("business", "BAAI/bge-m3", "intfloat/multilingual-e5-large", "BAAI/bge-reranker-v2-m3")]})):
            result = await model_settings.available_models(REMOTE)
        self.assertEqual([m["name"] for m in result["models"]], ["business"])
        self.assertEqual([m["name"] for m in result["embeddingModels"]],
                         ["BAAI/bge-m3", "intfloat/multilingual-e5-large"])

    async def test_incompatible_embedding_cannot_replace_existing_configuration(self):
        actor = CurrentUser("test-user", "test@example.test", "管理员", [])
        with patch.object(model_settings, "_load", AsyncMock(return_value=LOCAL)), \
                patch.object(model_settings, "_upsert", AsyncMock()) as write, \
                patch.object(llm, "embed", AsyncMock(return_value=[[1.0] * 768])):
            with self.assertRaisesRegex(ApiError, "1024"):
                await model_settings.save_model_settings(actor, {"embedModel": "small:latest"}, "127.0.0.1")
        write.assert_not_awaited()


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    async def test_api_is_selectable_and_retired_production_is_rejected(self):
        self.assertEqual(ModelChoice.model_validate({"mode": "api", "model": "business"}).mode, "api")
        for request in (ModelChoice, model_routes.ModelDetection):
            with self.assertRaises(ValidationError):
                request.model_validate({"mode": "production"})

    async def test_page_auto_detects_local_and_api_profiles_with_separate_embeddings(self):
        catalog = {"online": True, "models": [{"name": "chat:latest"}],
                   "embeddingModels": [{"name": "bge:latest", "dimensions": 1024}], "message": "检测完成"}
        with patch.object(selection, "effective_llm_config", AsyncMock(return_value=LOCAL)), \
                patch.object(selection, "api_config", AsyncMock(return_value={**REMOTE, "chatModel": "api-chat"}), create=True), \
                patch.object(selection, "available_models", AsyncMock(return_value=catalog), create=True), \
                patch.object(selection, "active_mode", AsyncMock(return_value="test")):
            result = await selection.selection()
        self.assertEqual([p["mode"] for p in result["profiles"]], ["test", "api"])
        self.assertEqual(result["profiles"][0]["models"], catalog["models"])
        self.assertEqual(result["embedding"]["models"], catalog["embeddingModels"])
        self.assertNotIn("test-credential", str(result))

    async def test_api_workflow_reads_api_profile_without_changing_embedding_service(self):
        with patch.object(selection, "active_mode", AsyncMock(return_value="api")), \
                patch.object(selection, "api_config", AsyncMock(return_value=REMOTE), create=True), \
                patch.object(research_model, "effective_llm_config", AsyncMock()) as local:
            model = await research_model._chat_model()
        self.assertEqual(model.model_name, "business")
        self.assertEqual(model.openai_api_base, "http://remote.test/v1")
        local.assert_not_awaited()

    async def test_failed_switch_preserves_current_model_and_mode(self):
        with patch.object(selection, "api_config", AsyncMock(return_value=REMOTE), create=True), \
                patch.object(selection, "available_models", AsyncMock(return_value={"online": True,
                    "models": [{"name": "business"}]}), create=True), \
                patch.object(selection, "session_factory", Mock()) as database:
            with self.assertRaises(ApiError):
                await selection.switch("api", "operator", "127.0.0.1", model="missing")
        database.begin.assert_not_called()

    async def test_detection_never_sends_saved_key_to_a_changed_endpoint(self):
        with patch.object(selection, "api_config", AsyncMock(return_value=REMOTE), create=True), \
                patch.object(selection, "available_models", AsyncMock(return_value={"online": True, "models": []}), create=True) as probe:
            await selection.detect("api", {"baseUrl": "http://other.test/v1"})
        self.assertEqual(probe.await_args.args[0]["apiKey"], "")


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires local PostgreSQL; all writes use temporary tables")
class PersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from research_workflow_test import SingleConnectionSessions
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(engine.dispose)
        self.db = await engine.connect()
        self.addAsyncCleanup(self.db.close)
        transaction = await self.db.begin()
        self.addAsyncCleanup(transaction.rollback)
        await self.db.execute(text("CREATE TEMP TABLE app_meta(key text PRIMARY KEY, value text NOT NULL)"))
        await self.db.execute(text("CREATE TEMP TABLE auth_events(user_id text, action text, ip text)"))
        await self.db.execute(text("INSERT INTO app_meta VALUES (:key,:value)"),
                              {"key": model_settings.SETTING_KEY, "value": json.dumps(LOCAL)})
        factory = SingleConnectionSessions(self.db)
        for module in (selection, model_settings, integrations, auth):
            self.enterContext(patch.object(module, "session_factory", factory))
        self.enterContext(patch.object(settings, "session_secret", "model-regression-" + "x" * 40))
        app = FastAPI()
        for router in (model_routes.router, settings_routes.router, connection_routes.router):
            app.include_router(router, prefix="/api")
        actor = CurrentUser("model-test", "operator@example.test", "管理员", [])
        for dependency in (model_routes.admin.dependency, settings_routes.require_manage, connection_routes.manager.dependency):
            app.dependency_overrides[dependency] = lambda: actor

        @app.exception_handler(ApiError)
        async def error_handler(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        self.app = app
        original = httpx.AsyncClient
        self.client = await self.enterAsyncContext(original(transport=httpx.ASGITransport(app=app),
            base_url="http://model.test", headers={"Origin": "http://model.test"}))

        def upstream(request):
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": n} for n in ("chat:latest", "chat-next", "bge:latest", "bge-next")]})
            if request.url.path == "/api/show":
                name = json.loads(request.content)["model"]
                return httpx.Response(200, json={"capabilities": ["embedding" if name.startswith("bge") else "completion"],
                    "model_info": {"test.embedding_length": 1024}})
            if request.headers.get("Authorization") != "Bearer test-credential":
                return httpx.Response(401, json={"error": "wrong key"})
            if request.url.host == "api.openai.com":
                return httpx.Response(200, json={"data": [{"id": name} for name in
                    ("text-embedding-3-small", "gpt-4o-mini", "gpt-4.1-mini")]})
            return httpx.Response(200, json={"data": [{"id": n} for n in ("business", "business-next")]})

        self.enterContext(patch.object(httpx, "AsyncClient", lambda **kwargs:
            original(transport=httpx.MockTransport(upstream), **kwargs)))

    async def test_key_only_uses_the_default_openai_model_and_activates_it_atomically(self):
        path = "/api/research-model/api-key"
        empty = await self.client.put(path, json={"apiKey": ""})
        self.assertEqual(empty.status_code, 400, empty.text)
        invalid = await self.client.put(path, json={"apiKey": "incorrect"})
        self.assertIn("鉴权失败", invalid.json()["error"])
        self.assertEqual(await selection.active_mode(), "test")
        self.assertIsNone(await integrations.get_connection("api-chat"))

        with patch.object(selection, "available_models", wraps=selection.available_models) as probe:
            reply = await self.client.put(path, json={"apiKey": "test-credential"})
        self.assertEqual([call.args[0]["provider"] for call in probe.await_args_list].count("openai-compatible"), 1)
        page = reply.raise_for_status().json()
        self.assertEqual(page["mode"], "api")
        self.assertEqual(page["profiles"][1]["model"], "gpt-4.1-mini")
        self.assertEqual(page["profiles"][1]["baseUrl"], "https://api.openai.com/v1")
        self.assertEqual(page["embeddingModel"], LOCAL["embedModel"])
        self.assertNotIn("test-credential", reply.text)
        raw = (await self.db.execute(text("SELECT value FROM app_meta WHERE key='integration:api-chat'"))).scalar_one()
        self.assertTrue(json.loads(raw)["encryptedKey"].startswith("enc:"))

    async def test_key_only_preserves_the_saved_compatible_endpoint_and_model(self):
        await self.client.put("/api/integrations/api-chat", json={"name": "API", "kind": "llm",
            "baseUrl": REMOTE["baseUrl"], "model": "business-next", "enabled": True, "apiKey": "test-credential"})
        path = "/api/research-model/api-key"
        reply = await self.client.put(path, json={"apiKey": ""})
        page = reply.raise_for_status().json()
        self.assertEqual(page["mode"], "api")
        self.assertEqual(page["profiles"][1]["model"], "business-next")
        self.assertEqual(page["profiles"][1]["baseUrl"], REMOTE["baseUrl"])
        rejected = await self.client.put(path, json={"apiKey": "wrong-new-key"})
        self.assertIn("鉴权失败", rejected.json()["error"])
        self.assertEqual((await selection.api_config())["apiKey"], "test-credential")

    async def test_save_switch_reload_and_reject_missing_models_keep_embeddings_independent(self):
        response = await self.client.put("/api/integrations/api-chat", json={
            "name": "API", "kind": "llm", "baseUrl": REMOTE["baseUrl"], "model": "business",
            "enabled": True, "apiKey": "test-credential"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("test-credential", response.text)
        switched = await self.client.put("/api/research-model", json={"mode": "api", "model": "business-next"})
        self.assertEqual(switched.status_code, 200, switched.text)
        reread = (await self.client.get("/api/research-model")).json()
        self.assertEqual(reread["mode"], "api")
        self.assertEqual(reread["profiles"][1]["model"], "business-next")
        self.assertEqual(reread["embeddingModel"], LOCAL["embedModel"])
        raw = (await self.db.execute(text("SELECT value FROM app_meta WHERE key='integration:api-chat'"))).scalar_one()
        self.assertTrue(json.loads(raw)["encryptedKey"].startswith("enc:"))
        self.assertNotIn("test-credential", raw)
        rejected = await self.client.put("/api/research-model", json={"mode": "api", "model": "missing"})
        self.assertEqual(rejected.status_code, 409)
        self.assertEqual((await selection.api_config())["chatModel"], "business-next")
        with patch.object(selection, "available_models", wraps=selection.available_models) as probe:
            local = await self.client.put("/api/research-model", json={"mode": "test", "model": "chat-next"})
        self.assertEqual([call.args[0]["provider"] for call in probe.await_args_list].count("ollama"), 1)
        self.assertEqual(local.status_code, 200, local.text)
        self.assertEqual((await model_settings.effective_llm_config())["chatModel"], "chat-next")
        self.assertEqual(await selection.active_mode(), "test")

    async def test_embedding_switch_is_validated_and_persisted_without_switching_chat(self):
        with patch.object(llm, "embed", AsyncMock(return_value=[[1.0] + [0.0] * 1023])) as probe:
            saved = await self.client.put("/api/model-settings", json={"embedModel": "bge-next"})
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(probe.await_args.kwargs["config"]["embedModel"], "bge-next")
        config = await model_settings.effective_llm_config()
        self.assertEqual(config["embedModel"], "bge-next")
        self.assertEqual(config["chatModel"], LOCAL["chatModel"])

    async def test_invalid_active_endpoint_edit_preserves_the_running_configuration(self):
        original = {"name": "API", "kind": "llm", "baseUrl": REMOTE["baseUrl"],
                    "model": "business", "enabled": True, "apiKey": "test-credential"}
        await self.client.put("/api/integrations/api-chat", json=original)
        await self.client.put("/api/research-model", json={"mode": "api"})
        rejected = await self.client.put("/api/integrations/api-chat", json={**original, "model": "missing"})
        self.assertEqual(rejected.status_code, 409, rejected.text)
        self.assertEqual((await selection.api_config())["chatModel"], "business")
        updated = await self.client.put("/api/integrations/api-chat", json={**original, "model": "business-next"})
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual((await selection.api_config())["chatModel"], "business-next")

    async def test_retired_profile_defaults_to_local_and_cannot_be_recreated(self):
        with patch.object(settings, "studio_model_mode", "production"):
            self.assertEqual(await selection.active_mode(), "test")

        legacy = {"id": "production-chat", "name": "旧业务模型", "kind": "llm", "baseUrl": REMOTE["baseUrl"],
                  "model": "business", "enabled": True, "encryptedKey": model_settings._encrypt_key("test-credential")}
        await self.db.execute(text("INSERT INTO app_meta VALUES (:key, :record), (:mode_key, 'production')"),
            {"key": "integration:production-chat", "record": json.dumps(legacy), "mode_key": selection.KEY})
        page = (await self.client.get("/api/research-model")).raise_for_status().json()
        self.assertEqual(page["mode"], "test")
        self.assertEqual([profile["mode"] for profile in page["profiles"]], ["test", "api"])
        self.assertEqual(page["profiles"][0]["model"], LOCAL["chatModel"])
        self.assertEqual(page["embedding"]["model"], LOCAL["embedModel"])
        self.assertFalse(page["profiles"][1]["apiKeySet"])

        rows = (await self.client.get("/api/integrations")).raise_for_status().json()["connections"]
        self.assertNotIn("production-chat", {row["id"] for row in rows})
        path = "/api/integrations/production-chat"
        self.assertEqual((await self.client.post(path + "/test")).status_code, 404)
        entry = {field: legacy[field] for field in ("name", "kind", "baseUrl", "model", "enabled")}
        self.assertEqual((await self.client.put(path, json=entry)).status_code, 404)

    async def test_an_endpoint_edit_during_detection_aborts_the_switch(self):
        await self.client.put("/api/integrations/api-chat", json={"name": "API", "kind": "llm",
            "baseUrl": REMOTE["baseUrl"], "model": "business", "enabled": True, "apiKey": "test-credential"})
        async def edited(_):
            raw = (await self.db.execute(text("SELECT value FROM app_meta WHERE key='integration:api-chat'"))).scalar_one()
            record = json.loads(raw)
            record["baseUrl"] = "http://changed.test/v1"
            await self.db.execute(text("UPDATE app_meta SET value=:value WHERE key='integration:api-chat'"),
                                  {"value": json.dumps(record)})
            return {"online": True, "models": [{"name": "business-next"}]}
        with patch.object(selection, "available_models", edited):
            reply = await self.client.put("/api/research-model", json={"mode": "api", "model": "business-next"})
        self.assertEqual(reply.status_code, 409, reply.text)
        self.assertEqual(await selection.active_mode(), "test")
        self.assertEqual((await selection.api_config())["chatModel"], "business")

    async def test_origin_and_admin_permissions_guard_detection_and_switching(self):
        denied = await self.client.post("/api/research-model/detect", headers={"Origin": "http://untrusted.test"}, json={"mode": "test"})
        self.assertEqual(denied.status_code, 403)
        denied_key = await self.client.put("/api/research-model/api-key", headers={"Origin": "http://untrusted.test"},
                                           json={"apiKey": "test-credential"})
        self.assertEqual(denied_key.status_code, 403)
        self.app.dependency_overrides.clear()
        with patch.object(auth, "current_user", AsyncMock(return_value=CurrentUser("employee", "x@example.test", "员工", ["employee"]))), \
                patch.object(rbac, "permits", return_value=False):
            for method, path, payload in [("GET", "/api/research-model", None),
                ("POST", "/api/research-model/detect", {"mode": "test"}),
                ("PUT", "/api/research-model", {"mode": "api", "model": "business"}),
                ("PUT", "/api/research-model/api-key", {"apiKey": "test-credential"})]:
                reply = await self.client.request(method, path, json=payload)
                self.assertEqual(reply.status_code, 403, reply.text)


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires isolated PostgreSQL connections")
class ModelWriteConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        schema = "test_model_writes_" + uuid.uuid4().hex
        control = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(control.dispose)
        async with control.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))

        async def drop_schema():
            async with control.begin() as connection:
                await connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))

        self.addAsyncCleanup(drop_schema)
        engine = create_async_engine(settings.database_url, connect_args={"server_settings": {"search_path": schema}})
        self.engine = engine
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as connection:
            await connection.execute(text("CREATE TABLE app_meta(key text PRIMARY KEY, value text NOT NULL)"))
            await connection.execute(text("CREATE TABLE auth_events(user_id text, action text, ip text)"))
        self.sessions = async_sessionmaker(engine, expire_on_commit=False)
        for module in (selection, model_settings, integrations):
            self.enterContext(patch.object(module, "session_factory", self.sessions))
        self.enterContext(patch.object(settings, "session_secret", "model-concurrency-" + "x" * 40))
        self.enterContext(patch.object(settings, "studio_model_mode", "test"))
        self.record = {"name": "接口测试", "kind": "llm", "baseUrl": REMOTE["baseUrl"],
                       "model": "business", "enabled": True, "apiKey": "test-credential"}
        await integrations.save("api-chat", self.record, "operator", "127.0.0.1")

    async def assert_concurrent_edit_wins(self, start):
        entered, release = asyncio.Event(), asyncio.Event()
        changed_base = "https://moved.example.test/v1"
        key = integrations.identifier("api-chat")

        async def slow_catalog(_):
            entered.set()
            await release.wait()
            return {"online": True, "models": [{"name": "business"}, {"name": "business-next"}]}

        with patch.object(selection, "available_models", slow_catalog):
            pending = asyncio.create_task(start())
            try:
                await asyncio.wait_for(entered.wait(), 5)
                self.assertEqual(self.engine.pool.checkedout(), 0)
                async with self.sessions.begin() as session:
                    # A waiting provider must leave the row available to another editor.
                    row = await session.execute(text("SELECT value FROM app_meta WHERE key=:key FOR UPDATE NOWAIT"),
                                                {"key": key})
                    record = json.loads(row.scalar_one())
                    await integrations.write_record(session, key, {**record, "baseUrl": changed_base})
            finally:
                release.set()
                outcome, = await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 5)
        self.assertIsInstance(outcome, ApiError)
        self.assertEqual(outcome.status, 409)
        self.assertEqual((await selection.api_config())["baseUrl"], changed_base)

    async def test_key_validation_releases_the_row_and_preserves_a_new_endpoint(self):
        await self.assert_concurrent_edit_wins(lambda: selection.enable_api("new-test-credential", "operator", "127.0.0.1"))
        self.assertEqual(await selection.active_mode(), "test")

    async def test_active_api_edit_releases_the_row_and_preserves_a_new_endpoint(self):
        async with self.sessions.begin() as session:
            await session.execute(text("INSERT INTO app_meta VALUES (:key, 'api')"), {"key": selection.KEY})
        await self.assert_concurrent_edit_wins(lambda: integrations.save("api-chat", {
            **self.record, "model": "business-next",
        }, "operator", "127.0.0.1"))
        self.assertEqual((await selection.api_config())["chatModel"], "business")

    async def test_unvalidated_edit_retries_if_api_was_activated_before_commit(self):
        entered, release = asyncio.Event(), asyncio.Event()
        original = integrations.lock_record

        async def pause_before_lock(session, key):
            entered.set()
            await release.wait()
            return await original(session, key)

        with patch.object(integrations, "lock_record", pause_before_lock), \
                patch.object(selection, "available_models", AsyncMock()) as catalog:
            pending = asyncio.create_task(integrations.save("api-chat", {**self.record, "model": "missing"},
                                                            "operator", "127.0.0.1"))
            try:
                await asyncio.wait_for(entered.wait(), 5)
                async with self.sessions.begin() as session:
                    await session.execute(text("INSERT INTO app_meta VALUES (:key, 'api')"), {"key": selection.KEY})
            finally:
                release.set()
                outcome, = await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 5)
        self.assertIsInstance(outcome, ApiError)
        self.assertEqual(outcome.status, 409)
        self.assertEqual((await selection.api_config())["chatModel"], "business")
        catalog.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()