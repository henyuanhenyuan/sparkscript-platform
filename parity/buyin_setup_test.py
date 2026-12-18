"""Local official-authorization contracts. The tests use private temporary folders, not the project profile."""
import json
import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"services/api"))
sys.path.insert(0,str(ROOT/"services/sources"))
from app.api import buyin_setup as routes
from app.core import auth, buyin_setup as setup, buyin_setup_store as store, buyin_setup_resume as resume
from app.core.errors import ApiError
from buyin_setup_browser import HOME, NeedsPage, buyin_storage, make_template, permitted
from buyin_scope import report_address

BASE="https://buyin.jinritemai.com"
TEST_SKU="84711"


class OfficialPages(unittest.TestCase):
    def test_promotion_entry_keeps_its_own_id_and_never_becomes_a_sku_template(self):
        url = BASE + "/dashboard/merch-picking-library/merch-promoting?id=95712"
        self.assertEqual(report_address(url+"&universal_page_params_id=unused", TEST_SKU),(url,None))
        self.assertEqual(routes.buyin_product_entry.promotion_page("95712"), url)
        self.assertIsNone(routes.buyin_product_entry.promotion_page("https://example.test"))
        with self.assertRaises(NeedsPage):
            report_address(url+"&id=222", TEST_SKU)

    def test_template_keeps_exact_sku_and_operational_filters_only(self):
        tpl=make_template(BASE+"/product/84711/videos?sort=desc&product_id=84711&token=test-only&redirect=https://example.test",TEST_SKU)
        self.assertEqual(tpl,BASE+"/product/{productId}/videos?sort=desc&product_id={productId}")
        self.assertEqual(make_template(BASE+"/app#/detail?goodsId=84711&offset=0",TEST_SKU),
                         BASE+"/app#/detail?goodsId={productId}&offset=0")
        for url in (HOME,BASE+"/login?productId=84711",BASE+"/view?itemId=847110",
                    BASE+"/list?foo=84711",BASE+"/list?productId=84711&productId=84712",
                    "https://buyin.jinritemai.com.example.test/view?productId=84711",
                    "https://example.test@buyin.jinritemai.com/view?productId=84711",
                    "https://www.douyinec.com/view?productId=84711"):
            with self.subTest(url=url),self.assertRaises(NeedsPage):
                make_template(url,TEST_SKU)
        self.assertTrue(permitted(HOME))
        self.assertTrue(permitted("https://www.douyinec.com/"))
        self.assertFalse(permitted("https://user@buyin.jinritemai.com/"))
        self.assertFalse(permitted("https://www.douyinec.com.example.test/login"))

    def test_cookie_scope_and_expiry(self):
        template={"name":"sessionid","value":"synthetic","expires":-1}
        filtered=buyin_storage({"cookies":[{**template,"domain":".jinritemai.com"},
                    {**template,"domain":".douyin.com"},{**template,"domain":"example.test"},
                    {**template,"domain":".jinritemai.com","expires":1}],"origins":[]})
        self.assertEqual([c["domain"] for c in filtered["cookies"]],[".jinritemai.com"])
        with self.assertRaises(NeedsPage): buyin_storage({"cookies":[{**template,"domain":".jinritemai.com","name":"visitor"}]})


