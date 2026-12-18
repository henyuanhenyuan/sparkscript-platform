"""The read entry resolves only the current task's unambiguous attached product."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
sys.path.insert(0, str(ROOT / "services/sources"))
sys.path.insert(0, str(ROOT / "parity"))
from app.core import buyin_setup as setup, buyin_setup_store as store
from app.core.research import store as research_store
from app.core.errors import ApiError
from app.core.auth import CurrentUser
from app.api import buyin_setup as routes
import buyin_native_worker as worker
from buyin_native_test import observation, SKU, PROMOTION

PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + SKU


def name_task():
    task = research_store.new_task("", "黛庄薄刃眉笔", "", 2, 10)
    card = {"url": PRODUCT, "productId": SKU, "title": "dezone黛庄薄刃眉笔防水持妆", "source": "video_anchor",
            "promotionId": PROMOTION, "matched": False}
    task["sourceReports"]["discovery"] = {"leads": [{"url": "https://www.douyin.com/video/123", "productCards": [card]}]}
    return task


class NameOnlyReadIdentity(unittest.IsolatedAsyncioTestCase):
    async def test_unique_matching_anchor_binds_the_real_product_without_renaming_the_task(self):
        from app.core import buyin_read
        task = name_task()
        with patch.object(research_store, "read", AsyncMock(return_value=task)), \
                patch.object(research_store, "save", AsyncMock(side_effect=lambda t: copy.deepcopy(t))), \
                patch("app.core.research.similarity.refresh_product_matches", AsyncMock()):
            self.assertEqual(await buyin_read.resolve_sku(task["id"]), SKU)
        self.assertEqual(task["productUrl"], PRODUCT)
        self.assertEqual(task["productName"], "黛庄薄刃眉笔")

    async def test_unknown_multiple_or_conflicting_anchors_do_not_bind_a_product(self):
        from app.core import buyin_read
        mutations = [
            lambda c: c.update(source="publisher_link"),
            lambda c: c.update(productId="999"),
            lambda c: c.update(title="其他品牌眉笔"),
            lambda c: c.update(url="https://example.test/?product_id=" + SKU),
        ]
        tasks = []
        for mutate in mutations:
            task = name_task(); mutate(task["sourceReports"]["discovery"]["leads"][0]["productCards"][0]); tasks.append(task)
        ambiguous = name_task()
        cards = ambiguous["sourceReports"]["discovery"]["leads"][0]["productCards"]
        cards.append({**cards[0], "url": PRODUCT.replace(SKU, "999"), "productId": "999"})
        tasks.append(ambiguous)
        for task in tasks:
            with self.subTest(task=task), patch.object(research_store, "read", AsyncMock(return_value=task)), \
                    patch.object(research_store, "save", AsyncMock()) as save:
                with self.assertRaises(ApiError): await buyin_read.resolve_sku(task["id"])
                self.assertEqual(task["productUrl"], "")
                save.assert_not_awaited()


class QueuedNativeRead(unittest.TestCase):
    def state(self):
        run_id = "a" * 32
        return {"runId": run_id, "browserId": run_id, "actor": "owner", "taskId": "task", "sku": SKU,
                "status": "waiting", "bridgeMode": "native", "heartbeat": store.time.time(), "message": "waiting",
                "verifiedPromotionId": PROMOTION,
                "nativeWindow": {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}}

    def test_read_request_remains_observable_until_the_controller_starts_capture(self):
        from app.core import buyin_read
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "directory", return_value=Path(tmp)):
            folder = Path(tmp); state = self.state(); store.save(folder, state)
            buyin_read.request("task", "owner", state["runId"], SKU)
            queued = store.read(folder)
            self.assertTrue(queued["readRequested"])
            self.assertEqual(store.observe_confirmation(folder, state["runId"], "task", "owner"), "checking")
            with self.assertRaises(ApiError): buyin_read.request("task", "another-owner", state["runId"], SKU)

    def test_queued_read_navigates_and_saves_the_board_in_one_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp); state = self.state(); state["readRequested"] = True; store.save(folder, state)
            def invoke(action, window, **kwargs):
                if action == "capture": return {"report": observation()}
                return {"window": window, "loginExpired": False}
            cycles = []
            def after_cycle(_):
                cycles.append(True)
                current = store.read(folder)
                if current["status"] == "ready" or len(cycles) == 3: raise StopIteration
            with patch.object(worker.native, "invoke", side_effect=invoke), \
                    patch.object(worker.time, "sleep", side_effect=after_cycle):
                with self.assertRaises(StopIteration): worker.run(state["browserId"], folder)
            actual = store.read(folder)
            self.assertEqual(actual["status"], "ready")
            self.assertFalse(actual.get("readRequested"))
            self.assertEqual(actual["rankingMetric"], "settlement")

    def test_failed_queued_read_stops_until_an_explicit_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp); state = self.state(); state["readRequested"] = True; store.save(folder, state)
            def after_cycle(_): raise StopIteration
            with patch.object(worker.native, "invoke", side_effect=ApiError(409, "原窗口不可用")), \
                    patch.object(worker.time, "sleep", side_effect=after_cycle):
                with self.assertRaises(StopIteration): worker.run(state["browserId"], folder)
            actual = store.read(folder)
            self.assertEqual(actual["status"], "waiting")
            self.assertFalse(actual.get("readRequested"))


class ReadEndpoint(unittest.IsolatedAsyncioTestCase):
    async def test_existing_mode_gmv_is_refused_without_opening_a_login_browser(self):
        app = FastAPI()
        app.include_router(routes.router, prefix="/api")
        actor = CurrentUser("owner", "owner@example.test", "操作者", ["root"], session_id="session")
        for guard in (routes.manager, routes.writer):
            app.dependency_overrides[guard.dependency] = lambda: actor

        @app.exception_handler(ApiError)
        async def error(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        task_id = "task"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup.settings, "buyin_browser_mode", "existing"), \
                patch.object(setup, "task_identity", AsyncMock(return_value=(SKU, "本期商品"))), \
                patch.object(routes.buyin_product_entry, "find_promotion", AsyncMock(return_value=None)), \
                patch.object(setup, "desktop", return_value=True), patch.object(setup, "_launch") as launch, \
                patch("app.core.buyin_native.find_existing") as find, \
                patch.object(routes.buyin_setup_resume, "start") as observer:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://research.test") as client:
                response = await client.post("/api/buyin/setup/read", json={"taskId": task_id, "rankingMetric": "gmv"},
                                             headers={"Origin": "http://research.test"})
            self.assertEqual(response.status_code, 409, response.text)
            self.assertIn("现有百应窗口模式只读取结算金额榜", response.json()["error"])
            launch.assert_not_called()
            find.assert_not_called()
            observer.assert_not_called()
            self.assertFalse((Path(tmp) / "setup.json").exists())

    async def test_explicit_read_resolves_the_current_product_and_queues_capture(self):
        app = FastAPI(); app.include_router(routes.router, prefix="/api")
        actor = CurrentUser("owner", "owner@example.test", "操作者", ["root"])
        for guard in (routes.manager, routes.writer):
            app.dependency_overrides[guard.dependency] = lambda: actor
        @app.exception_handler(ApiError)
        async def error(_, exc): return JSONResponse({"error": exc.message}, status_code=exc.status)
        from app.core import buyin_read, buyin_native
        task = name_task()
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup.settings, "buyin_browser_mode", "existing"), \
                patch.object(research_store, "read", AsyncMock(return_value=task)), \
                patch.object(research_store, "save", AsyncMock(side_effect=research_store.public)), \
                patch("app.core.research.similarity.refresh_product_matches", AsyncMock()), \
                patch.object(setup, "task_sku", AsyncMock(return_value=SKU)), \
                patch.object(routes.buyin_product_entry, "find_promotion", AsyncMock(return_value=PROMOTION)), \
                patch.object(setup, "desktop", return_value=True), patch.object(setup, "_launch"), \
                patch.object(buyin_native, "find_existing", return_value=window), \
                patch.object(routes.buyin_setup_resume, "start"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://research.test") as client:
                response = await client.post("/api/buyin/setup/read", json={"taskId": task["id"]}, headers={"Origin": "http://research.test"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["readPending"])
            queued = store.read(Path(tmp))
            self.assertEqual((queued["taskId"], queued["sku"]), (task["id"], SKU))
            self.assertTrue(queued["readRequested"])
            self.assertEqual(task["productUrl"], PRODUCT)

    async def test_read_without_a_known_promotion_searches_the_selection_square(self):
        app = FastAPI(); app.include_router(routes.router, prefix="/api")
        actor = CurrentUser("owner", "owner@example.test", "操作者", ["root"])
        for guard in (routes.manager, routes.writer):
            app.dependency_overrides[guard.dependency] = lambda: actor
        @app.exception_handler(ApiError)
        async def error(_, exc): return JSONResponse({"error": exc.message}, status_code=exc.status)
        run_id = "a" * 32
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        state = {"runId": run_id, "taskId": "task", "actor": "owner", "sku": SKU, "bridgeMode": "native",
                 "status": "waiting", "nativeWindow": window, "message": "waiting"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup.settings, "buyin_browser_mode", "existing"), \
                patch.object(routes.buyin_read, "resolve_sku", AsyncMock(return_value=SKU)), \
                patch.object(routes.buyin_product_entry, "find_promotion", AsyncMock(return_value=None)), \
                patch.object(routes.buyin_native, "promotion_from_window", return_value=None) as inspect, \
                patch.object(routes.buyin_setup, "task_identity", AsyncMock(return_value=(SKU, "本期商品"))), \
                patch.object(routes.buyin_native, "find_product",
                             return_value={"promotionId": PROMOTION}) as find, \
                patch.object(routes.buyin_setup, "operation", return_value={"runId": run_id}) as operation, \
                patch.object(routes.buyin_read, "request") as request, \
                patch.object(routes.buyin_setup_resume, "start") as observer, \
                patch.object(routes, "status", AsyncMock(return_value={"ok": True})):
            store.save(Path(tmp), state)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://research.test") as client:
                response = await client.post("/api/buyin/setup/read", json={"taskId": "task"},
                                             headers={"Origin": "http://research.test"})
            self.assertEqual(response.status_code, 200, response.text)
            inspect.assert_called_once_with(window)
            find.assert_called_once_with(window, SKU, "本期商品")
            self.assertEqual(operation.call_args.args, ("start", "task", "owner"))
            self.assertEqual(operation.call_args.kwargs["promotion_id"], PROMOTION)
            self.assertEqual(request.call_args.args, ("task", "owner", run_id, SKU))
            observer.assert_called_once()


class OfficialProductEntryEvidence(unittest.TestCase):
    def test_captured_rows_outrank_conflicting_discovery_anchor_ids(self):
        from app.core import buyin_product_entry as entry
        anchors = [(PROMOTION, PRODUCT), (SKU, PRODUCT)]
        rows = [{"sourceUrl": entry.promotion_page(PROMOTION), "productUrl": PRODUCT}]
        self.assertEqual(entry.captured_promotion_ids(SKU, rows), {PROMOTION})
        self.assertEqual(entry.promotion_ids(SKU, anchors, rows), {PROMOTION})
        self.assertEqual(entry.promotion_ids(SKU, anchors, []), {SKU, PROMOTION})

    def test_conflicting_anchor_ids_can_use_only_same_day_official_evidence_for_the_selected_sku(self):
        from app.core import buyin_product_entry as entry, buyin_native, buyin_snapshots
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "directory", return_value=Path(tmp)):
            folder = Path(tmp)
            binding = buyin_native.snapshot(observation(), SKU, PROMOTION)
            metadata = buyin_snapshots.publish_snapshot(folder, {"runId": "a" * 32, "taskId": "observed", "sku": SKU}, binding)
            self.assertEqual(entry.observed_promotion(SKU, {SKU, PROMOTION}), PROMOTION)
            self.assertIsNone(entry.observed_promotion("999", {SKU, PROMOTION}))
            self.assertIsNone(entry.observed_promotion(SKU, {SKU, "111"}))
            pointer = buyin_snapshots.task_folder(folder, "observed") / "current-settlement.json"
            stale = {**metadata, "observedOn": "2000-01-01"}
            store.put(pointer, json.dumps(stale))
            self.assertIsNone(entry.observed_promotion(SKU, {SKU, PROMOTION}))


if __name__ == "__main__": unittest.main()