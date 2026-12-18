"""Exercise fixed roles using production Casbin, PostgreSQL and authenticated HTTP."""

import asyncio
import os
import unittest
import uuid
from contextlib import AsyncExitStack, ExitStack
from unittest.mock import patch

import httpx
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import main
from app.api import roles, scripts, session as login, sessions, users
from app.core import auth, rbac, seed
from app.core.config import settings
from app.core.security import COOKIE, hash_password, token_hash
from research_workflow_test import ORIGIN, migrate_research


class ScriptReadTests(unittest.IsolatedAsyncioTestCase):
    async def test_employee_reads_library_document_without_approval_material(self):
        from sqlalchemy import create_engine
        from unittest.mock import AsyncMock, MagicMock

        db = create_engine("sqlite://")
        self.addCleanup(db.dispose)
        with db.begin() as conn:
            conn.execute(text("CREATE TABLE app_meta(key text primary key,value text)"))
            conn.execute(text("INSERT INTO app_meta VALUES ('sentence_locks:one', :value)"),
                         {"value":'[{"segmentId":"sample","name":"内部审核员"}]'})
            conn.execute(text('''CREATE TABLE scripts (
                id text primary key,title text,creator text,product text,status text,version int,
                segments text,"references" text,facts text,tags text,created_at text,updated_at text,
                pending_audit text)'''))
            conn.execute(text('''INSERT INTO scripts VALUES ('one','商品短片','主播','水杯','approved',1,
                '[{"speech":"杯口容易清洗"}]','[{"name":"示例","url":"https://example.test/video"}]',
                '[]','[]','2026-05-10','2026-05-10','内部审批草稿')'''))
            factory = MagicMock()
            reader = factory.return_value.__aenter__.return_value
            reader.execute = AsyncMock(side_effect=lambda sql, params: conn.execute(sql, params))
            with patch.object(scripts, "session_factory", factory):
                result = await scripts.get_script("one", auth.CurrentUser("e","e@example.test","员工",["employee"]))
        self.assertEqual(result["script"]["segments"][0]["speech"], "杯口容易清洗")
        self.assertEqual(result["script"]["references"][0]["name"], "示例")
        self.assertNotIn("内部审批草稿", str(result))
        self.assertNotIn("内部审核员", str(result))
        self.assertEqual(result["script"]["lockedSegmentIds"], ["sample"])
        self.assertEqual([result[k] for k in ("versions","feedback","reviews","statusHistory")], [[],[],[],[]])


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "set RESEARCH_TEST_DB=1 for Postgres")
class RoleTests(unittest.IsolatedAsyncioTestCase):
    async def test_migration_privilege_ceiling_sessions_and_last_boss(self):
        schema = "test_fixed_roles_" + uuid.uuid4().hex
        control = create_async_engine(settings.database_url, poolclass=NullPool)
        db = create_async_engine(settings.database_url, poolclass=NullPool,
                                 connect_args={"server_settings":{"search_path":schema}})
        factory = async_sessionmaker(db,expire_on_commit=False)
        async with control.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            password = "original-test!password"
            original_hash = hash_password(password)
            async with db.begin() as conn:
                await conn.run_sync(migrate_research,"0002_rbac.py")
                for uid, role in [("a","owner"),("b","admin"),("c","boss"),("d","editor")]:
                    await conn.execute(text("INSERT INTO users(id,email,name,password_hash) VALUES (:id,:email,:id,:h)"),
                                       {"id":uid,"email":uid+"@example.test","h":original_hash})
                    await conn.execute(text("INSERT INTO casbin_rule(ptype,v0,v1) VALUES ('g',:sub,:role)"),
                                       {"sub":"user:"+uid,"role":role})
                await conn.execute(text("INSERT INTO casbin_rule(ptype,v0,v1,v2) VALUES ('p','user:c','user.manage','access')"))
                await conn.run_sync(migrate_research,"0015_fixed_roles.py")
                data = (await conn.execute(text("SELECT role,password_hash FROM users ORDER BY id"))).all()
                self.assertEqual([x[0] for x in data], ["boss","root","employee","employee"])
                self.assertTrue(all(x[1] == original_hash for x in data))
                self.assertEqual((await conn.execute(text("SELECT count(*) FROM rbac_rules_before_0015"))).scalar(),5)
            with ExitStack() as patches:
                patches.enter_context(patch.object(rbac,"engine",db))
                patches.enter_context(patch.object(rbac,"_enforcer",None))
                for module in (seed, auth, rbac, users, roles, sessions, login):
                    patches.enter_context(patch.object(module,"session_factory",factory))
                await rbac.init_rbac()
                await seed.seed_rbac()
                await seed.ensure_admin()
                self.assertFalse(await rbac.allowed("c","user.manage"))
                async with AsyncExitStack() as clients:
                    async def client(uid):
                        raw = uuid.uuid4().hex
                        async with db.begin() as conn:
                            await conn.execute(text("INSERT INTO sessions(id,user_id,expires_at) VALUES(:sid,:uid,now()+interval '1 hour')"),
                                               {"sid":token_hash(raw),"uid":uid})
                        return await clients.enter_async_context(httpx.AsyncClient(
                            transport=httpx.ASGITransport(app=main.app),base_url=ORIGIN,headers={"Origin":ORIGIN},
                            cookies={COOKIE:raw}))
                    boss, root, staff = await client("a"),await client("b"),await client("c")
                    queries = []

                    def record_query(_conn, _cursor, statement, _parameters, _context, _many):
                        queries.append(statement)

                    event.listen(db.sync_engine, "before_cursor_execute", record_query)
                    try:
                        state = (await staff.get("/api/session")).json()
                        session_reads = len(queries)
                        queries.clear()
                        denied = await staff.get("/api/users")
                        protected_reads = len(queries)
                        queries.clear()
                        invalid = await staff.post("/api/research", json={})
                        nested_reads = len(queries)
                    finally:
                        event.remove(db.sync_engine, "before_cursor_execute", record_query)
                    self.assertEqual(state["roles"], ["employee"])
                    self.assertIn("task.read", state["permissions"])
                    self.assertNotIn("user.manage", state["permissions"])
                    self.assertFalse(state["isAdmin"])
                    self.assertEqual(denied.status_code, 403)
                    self.assertEqual(invalid.status_code, 400)
                    self.assertEqual((session_reads, protected_reads, nested_reads), (1, 1, 1))
                    for path in ["/api/users","/api/roles","/api/workbench","/api/product-tasks","/api/integrations"]:
                        self.assertEqual((await staff.get(path)).status_code,403,path)
                    roles_result = (await root.get("/api/roles")).json()["roles"]
                    self.assertEqual([x["name"] for x in roles_result],["boss","root","employee"])
                    self.assertEqual((await boss.post("/api/roles",json={"name":"god"})).status_code,405)
                    self.assertIn((await root.patch("/api/roles/employee",json={"permissions":["*"]})).status_code,[404,405])
                    basic = {"email":"member2@example.test","name":"测试","password":password}
                    for invalid in [[],["boss","root"],["employee","employee"],["member"],None]:
                        self.assertEqual((await boss.post("/api/users",json=basic|{"roles":invalid})).status_code,400)
                        self.assertEqual((await boss.patch("/api/users/c",json={"roles":invalid})).status_code,400)
                    self.assertEqual((await root.post("/api/users",json=basic|{"roles":["boss"]})).status_code,403)
                    for data in [{"password":"reset-example-pass"}, {"is_active":False}, {"name":"变更"}, {"roles":["root"]}]:
                        self.assertEqual((await root.patch("/api/users/a",json=data)).status_code,403)
                    self.assertEqual((await root.delete("/api/users/a")).status_code,403)
                    self.assertEqual((await root.patch("/api/users/b",json={"roles":["boss"],"password":"root-to-boss-test"})).status_code,403)
                    self.assertEqual((await boss.patch("/api/users/a",json={"roles":["employee"]})).status_code,409)
                    self.assertEqual((await boss.patch("/api/users/d",json={"roles":["boss"],"password":password})).status_code,400)
                    former = await client("d")
                    promoted = await boss.patch("/api/users/d",json={"roles":["boss"],"password":"new!boss!test!password"})
                    self.assertEqual(promoted.status_code,200,promoted.text)
                    self.assertEqual((await former.get("/api/users")).status_code,401)
                    from app.core.errors import ApiError
                    with self.assertRaises(ApiError):
                        await auth.create_session("d",None,original_hash)
                    other_boss = await client("d")
                    responses = await asyncio.gather(
                        boss.patch("/api/users/d",json={"roles":["employee"]}),
                        other_boss.patch("/api/users/a",json={"roles":["employee"]}))
                    self.assertEqual(sorted(r.status_code for r in responses),[200,401])
                    async with db.begin() as conn:
                        self.assertEqual((await conn.execute(text("SELECT count(*) FROM users WHERE role='boss' AND is_active"))).scalar(),1)
                        await conn.execute(text("UPDATE users SET role='employee' WHERE role='boss'"))
                    with patch.object(settings,"admin_email","c@example.test"),patch.object(settings,"admin_password","bootstrap-test!password"):
                        with self.assertRaisesRegex(RuntimeError,"未占用"):
                            await seed.ensure_admin()
                    with patch.object(settings,"admin_email","recovery@example.test"),patch.object(settings,"admin_password","bootstrap-test!password"):
                        await seed.ensure_admin()
                        await seed.ensure_admin()
                    async with db.begin() as conn:
                        self.assertEqual((await conn.execute(text("SELECT count(*) FROM users WHERE role='boss'"))).scalar(),1)
        finally:
            await db.dispose()
            # Only the UUID-named schema created above is removed.
            async with control.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await control.dispose()


if __name__ == "__main__":
    unittest.main()