class Lifecycle(unittest.IsolatedAsyncioTestCase):
    def test_reopening_waits_for_the_old_owned_profile_to_close_without_holding_store_lock(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True):
            folder, old = Path(tmp), "f" * 32
            store.save(folder, {"runId": old, "browserId": old, "actor": "owner", "taskId": "task",
                               "sku": TEST_SKU, "protocol": 3, "status": "cancelled", "workerPid": 123,
                               "heartbeat": store.time.time(), "message": "cancelled"})
            alive = [True]
            def finish(_):
                with store.lock(folder):
                    alive[0] = False
            def launch(*args):
                self.assertFalse(alive[0], "Do not reopen a profile while its old browser still owns it")
            with patch.object(setup, "worker_alive", side_effect=lambda state: alive[0]), \
                    patch.object(setup.time, "sleep", side_effect=finish) as pause, \
                    patch.object(setup, "_launch", side_effect=launch) as opening:
                setup.operation("start", "task", "owner", sku=TEST_SKU)
                pause.assert_called()
                opening.assert_called_once()

    def test_new_product_reuses_the_same_owners_live_browser_without_reauthorization(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), patch.object(setup, "_launch") as launch, \
                patch.object(setup, "worker_alive", return_value=True, create=True):
            folder, browser, old = Path(tmp), "a" * 32, "b" * 32
            state = {"runId": old, "browserId": browser, "protocol": 3, "taskId": "old-task", "actor": "owner",
                     "sku": TEST_SKU, "status": "ready", "workerPid": 12345, "heartbeat": store.time.time(),
                     "message": "old snapshot", "loginVerified": True, "reportMode": "snapshot", "snapshotId": old}
            store.save(folder, state)
            result = setup.operation("start", "new-task", "owner", sku="55555", promotion_id="66666")
            launch.assert_not_called()
            self.assertEqual(result["status"], "waiting")
            self.assertNotEqual(result["runId"], old)
            self.assertTrue(result["loginVerified"])
            self.assertFalse(result["snapshotReady"] or result["reportBound"])
            changed = store.read(folder)
            self.assertEqual(changed["browserId"], browser)
            self.assertEqual((changed["taskId"], changed["sku"]), ("new-task", "55555"))
            self.assertEqual(changed["openPromotionId"], "66666")
            with self.assertRaises(ApiError): setup.operation("confirm", "old-task", "owner", old, TEST_SKU)
            with self.assertRaises(ApiError): setup.operation("start", "third-task", "another-owner", sku="77777")

    def test_expiry_after_resaving_a_restored_login_also_invalidates_its_old_report(self):
        from buyin_profile import profile
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}):
            folder, old, current = Path(tmp), "d" * 32, "e" * 32
            storage = {"cookies": []}
            state = {"runId": old, "actor": "owner", "taskId": "task", "sku": TEST_SKU,
                     "status": "waiting", "heartbeat": store.time.time(), "message": "test"}
            store.save(folder, state)
            self.assertTrue(store.save_login(folder, old, storage, waiting=True))
            store.update(folder, old, {"waiting"}, "checking", "test")
            self.assertTrue(store.publish(folder, old, {"mode": "product", "productId": TEST_SKU,
                             "reportUrl": BASE + "/videos?productId=" + TEST_SKU}, storage))
            store.save(folder, {**state, "runId": current})
            self.assertTrue(store.save_login(folder, current, storage, waiting=True))
            self.assertTrue(profile().capabilities(TEST_SKU)["ready"])
            store.mark_login_expired(folder, current)
            self.assertFalse(profile().capabilities(TEST_SKU)["ready"])

    def test_expiry_disables_only_the_matching_active_report_profile(self):
        from buyin_profile import profile
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}):
            folder, old, other = Path(tmp), "b" * 32, "c" * 32
            for run in (old, other):
                target = folder / "profiles" / run
                target.mkdir(parents=True)
                store.put(target / "storage-state.json", json.dumps({"cookies": []}))
                store.put(target / "report-binding.json", json.dumps({"mode": "product", "productId": TEST_SKU,
                          "reportUrl": BASE + "/videos?productId=" + TEST_SKU}))
            session = folder / "sessions" / old
            session.mkdir(parents=True)
            store.put(session / "storage-state.json", json.dumps({"cookies": []}))
            (folder / "logins").mkdir()
            selection = {"profile": old, "actor": "owner"}
            store.put(store._actor_index(folder, "owner"), json.dumps(selection))
            store.put(folder / "login.json", json.dumps(selection))
            store.put(folder / "active.json", json.dumps({"profile": old}))
            state = {"runId": "a" * 32, "actor": "owner", "taskId": "task", "sku": TEST_SKU,
                     "status": "waiting", "heartbeat": store.time.time(), "message": "test"}
            store.save(folder, state)
            self.assertTrue(profile().capabilities(TEST_SKU)["ready"])
            store.mark_login_expired(folder, state["runId"])
            self.assertFalse(profile().capabilities(TEST_SKU)["ready"])
            self.assertIsNone(store.login_file(folder, "owner"))
            store.put(folder / "active.json", json.dumps({"profile": other}))
            store.mark_login_expired(folder, state["runId"])
            self.assertEqual(store.get(folder / "active.json")["profile"], other)
            self.assertTrue(profile().capabilities(TEST_SKU)["ready"])

    async def test_original_video_lookup_is_explicit_and_reuses_only_this_tasks_verified_entry(self):
        from unittest.mock import MagicMock
        from app.core import buyin_product_resolver
        from app.core.research import store as research_store
        from app.core import db, integrations
        navigation = routes.buyin_product_entry
        result = MagicMock()
        result.all.return_value = []
        session = AsyncMock()
        session.execute.return_value = result
        context = MagicMock()
        context.__aenter__.return_value = session
        task = {"productUrl": "https://www.douyin.com/video/7653736433160980623",
                "resolvedProductUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + TEST_SKU}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(db, "session_factory", return_value=context), \
                patch.object(research_store, "task_product", AsyncMock(return_value=task)), \
                patch.object(integrations, "get_connection", AsyncMock(return_value={"enabled": True})), \
                patch.object(buyin_product_resolver, "resolve", AsyncMock(return_value="95712")) as lookup:
            self.assertIsNone(await navigation.find_promotion("t", TEST_SKU))
            lookup.assert_not_awaited()
            self.assertEqual(await navigation.find_promotion("t", TEST_SKU, resolve=True), "95712")
            lookup.assert_awaited_once()
            store.save(Path(tmp), {"taskId": "t", "sku": TEST_SKU, "verifiedPromotionId": "95712"})
            self.assertEqual(await navigation.find_promotion("t", TEST_SKU, resolve=True), "95712")
            self.assertIsNone(await navigation.find_promotion("another-task", TEST_SKU))
            lookup.assert_awaited_once()

    def test_navigating_same_owner_window_consumes_once_and_never_confirms_the_rank(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"BUYIN_AUTH_DIR":tmp}):
            folder, run = Path(tmp), "a"*32
            state={"runId":run, "actor":"owner", "taskId":"t", "sku":TEST_SKU, "status":"waiting",
                   "heartbeat":store.time.time(), "canOpenProduct":True}
            store.save(folder,state)
            navigation = routes.buyin_product_entry
            with self.assertRaises(ApiError):
                navigation.request_promotion("t","different",run,TEST_SKU,"95712")
            navigation.request_promotion("t","owner",run,TEST_SKU,"95712")
            self.assertEqual(navigation.take_promotion(folder,run), navigation.promotion_page("95712"))
            self.assertIsNone(navigation.take_promotion(folder,run))
            self.assertEqual(store.read(folder)["status"],"waiting")
            self.assertFalse((folder/"active.json").exists())

    def test_observing_existing_creator_window_never_grants_collection_or_reuse(self):
        state = {"taskId":"t", "sku":TEST_SKU, "actor":"manager", "runId":"a"*32,
                 "status":"waiting", "message":"无法从当前榜单地址独立核对商品编号",
                 "desktopLoginObservedUntil":store.time.time() + 90}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            view = setup._view(folder, state, "t", "manager", True, TEST_SKU)
            self.assertTrue(view["loginVerified"] and view["legacyWindow"])
            self.assertFalse(view["configured"] or view["reportBound"] or view["savedLoginAvailable"])
            self.assertNotIn("无法从当前榜单地址", view["message"])
            self.assertFalse(setup._view(folder,state,"t","other",True,TEST_SKU)["loginVerified"])
            self.assertFalse(setup._view(folder,{**state,"desktopLoginObservedUntil":0},
                                         "t","manager",True,TEST_SKU)["loginVerified"])

    async def test_only_verified_confirmation_resumes_once_across_observers(self):
        user=SimpleNamespace(id="test-owner")
        with tempfile.TemporaryDirectory() as tmp, patch.object(resume.research_store,"read",new_callable=AsyncMock) as read, \
                patch.object(resume.research_runs,"resume_after_input",new_callable=AsyncMock) as apply:
            folder=Path(tmp)
            run="a"*32
            state={"runId":run,"taskId":"r","actor":user.id,"status":"waiting","heartbeat":store.time.time()}
            store.save(folder,state)
            await resume._watch(folder,run,"r",user)
            apply.assert_not_awaited()
            state["status"]="ready";store.save(folder,state)
            read.return_value={"id":"r"}
            await asyncio.gather(resume._watch(folder,run,"r",user),resume._watch(folder,run,"r",user))
            apply.assert_awaited_once_with({"id":"r"},user,authorization=True)
            read.assert_awaited_once_with("r")

    async def test_confirmed_profile_retries_when_collector_could_not_see_this_product(self):
        user=SimpleNamespace(id="manager")
        run_id="b"*32
        with tempfile.TemporaryDirectory() as tmp, patch.object(resume.research_store,"read",AsyncMock(return_value={"id":"task"})), \
                patch.object(resume.research_runs,"resume_after_input",AsyncMock(
                    side_effect=[ApiError(503,"当前商品榜单仍不可读"),{"continuedRun":{"id":"run"}}])) as apply:
            folder=Path(tmp)
            store.save(folder,{"runId":run_id,"taskId":"task","actor":"manager","status":"ready","heartbeat":store.time.time()})
            await resume._watch(folder,run_id,"task",user)
            self.assertFalse(store.read(folder).get("resumeDispatched"))
            await resume._watch(folder,run_id,"task",user)
            await resume._watch(folder,run_id,"task",user)
            self.assertEqual(apply.await_count,2)
            self.assertTrue(store.read(folder)["resumeDispatched"])

    async def test_admin_only_machine_singleton_confirm_cancel_and_atomic_publish(self):
        app=FastAPI()
        app.include_router(routes.router,prefix="/api")
        @app.exception_handler(ApiError)
        async def error(_,e):return JSONResponse({"error":e.message},status_code=e.status)
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"BUYIN_AUTH_DIR":str(Path(tmp)/"auth")}), \
                patch.object(setup,"desktop",return_value=True),patch.object(setup,"_launch") as launch, \
                patch.object(resume,"start") as observe, \
                patch.object(setup,"task_sku",AsyncMock(return_value=TEST_SKU)), \
                patch.object(routes.buyin_product_entry,"find_promotion",AsyncMock(return_value=None)), \
                patch.object(auth,"current_user",AsyncMock(return_value=SimpleNamespace(id="boss", roles=["boss"]))), \
                patch.object(auth.rbac,"permits",return_value=False) as rights:
            root=store.directory()
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test",headers={"Origin":"http://test"}) as c:
                path="/api/buyin/setup"
                for method,suffix,data in [("get","",{}),("post","/start",{"taskId":"t"}),("post","/confirm",{"taskId":"t","runId":"a"*32})]:
                    r=await c.request(method,path+suffix,**({"json":data} if data else {}))
                    self.assertEqual(r.status_code,403)
                rights.return_value=True
                self.assertEqual((await c.get(path)).json()["status"],"idle")
                observe.assert_not_called()
                self.assertFalse(root.exists())
                form={"taskId":"t"}
                actual=(await c.post(path+"/start",json=form)).json()
                self.assertEqual(actual["status"],"opening")
                run=actual["runId"]; form["runId"]=run
                self.assertEqual((await c.post(path+"/start",json={"taskId":"t"})).json()["runId"],run)
                launch.assert_called_once()
                self.assertEqual((await c.post(path+"/start",json={"taskId":"other"})).status_code,409)
                self.assertTrue(store.update(root,run,{"opening"},"waiting","确认测试"))
                self.assertEqual((await c.post(path+"/confirm",json=form)).json()["status"],"checking")
                observe.assert_called_once()
                self.assertEqual((await c.post(path+"/cancel",json=form)).json()["status"],"cancelled")
                self.assertFalse(store.publish(root,run,"test",{}))
                self.assertFalse((root/"active.json").exists())
                run=(await c.post(path+"/start",json={"taskId":"t"})).json()["runId"]
                store.update(root,run,{"opening"},"waiting","确认测试")
                await c.post(path+"/confirm",json={"taskId":"t","runId":run})
                self.assertTrue(store.publish(root,run,"test-template",{"test":"only"}))
                result=(await c.get(path+"?taskId=t")).json()
                self.assertEqual(result["status"],"ready")
                self.assertTrue(result["configured"])
                self.assertFalse(any(k in result for k in ("sku","actor","cookie","template","credentials")))
                self.assertEqual(json.loads((root/"active.json").read_text())["profile"],run)
                self.assertEqual(json.loads((root/"profiles"/run/"storage-state.json").read_text()),{"test":"only"})
                with patch.object(setup,"desktop",return_value=False):
                    denied=await c.post(path+"/start",json={"taskId":"t"})
                    self.assertEqual(denied.status_code,409)
                    self.assertIn("CSV/XLSX",denied.text)

if __name__=="__main__":unittest.main()