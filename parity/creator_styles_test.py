"""Performer styles, approval of AI suggestions, and task-bound selections."""

import json
import os
import unittest
import uuid
from contextlib import ExitStack
from unittest.mock import AsyncMock, patch

import httpx
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import main
from app.core import auth, creator_styles as styles, creators, rbac, seed
from app.core.research import store as store
from app.core.errors import ApiError
from app.core.security import COOKIE, token_hash
from research_workflow_test import ORIGIN, migrate_research

STYLE = "开头先用轻声慢语提问，接着用快节奏短句演示，再用生活化比喻解释商品特点。"


class ModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_verbatim_supported_suggestions_survive(self):
        result = styles.Recommendations(suggestions=[
            {"label":"慢语提问","evidence":"轻声慢语提问"}, {"label":"幽默脱口秀","evidence":"没有这句素材"}])
        with patch.object(styles,"_chat_model",AsyncMock()),patch.object(styles,"_structured"), \
                patch.object(styles,"_call",AsyncMock(return_value=result)) as model:
            found = await styles.recommend(STYLE)
            self.assertEqual(found,[{"label":"慢语提问","source":"ai","evidence":"轻声慢语提问"}])
            self.assertEqual(json.loads(model.await_args.args[1][1].content),{"公开风格描述":STYLE})
        with self.assertRaises(ApiError):
            await styles.recommend("")

    @unittest.skipUnless(os.getenv("CREATOR_TEST_MODEL"), "requires a real local inference service")
    async def test_real_local_model(self):
        from langchain_openai import ChatOpenAI
        async with httpx.AsyncClient() as transport:
            with httpx.Client() as sync:
                model = ChatOpenAI(base_url="http://127.0.0.1:11434/v1",model=os.environ["CREATOR_TEST_MODEL"],
                                   api_key="local",temperature=0,reasoning_effort="none",timeout=120,max_retries=0,
                                   http_async_client=transport,http_client=sync)
                with patch.object(styles,"_chat_model",AsyncMock(return_value=model)):
                    result = await styles.recommend(STYLE)
                    self.assertTrue(result)
                    self.assertTrue(all(tag["source"]=="ai" and tag["evidence"] in STYLE for tag in result))


