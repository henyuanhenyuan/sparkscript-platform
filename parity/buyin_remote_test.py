"""Remote Buyin access requires HTTPS and stays scoped to the owning task and operator."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "services/api"), str(ROOT / "services/sources")]
from app.api import buyin_setup as routes
from app.core import buyin_remote, buyin_setup as setup, buyin_setup_store as store
from app.core.auth import CurrentUser
from app.core.errors import ApiError

SKU = "3533482752429133790"
RUN = "a" * 32
PROMOTION = "3823716604072558811"
PRODUCT_NAME = "百应选品测试商品"


class RemoteBuyinTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"BUYIN_AUTH_DIR": str(self.folder)}))
        self.enterContext(patch.object(setup.settings, "buyin_browser_mode", "remote"))
        self.enterContext(patch.object(setup, "desktop", return_value=True))
        self.enterContext(patch.object(setup, "task_sku", AsyncMock(return_value=SKU)))
        self.enterContext(patch.object(setup, "task_identity", AsyncMock(return_value=(SKU, PRODUCT_NAME))))
        self.enterContext(patch.object(routes.buyin_product_entry, "find_promotion", AsyncMock(return_value=None)))
        self.enterContext(patch.object(routes.buyin_setup_resume, "start"))
        self.launch = self.enterContext(patch.object(setup, "_launch"))
        self.actor = CurrentUser("owner", "owner@example.test", "管理员", ["root"])
        self.app = FastAPI()
        self.app.include_router(routes.router, prefix="/api")
        for guard in (routes.manager, routes.writer):
            self.app.dependency_overrides[guard.dependency] = lambda: self.actor

        @self.app.exception_handler(ApiError)
        async def error(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

    def client(self, scheme="https"):
        origin = f"{scheme}://studio.test"
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=origin, headers={"Origin": origin})

    def state(self, **values):
        state = {"taskId": "task", "actor": "owner", "runId": RUN, "browserId": RUN, "sku": SKU,
                 "status": "waiting", "protocol": 3, "remoteBrowser": True, "heartbeat": time.time(),
                 "workerPid": os.getpid(), "message": "waiting"}
        store.save(self.folder, {**state, **values})

    async def test_only_https_can_start_a_remote_official_window(self):
        async with self.client("http") as client:
            status = await client.get("/api/buyin/setup?taskId=task")
            self.assertFalse(status.json()["desktopAvailable"])
            rejected = await client.post("/api/buyin/setup/start", json={"taskId": "task"})
            self.assertEqual(rejected.status_code, 403)
        self.launch.assert_not_called()
        async with self.client() as client:
            opened = await client.post("/api/buyin/setup/start", json={"taskId": "task"})
        self.assertEqual(opened.status_code, 200, opened.text)
        self.assertTrue(opened.json()["remoteBrowser"])
        self.assertTrue(store.read(self.folder)["remoteBrowser"])
        self.launch.assert_called_once()

    async def test_frame_and_click_cannot_cross_tasks_or_operators(self):
        self.state()
        frame = self.folder / f"remote-{RUN}.jpg"
        frame.write_bytes(b"fixture screen")
        async with self.client() as client:
            ok = await client.get(f"/api/buyin/setup/frame?taskId=task&runId={RUN}")
            self.assertEqual((ok.status_code, ok.content), (200, b"fixture screen"))
            self.assertIn("no-store", ok.headers.get("cache-control", ""))
            wrong_task = await client.get(f"/api/buyin/setup/frame?taskId=other&runId={RUN}")
            self.assertEqual(wrong_task.status_code, 404)
            command = {"taskId": "task", "runId": RUN,"command": {"kind": "click", "x": 250, "y": 100}}
            wrong_origin = await client.post("/api/buyin/setup/input", json=command, headers={"Origin": "https://other.test"})
            self.assertEqual(wrong_origin.status_code, 403)
            self.actor = CurrentUser("other", "other@example.test", "其他人", ["root"])
            wrong_owner = await client.post("/api/buyin/setup/input", json=command)
            self.assertEqual(wrong_owner.status_code, 404)
            self.assertNotIn("remoteInput", store.read(self.folder))
            self.actor = CurrentUser("owner", "owner@example.test", "管理员", ["root"])
            accepted = await client.post("/api/buyin/setup/input", json=command)
            self.assertEqual(accepted.status_code, 200, accepted.text)
            self.assertEqual(store.read(self.folder)["remoteInput"], command["command"])

    async def test_authorization_is_shared_with_task_reads_but_not_with_another_login(self):
        first_session, next_session = "1" * 64, "2" * 64
        self.state(loginVerified=True)
        self.assertTrue(store.save_login(self.folder, RUN, {"cookies": [], "origins": []}, waiting=True))
        self.actor.session_id = first_session
        url = "/api/buyin/setup/authorization"
        async with self.client() as client:
            response = await client.get(url)
            self.assertIn("no-store", response.headers["Cache-Control"])
            before = response.json()
            self.assertTrue(before["supported"])
            self.assertFalse(before["authorized"])
            opened = (await client.post(url, json={})).json()
            self.assertEqual(opened["taskId"], "account-authorization")
            self.assertNotEqual(opened["runId"], RUN)
            self.assertEqual((await client.post(url, json={})).json()["runId"], opened["runId"])
            self.launch.assert_called_once()
            started = await client.post("/api/buyin/setup/read", json={"taskId": "task", "rankingMetric": "gmv"})
            self.assertEqual(started.status_code, 200, started.text)
            reading = started.json()
            self.assertEqual(store.read(self.folder)["productName"], PRODUCT_NAME)
            pending = (await client.get(url)).json()
            self.assertEqual((pending["taskId"], pending["runId"]), ("task", reading["runId"]))
            self.assertFalse(pending["authorized"])
            self.launch.assert_called_once()

            store.update(self.folder, reading["runId"], {"opening"}, "waiting", "等待扫码", workerPid=os.getpid())
            self.assertTrue(store.save_login(self.folder, reading["runId"], {"cookies": [], "origins": []}, waiting=True))
            saved = await client.get(url)
            self.assertTrue(saved.json()["authorized"])
            self.assertNotIn(first_session, saved.text)
            self.assertTrue((await client.post(url, json={})).json()["authorized"])
            self.launch.assert_called_once()

            self.actor.session_id = next_session
            after_login = (await client.get(url)).json()
            self.assertFalse(after_login["authorized"])
            self.assertIsNone(after_login["runId"])
            new_window = (await client.post(url, json={})).json()
            self.assertEqual(new_window["taskId"], "account-authorization")
            self.assertFalse(new_window["authorized"])
            self.assertNotEqual(new_window["runId"], reading["runId"])

    async def test_authorization_requires_https_and_same_origin_to_open(self):
        self.actor.session_id = "1" * 64
        url = "/api/buyin/setup/authorization"
        async with self.client("http") as client:
            self.assertEqual((await client.get(url)).status_code, 403)
            self.assertEqual((await client.post(url, json={})).status_code, 403)
        async with self.client() as client:
            rejected = await client.post(url, json={}, headers={"Origin": "https://other.test"})
            self.assertEqual(rejected.status_code, 403)
        self.launch.assert_not_called()

    async def test_two_task_reads_reuse_the_already_authorized_account_window(self):
        self.actor.session_id = "1" * 64
        products = {"first-task": ("12345", "商品一"), "second-task": ("67890", "商品二")}
        self.enterContext(patch.object(setup, "task_identity", AsyncMock(side_effect=products.__getitem__)))
        self.enterContext(patch.object(routes.buyin_product_entry, "find_promotion",
                                       AsyncMock(side_effect=lambda task, sku, **kwargs: "55555" if task == "first-task" else None)))
        async with self.client() as client:
            opened = (await client.post("/api/buyin/setup/authorization", json={})).json()
            browser_id = opened["runId"]
            store.update(self.folder, browser_id, {"opening"}, "waiting", "等待扫码", workerPid=os.getpid())
            self.assertTrue(store.save_login(self.folder, browser_id, {"cookies": [], "origins": []}, waiting=True))
            previous_run = None
            for task_id, (sku, _) in products.items():
                result = await client.post("/api/buyin/setup/read", json={"taskId": task_id, "rankingMetric": "gmv"})
                self.assertEqual(result.status_code, 200, result.text)
                run_id = result.json()["runId"]
                self.assertNotEqual(run_id, previous_run)
                self.assertTrue(result.json()["loginVerified"])
                self.assertTrue(store.advance_restored_read(self.folder, run_id, time.monotonic()))
                state = store.read(self.folder)
                self.assertEqual((state["taskId"], state["sku"]), (task_id, sku))
                self.assertEqual(state["initialPromotionId"], "55555" if task_id == "first-task" else None)
                self.assertFalse(state.get("readFailure"))
                store.update(self.folder, run_id, {"checking"}, "ready", "榜单已保存。")
                self.assertEqual(store.read(self.folder)["browserId"], browser_id)
                self.assertTrue((await client.get("/api/buyin/setup/authorization")).json()["authorized"])
                previous_run = run_id
            self.launch.assert_called_once()

    async def test_official_expiry_in_a_retained_window_requires_a_new_scan(self):
        self.actor.session_id = "1" * 64
        self.state(workbenchSession=self.actor.session_id)
        self.assertTrue(store.save_login(self.folder, RUN, {"cookies": [], "origins": []}, waiting=True))
        store.update(self.folder, RUN, {"waiting"}, "ready", "已读取榜单。")
        url = "/api/buyin/setup/authorization"
        async with self.client() as client:
            self.assertTrue((await client.get(url)).json()["authorized"])
            store.mark_login_expired(self.folder, RUN)
            self.assertFalse((await client.get(url)).json()["authorized"])
            reopened = (await client.post(url, json={})).json()
        self.assertEqual((reopened["status"], reopened["taskId"], reopened["runId"]), ("waiting", "task", RUN))
        self.assertFalse(reopened["authorized"])
        self.launch.assert_not_called()

    async def test_remote_frame_and_input_are_private_to_the_current_workbench_session(self):
        self.actor.session_id = "1" * 64
        self.state(workbenchSession=self.actor.session_id)
        (self.folder / f"remote-{RUN}.jpg").write_bytes(b"fixture screen")
        command = {"taskId": "task", "runId": RUN, "command": {"kind": "click", "x": 250, "y": 100}}
        async with self.client() as client:
            frame = f"/api/buyin/setup/frame?taskId=task&runId={RUN}"
            self.assertEqual((await client.get(frame)).status_code, 200)
            self.actor.session_id = "2" * 64
            self.assertEqual((await client.get(frame)).status_code, 404)
            self.assertEqual((await client.post("/api/buyin/setup/input", json=command)).status_code, 404)
        self.assertNotIn("remoteInput", store.read(self.folder))

    async def test_qr_frame_returns_coordinates_and_full_frame_clears_them(self):
        self.actor.session_id = "1" * 64
        self.state(workbenchSession=self.actor.session_id, remoteViewedAt=time.time())
        url = f"/api/buyin/setup/frame?taskId=task&runId={RUN}"
        async with self.client() as client:
            buyin_remote.save_frame(self.folder, RUN, b"qr frame", region=(740, 120, 320, 360))
            clipped = await client.get(url)
            self.assertEqual(clipped.content, b"qr frame")
            self.assertEqual(clipped.headers["X-Buyin-Frame-Region"], "740,120,320,360")
            buyin_remote.save_frame(self.folder, RUN, b"role selection")
            full = await client.get(url)
            self.assertEqual(full.content, b"role selection")
            self.assertNotIn("X-Buyin-Frame-Region", full.headers)

    async def test_pending_read_can_only_be_observed_by_its_original_workbench_session(self):
        active, other = "1" * 64, "2" * 64
        self.state(status="ready", loginVerified=True, workbenchSession=active, requestedRankingMetric="gmv")
        self.assertEqual(store.observe_confirmation(self.folder, RUN, "task", "owner", workbench_session=other), "finished")
        self.assertIsNone(buyin_remote.requested_ranking(self.folder, RUN, "task", "owner", workbench_session=other))
        self.assertEqual(buyin_remote.requested_ranking(self.folder, RUN, "task", "owner", workbench_session=active), "gmv")
        self.assertEqual(store.observe_confirmation(self.folder, RUN, "task", "owner", workbench_session=active), "ready")
        store.retry_confirmation(self.folder, RUN, "task", "owner", workbench_session=other)
        self.assertEqual(store.observe_confirmation(self.folder, RUN, "task", "owner", workbench_session=active), "finished")

    async def test_an_abandoned_scan_releases_the_window_despite_passive_frame_polls(self):
        self.state(loginVerified=True)
        self.assertTrue(store.save_login(self.folder, RUN, {"cookies": [], "origins": []}, waiting=True))
        self.state(readRequested=True, automaticRead=True, remoteActivityAt=time.time() - 16 * 60,
                   remoteViewedAt=time.time(), initialPromotionId=PROMOTION)
        async with self.client() as client:
            expired = (await client.get("/api/buyin/setup?taskId=task")).json()
            self.assertEqual(expired["status"], "error")
            self.assertFalse(expired["readPending"])
            self.assertTrue(expired["savedLoginAvailable"])

            self.actor = CurrentUser("other", "other@example.test", "其他人", ["root"])
            opened = await client.post("/api/buyin/setup/start", json={"taskId": "task"})
            self.assertEqual(opened.status_code, 200, opened.text)
        self.assertEqual(store.read(self.folder)["actor"], "other")

    async def test_idle_window_is_released_after_navigation_but_an_active_check_can_finish(self):
        for phase in ("waiting", "ready", "checking"):
            with self.subTest(phase=phase):
                self.state(status=phase, loginVerified=True, remoteActivityAt=time.time() - 6 * 60,
                           remoteViewedAt=time.time() - 6 * 60)
                async with self.client() as client:
                    view = (await client.get("/api/buyin/setup?taskId=task")).json()
                self.assertEqual(view["status"], {"waiting": "error", "ready": "cancelled", "checking": "checking"}[phase])

    async def test_idle_window_keeps_the_last_automatic_ranking_failure(self):
        reason = "已找到本品结算金额榜，尚未核验到本商品逐视频成交金额（GMV）榜。"
        self.state(loginVerified=True, automaticRead=True, message=reason, readFailure=reason,
                   remoteActivityAt=time.time() - 6 * 60)
        async with self.client() as client:
            status = (await client.get("/api/buyin/setup?taskId=task")).json()
        self.assertEqual(status["status"], "error")
        self.assertEqual(status["message"], reason)

    async def test_platform_restriction_blocks_another_read_after_the_browser_closes(self):
        self.actor.session_id = "current-workbench-session"
        for issue, code in (("rate_limit", 429), ("permission", 403)):
            with self.subTest(issue=issue):
                self.state(pageIssue=issue, message="百应限制了此请求。", loginVerified=True,
                           automaticRead=True, workbenchSession=self.actor.session_id, initialPromotionId=PROMOTION,
                           remoteActivityAt=time.time() - 6 * 60)
                async with self.client() as client:
                    state = (await client.get("/api/buyin/setup?taskId=task")).json()
                    self.assertEqual((state["status"], state["pageIssue"]), ("error", issue))
                    response = await client.post("/api/buyin/setup/read", json={"taskId": "task", "rankingMetric": "gmv"})
                self.assertEqual(response.status_code, code)
        routes.buyin_product_entry.find_promotion.assert_not_awaited()
        self.launch.assert_not_called()

    async def test_status_reuses_the_owned_window_promotion_without_resolving_it_again(self):
        self.state(verifiedPromotionId=PROMOTION)
        async with self.client() as client:
            response = await client.get("/api/buyin/setup?taskId=task")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["promotionPageUrl"].endswith("?id=" + PROMOTION))
        routes.buyin_product_entry.find_promotion.assert_not_awaited()

    async def test_read_requires_official_login_and_queues_the_requested_metric(self):
        self.state()
        payload = {"taskId": "task", "runId": RUN, "rankingMetric": "settlement"}
        async with self.client() as client:
            unauthorized = await client.post("/api/buyin/setup/read", json=payload)
            self.assertEqual(unauthorized.status_code, 409)
            self.assertEqual(store.read(self.folder)["status"], "waiting")
            self.state(loginVerified=True)
            with patch.object(setup, "worker_alive", return_value=True):
                queued = await client.post("/api/buyin/setup/read", json=payload)
            self.assertEqual(queued.status_code, 200, queued.text)
        current = store.read(self.folder)
        self.assertEqual(current["status"], "checking")
        self.assertEqual(current["requestedRankingMetric"], "settlement")

    async def test_gmv_read_without_window_starts_authorization_and_waits_for_one_scan(self):
        routes.buyin_product_entry.find_promotion.return_value = PROMOTION
        payload = {"taskId": "task", "rankingMetric": "gmv"}
        async with self.client() as client:
            response = await client.post("/api/buyin/setup/read", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            opened = response.json()
            run = opened["runId"]
            self.assertTrue(opened["readPending"])
            self.assertEqual(opened["status"], "opening")
            self.launch.assert_called_once_with(run, self.folder)
            routes.buyin_setup_resume.start.assert_called_once_with(run, "task", self.actor)
            store.update(self.folder, run, {"opening"}, "waiting", "等待扫码", workerPid=os.getpid(), loginExpired=True)
            self.assertFalse(store.advance_restored_read(self.folder, run, time.monotonic() - 1))
            self.assertEqual(store.observe_confirmation(self.folder, run, "task", "owner"), "checking")

            repeated = await client.post("/api/buyin/setup/read", json=payload)
            self.assertEqual(repeated.json()["runId"], run)
            self.launch.assert_called_once()
            self.actor = CurrentUser("other", "other@example.test", "其他人", ["root"])
            other = await client.post("/api/buyin/setup/read", json=payload)
            self.assertEqual(other.status_code, 409)

        self.assertTrue(store.save_login(self.folder, run, {"cookies": [], "origins": []}, waiting=True))
        self.assertTrue(store.advance_restored_read(self.folder, run, time.monotonic() - 1))
        state = store.read(self.folder)
        self.assertEqual((state["status"], state["requestedRankingMetric"], state["initialPromotionId"]),
                         ("checking", "gmv", PROMOTION))

    async def test_gmv_read_arms_an_existing_window_before_login_without_reopening_it(self):
        self.state(loginVerified=False, initialPromotionId=PROMOTION)
        async with self.client() as client:
            response = await client.post("/api/buyin/setup/read", json={"taskId": "task", "rankingMetric": "gmv"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["runId"], RUN)
        self.assertTrue(response.json()["readPending"])
        self.assertFalse(response.json()["loginVerified"])
        self.launch.assert_not_called()

    async def test_interrupted_read_reopens_with_owners_saved_login_and_same_product(self):
        self.state(loginVerified=True, verifiedPromotionId=PROMOTION)
        self.assertTrue(store.save_login(self.folder, RUN, {"cookies": [], "origins": []}, waiting=True))
        self.state(status="checking", loginVerified=True, requestedRankingMetric="gmv", verifiedPromotionId=PROMOTION,
                   heartbeat=time.time() - 180)
        payload = {"taskId": "task", "runId": RUN, "rankingMetric": "gmv"}
        async with self.client() as client:
            view = (await client.get("/api/buyin/setup?taskId=task")).json()
            self.assertEqual(view["status"], "error")
            self.assertTrue(view["savedLoginAvailable"] and view["canResumeRead"])
            self.launch.assert_not_called()

            self.actor = CurrentUser("other", "other@example.test", "其他人", ["root"])
            unauthorized = await client.post("/api/buyin/setup/read", json=payload)
            self.assertEqual(unauthorized.status_code, 409)
            self.launch.assert_not_called()

            self.actor = CurrentUser("owner", "owner@example.test", "管理员", ["root"])
            restarted = await client.post("/api/buyin/setup/read", json=payload)
            self.assertEqual(restarted.status_code, 200, restarted.text)
        next_run = restarted.json()["runId"]
        self.assertNotEqual(next_run, RUN)
        self.launch.assert_called_once_with(next_run, self.folder)
        current = store.read(self.folder)
        self.assertEqual(current["status"], "opening")
        self.assertEqual(current["requestedRankingMetric"], "gmv")
        self.assertEqual(current["initialPromotionId"], PROMOTION)
        self.assertTrue(current["readRequested"])
        routes.buyin_setup_resume.start.assert_called_once_with(next_run, "task", self.actor)

    async def test_interrupted_read_can_resume_after_the_old_window_expires(self):
        self.state(loginVerified=True, verifiedPromotionId=PROMOTION)
        self.assertTrue(store.save_login(self.folder, RUN, {"cookies": [], "origins": []}, waiting=True))
        self.state(status="checking", loginVerified=True, requestedRankingMetric="gmv", verifiedPromotionId=PROMOTION,
                   heartbeat=time.time() - store.TIME_LIMIT - 1)
        async with self.client() as client:
            view = (await client.get("/api/buyin/setup?taskId=task")).json()
        self.assertEqual(view["status"], "error")
        self.assertTrue(view["canResumeRead"])

    async def test_resumed_read_waits_for_official_login_and_can_leave_waiting_when_expired(self):
        deadline = time.monotonic() + 30
        self.state(readRequested=True, requestedRankingMetric="gmv")
        self.assertFalse(store.advance_restored_read(self.folder, RUN, deadline))
        self.assertTrue(store.read(self.folder)["readRequested"])
        store.update(self.folder, RUN, {"waiting"}, "waiting", "核验通过", loginVerified=True)
        self.assertTrue(store.advance_restored_read(self.folder, RUN, deadline))
        state = store.read(self.folder)
        self.assertEqual((state["status"], state["requestedRankingMetric"]), ("checking", "gmv"))
        self.assertNotIn("readRequested", state)

        self.state(readRequested=True, requestedRankingMetric="gmv", loginExpired=True, message="官方登录已失效")
        self.assertFalse(store.advance_restored_read(self.folder, RUN, deadline))
        state = store.read(self.folder)
        self.assertNotIn("readRequested", state)
        self.assertEqual(state["message"], "官方登录已失效")


class RemoteBuyinBrowserTests(unittest.TestCase):
    def test_scoped_context_starts_with_only_the_credentials_for_that_workbench_login(self):
        from playwright.sync_api import sync_playwright
        from buyin_browser import launch_options
        from buyin_session import open_profile

        def close(context):
            browser = context.browser
            context.close()
            if browser and browser.is_connected():
                browser.close()

        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            if launch_options(pw.chromium) is None:
                self.skipTest("Requires installed Chromium")
            folder = Path(tmp)
            url = "https://buyin.jinritemai.com"
            legacy = open_profile(pw.chromium, folder, "owner", headless=True)
            legacy.add_cookies([{"name": "sessionid", "value": "legacy-fixture", "url": url}])
            legacy.close()

            first = open_profile(pw.chromium, folder, "owner", headless=True, workbench_session="first")
            self.assertEqual(first.cookies(), [])
            first.add_cookies([
                {"name": "sessionid", "value": "scoped-fixture", "url": url, "expires": time.time() + 3600},
                {"name": "sso_session", "value": "session-only-fixture", "url": "https://buyin-daren-sso.jinritemai.com"},
            ])
            saved = folder / "storage-state.json"
            first.storage_state(path=saved)
            close(first)

            reopened = open_profile(pw.chromium, folder, "owner", headless=True, workbench_session="first")
            try:
                self.assertIn("scoped-fixture", [item["value"] for item in reopened.cookies()])
            finally:
                close(reopened)

            restored = open_profile(pw.chromium, folder, "owner", headless=True, workbench_session="first", saved=saved)
            self.assertCountEqual([item["value"] for item in restored.cookies()], ["scoped-fixture", "session-only-fixture"])
            close(restored)
            subsequent = open_profile(pw.chromium, folder, "owner", headless=True, workbench_session="second")
            self.assertEqual(subsequent.cookies(), [])
            close(subsequent)

    def test_verified_creator_dashboard_is_retained_without_a_generic_creator_label(self):
        from playwright.sync_api import sync_playwright
        from buyin_browser import launch_options
        from buyin_setup_browser import CREATOR_HOME, open_start_page

        with sync_playwright() as pw:
            options = launch_options(pw.chromium)
            if options is None:
                self.skipTest("Requires installed Chromium")
            browser = pw.chromium.launch(headless=True, **options)
            page = browser.new_page()
            navigation = "".join(f"<a>{label}</a>" for label in ("首页", "经营", "选品", "创作", "营销"))
            dashboard = navigation + "<h1>经营数据</h1><span>结算有效成交金额 详情</span><span>结算有效成交订单量</span>"
            page.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8",
                       body=dashboard if route.request.url == CREATOR_HOME else "官方角色选择"))
            with patch("buyin_setup_browser.LANDING_WAIT_SECONDS", 0):
                self.assertFalse(open_start_page(page, True))
            self.assertEqual(page.url, CREATOR_HOME)
            browser.close()

    def test_saved_storage_keeps_official_sso_and_excludes_similar_domains(self):
        from buyin_setup_browser import buyin_storage, permitted

        official_host = "buyin-daren-sso.jinritemai.com"
        near_match = "preview." + official_host
        cookies = [
            {"name": "sessionid", "value": "fixture", "domain": "." + site}
            for site in (official_host, near_match, "buyin.jinritemai.com")
        ]
        origins = [{"origin": "https://" + site, "localStorage": [{"name": "auth", "value": "fixture"}]}
                   for site in (official_host, near_match)]
        selected = buyin_storage({"cookies": cookies, "origins": origins})
        self.assertEqual(selected, {"cookies": [cookies[0], cookies[2]], "origins": [origins[0]]})
        self.assertTrue(permitted("https://" + official_host + "/signin"))
        self.assertFalse(permitted("https://" + near_match + "/signin"))

    def test_a_visible_official_scan_invalidates_the_saved_login_without_dropping_the_read(self):
        from playwright.sync_api import sync_playwright
        from buyin_browser import launch_options
        from buyin_setup_browser import HOME, observe_login

        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
            options = launch_options(pw.chromium)
            if options is None:
                self.skipTest("Requires installed Chromium")
            browser = pw.chromium.launch(headless=True, **options)
            page = browser.new_page(viewport={"width": buyin_remote.WIDTH, "height": buyin_remote.HEIGHT})
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<p>fixture</p>"))
            page.goto(HOME)
            folder, session = Path(tmp), "workbench-fixture"
            state = {"runId": RUN, "actor": "owner", "workbenchSession": session, "taskId": "task", "sku": SKU,
                     "status": "waiting", "heartbeat": time.time(), "automaticRead": True, "readRequested": True}
            store.save(folder, state)
            self.assertTrue(store.save_login(folder, RUN, {"cookies": [], "origins": []}, waiting=True))
            store.update(folder, RUN, {"waiting"}, "waiting", "核验已保存的百应登录。", loginVerified=False)

            page.set_content("<button>达人</button><button>机构</button>")
            observe_login(page.context, folder, store.read(folder), replaying_saved=True)
            self.assertIsNotNone(store.login_file(folder, "owner", session))

            page.set_content("<h1>抖音扫码登录</h1>")
            observe_login(page.context, folder, store.read(folder), replaying_saved=True)
            self.assertIsNone(store.login_file(folder, "owner", session))
            current = store.read(folder)
            self.assertTrue(current["loginExpired"])
            self.assertTrue(current["readRequested"])
            browser.close()

    def test_only_a_recognizable_visible_qr_is_cropped(self):
        from playwright.sync_api import sync_playwright
        from buyin_browser import launch_options
        from buyin_setup_browser import HOME, scan_region

        with sync_playwright() as pw:
            options = launch_options(pw.chromium)
            if options is None:
                self.skipTest("Requires installed Chromium")
            browser = pw.chromium.launch(headless=True, **options)
            page = browser.new_page(viewport={"width": buyin_remote.WIDTH, "height": buyin_remote.HEIGHT})
            page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<p>fixture</p>"))
            page.goto(HOME)
            page.set_content('<div class="loginQRCode"><canvas width="180" height="180" '
                             'style="position:absolute;left:760px;top:180px"></canvas></div>')
            self.assertEqual(scan_region(page), (690, 120, 320, 340))
            page.set_content("<button>达人</button><button>机构</button><button>商家</button>")
            self.assertIsNone(scan_region(page))
            browser.close()