@unittest.skipUnless(os.getenv("STYLE_TEST_DSN"), "requires an independent test database")
class StyleDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_role_projection_selection_evidence_and_concurrent_changes(self):
        url = os.environ["STYLE_TEST_DSN"]
        self.assertNotIn(make_url(url).database, ("research_test","postgres","daren","template0","template1"))
        engine = create_async_engine(url,poolclass=NullPool)
        schema = "style_" + uuid.uuid4().hex
        db = create_async_engine(url,poolclass=NullPool,connect_args={"server_settings":{"search_path":schema}})
        factory = async_sessionmaker(db,expire_on_commit=False)
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with db.begin() as conn:
                for name in ("0002_rbac.py","0015_fixed_roles.py","0006_creators_collections.py","0011_research.py"):
                    await conn.run_sync(migrate_research,name)
                for role in ("employee","root"):
                    await conn.execute(text("""INSERT INTO users(id,email,name,password_hash,role)
                        VALUES(:role,:email,:role,'fixture',:role)"""), {"role":role,"email":role+"@example.test"})
                    await conn.execute(text("""INSERT INTO sessions(id,user_id,expires_at)
                        VALUES(:token,:role,now()+interval '1 hour')"""), {"token":token_hash(role),"role":role})
                legacy = {"style":STYLE,"notes":"后台笔记","tags":["生活感"],"x_fields":{"a":1}}
                for cid in ("one","two"):
                    await conn.execute(text("""INSERT INTO creators(id,name,payload,created_at,updated_at)
                        VALUES(:id,:id,:payload,'now','now')"""),{"id":cid,"payload":json.dumps(legacy,ensure_ascii=False)})
            with ExitStack() as patches:
                for module in (rbac,auth,seed,creators,store):
                    patches.enter_context(patch.object(module,"session_factory",factory))
                patches.enter_context(patch.object(rbac,"engine",db))
                patches.enter_context(patch.object(rbac,"_enforcer",None))
                patches.enter_context(patch.object(creators,"touch_knowledge"))
                stub = [{"label":"慢语提问","source":"ai","evidence":"轻声慢语提问"}]
                patches.enter_context(patch.object(styles,"recommend",AsyncMock(return_value=stub)))
                await rbac.init_rbac()
                await seed.seed_rbac()
                clients = {"base_url":ORIGIN,"headers":{"Origin":ORIGIN},"transport":httpx.ASGITransport(app=main.app)}
                async with httpx.AsyncClient(**clients,cookies={COOKIE:"root"}) as manager, \
                           httpx.AsyncClient(**clients,cookies={COOKIE:"employee"}) as staff:
                    offered = (await staff.get("/api/research-creators")).json()["creators"]
                    self.assertEqual(offered[0],{"id":"one","name":"one","styleTags":[{"label":"生活感","source":"manual"}]})
                    self.assertEqual((await staff.get("/api/creators")).status_code,403)
                    tags_url = "/api/creators/one/style-tags"
                    self.assertEqual((await staff.post(tags_url+"/recommend",json={"expectedRevision":1})).status_code,403)
                    reply = await manager.post(tags_url+"/recommend",json={"expectedRevision":1})
                    self.assertEqual(reply.status_code,200,reply.text)
                    self.assertEqual(reply.json()["creator"]["styleSuggestions"],stub)
                    self.assertEqual((await staff.get("/api/research-creators")).json()["creators"],offered)
                    ai_tag={"label":"慢语提问","source":"ai"}
                    manual={"label":"生活感","source":"manual"}
                    self.assertEqual((await manager.put(tags_url,json={"expectedRevision":2,
                        "tags":[{"label":"无依据","source":"ai"}]})).status_code,409)
                    self.assertEqual((await manager.put(tags_url,json={"expectedRevision":2,"tags":[ai_tag,manual]})).status_code,200)
                    self.assertEqual((await manager.put(tags_url,json={"expectedRevision":2,"tags":[]})).status_code,409)
                    view=(await staff.get("/api/research-creators")).json()["creators"][0]
                    self.assertEqual(view["styleTags"],[ai_tag,manual])
                    self.assertNotIn(STYLE,str(view))
                    self.assertNotIn("后台笔记",str(view))
                    task=await store.create(store.new_task("https://example.test/1","杯","水杯",3,10))
                    selection="/api/research/"+task["id"]+"/creator"
                    body={"revision":1,"creatorId":"one","styleTags":["生活感","慢语提问"]}
                    saved=await staff.put(selection,json=body)
                    self.assertEqual(saved.status_code,200,saved.text)
                    prior=saved.json()
                    self.assertEqual(prior["creatorStyleTags"],[manual,ai_tag])
                    self.assertEqual((await staff.put(selection,json=body)).status_code,409)
                    async with db.begin() as conn:
                        await styles.validate_task_style(conn,prior)
                    changed=await manager.patch("/api/creators/one",json={"expectedRevision":3,"style":"安静的长镜头。"})
                    self.assertEqual(changed.status_code,200,changed.text)
                    self.assertEqual(changed.json()["creator"]["styleTags"],[manual])
                    async with db.begin() as conn:
                        with self.assertRaises(ApiError):
                            await styles.validate_task_style(conn,prior)
                        profile=json.loads((await conn.execute(text("SELECT payload FROM creators WHERE id='one'"))).scalar())
                        self.assertEqual(profile["x_fields"],{"a":1})
                        self.assertEqual(profile["notes"],"后台笔记")
                    switched=await staff.put(selection,json={"revision":prior["revision"],"creatorId":"two"})
                    self.assertEqual(switched.json()["creatorStyleTags"],[])
                    await manager.patch("/api/creators/two",json={"expectedRevision":1,"status":"archived"})
                    async with db.begin() as conn:
                        with self.assertRaises(ApiError):
                            await styles.validate_task_style(conn,switched.json())
                    self.assertEqual(len((await staff.get("/api/research-creators")).json()["creators"]),1)

                    async def revoke_while_waiting(_):
                        async with db.begin() as conn:
                            await conn.execute(text("DELETE FROM sessions WHERE id=:id"), {"id": token_hash("root")})
                        return stub

                    revision = changed.json()["creator"]["revision"]
                    with patch.object(styles, "recommend", side_effect=revoke_while_waiting):
                        revoked = await manager.post(tags_url + "/recommend", json={"expectedRevision": revision})
                    self.assertEqual(revoked.status_code, 401)
                    self.assertEqual((await staff.get("/api/research-creators")).json()["creators"][0]["styleTags"], [manual])
        finally:
            await db.dispose()
            async with engine.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await engine.dispose()