"""Native-window reports retain original rows and never imply exported credentials."""
import copy
import base64
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
sys.path.insert(0, str(ROOT / "services/sources"))
from app.core import buyin_native as native, buyin_setup as setup, buyin_setup_store as store
from app.core.errors import ApiError
from app.core import buyin_snapshots
from app.core.research import sources as sources
import buyin_native_worker as worker

SKU, PROMOTION = "84711", "95712"


def observation():
    now = datetime.now(timezone(timedelta(hours=8)))
    url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=" + PROMOTION
    return {"productId": SKU, "promotionId": PROMOTION, "reportUrl": url, "rankingMetric": "settlement",
            "periodLabel": "近30天", "observedOn": now.date().isoformat(), "observedAt": now.isoformat(),
            "sortVerified": True, "sortField": "结算金额", "sortDirection": "desc", "page": 1,
            "rows": [{"settlementRank": i, "description": "完整原文 " + str(i), "title": "作品 " + str(i),
                      "author": "作者 " + str(i), "publishedAt": now.date().isoformat(),
                      "sourcePublishedDate": now.date().isoformat(), "settlementAmountText": "1万~2万",
                      "salesVolumeText": "100+", "url": None, "sourceUrl": url} for i in range(1, 11)]}


class NativeEvidence(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows PowerShell bridge")
    def test_product_scope_guard_runs_in_powershell_51_and_rejects_conflicting_ids(self):
        base = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting"
        cases = [
            (base + "?id=" + PROMOTION, True),
            (base + "?id=" + PROMOTION + "&universal_page_params_id=unused", True),
            (base + "?id=" + PROMOTION + "&product_id=" + SKU, True),
            (base + "?id=111", False), (base + "?id=" + PROMOTION + "&id=111", False),
            (base + "?id=" + PROMOTION + "&product_id=111", False),
            (base + "?id=" + PROMOTION + "#other", False),
            ("https://buyin.jinritemai.com/dashboard?id=" + PROMOTION, False),
        ]
        values = base64.b64encode(json.dumps(cases).encode()).decode()
        path = str(native.SCRIPT).replace("'", "''")
        command = ("$ErrorActionPreference='Stop'; $tokens=$null; $errors=$null; "
                   "$ast=[Management.Automation.Language.Parser]::ParseInput([IO.File]::ReadAllText('" + path + "',[Text.Encoding]::UTF8),[ref]$tokens,[ref]$errors); "
                   "if($errors.Count){throw 'Syntax error'}; "
                   "$fn=$ast.Find({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Test-ReportScope'},$true); "
                   ". ([scriptblock]::Create($fn.Extent.Text)); "
                   "$cases=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('" + values + "'))|ConvertFrom-Json; "
                   "foreach($case in $cases){$context=[pscustomobject]@{Uri=[uri]$case[0]}; "
                   "if((Test-ReportScope $context '" + PROMOTION + "' '" + SKU + "') -ne $case[1]){throw 'Wrong product scope'}}; "
                   "[Console]::Write('PASS')")
        result = subprocess.run([str(Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                                 "-NoProfile", "-NonInteractive", "-EncodedCommand", base64.b64encode(command.encode("utf-16-le")).decode()],
                                capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(result.stdout.decode(), "PASS")

    def test_official_rows_remain_settlement_bands_with_explicit_missing_work_links(self):
        report = native.snapshot(observation(), SKU, PROMOTION)
        self.assertEqual(report["mode"], "snapshot")
        self.assertEqual(report["evidenceType"], "official_report_rows")
        self.assertTrue(all(row["url"] is None and "gmv" not in row for row in report["rows"]))
        self.assertEqual(report["rows"][0]["settlementAmountText"], "1万~2万")

    def test_wrong_product_sort_truncated_text_and_duplicates_are_not_publishable(self):
        for change in (lambda r: r.update(productId="999"), lambda r: r.update(promotionId="999"),
                       lambda r: r.update(sortVerified=False), lambda r: r["rows"].pop(),
                       lambda r: r["rows"][0].update(description="不完整…"),
                       lambda r: r["rows"][1].update(author=r["rows"][0]["author"], description=r["rows"][0]["description"])):
            value = copy.deepcopy(observation()); change(value)
            with self.assertRaises(ApiError): native.snapshot(value, SKU, PROMOTION)

    def test_equal_captions_with_different_settlement_bands_are_distinct_official_rows(self):
        report = observation()
        for key in ("description","author","publishedAt","sourcePublishedDate"):
            report["rows"][1][key] = report["rows"][0][key]
        report["rows"][1].update(settlementAmountText="3万~4万", salesVolumeText="200+")
        self.assertEqual(len(native.snapshot(report, SKU, PROMOTION)["rows"]), 10)
        report["rows"][1].update(settlementAmountText=report["rows"][0]["settlementAmountText"],
                                 salesVolumeText=report["rows"][0]["salesVolumeText"])
        with self.assertRaises(ApiError): native.snapshot(report, SKU, PROMOTION)

    def test_equal_captions_are_distinct_works_only_when_both_public_work_urls_are_verified(self):
        report=observation()
        for key in ("description","author","publishedAt","sourcePublishedDate"):
            report["rows"][1][key]=report["rows"][0][key]
        for i in (0,1): report["rows"][i]["url"]="https://www.douyin.com/video/"+str(1234567890123456700+i)
        self.assertEqual(len(native.snapshot(report,SKU,PROMOTION)["rows"]),10)
        report["rows"][0]["url"]=None
        with self.assertRaises(ApiError): native.snapshot(report,SKU,PROMOTION)

    def test_existing_window_mode_never_launches_a_login_browser_if_no_window_is_found(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), \
                patch.object(setup.settings, "buyin_browser_mode", "existing", create=True), \
                patch.object(native, "find_existing", return_value=None), patch.object(setup, "_launch") as launch:
            with self.assertRaises(ApiError): setup.operation("start", "task", "owner", sku=SKU, promotion_id=PROMOTION)
            launch.assert_not_called()

    def test_existing_mode_refuses_automatic_gmv_instead_of_opening_a_login_browser(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), \
                patch.object(setup.settings, "buyin_browser_mode", "existing", create=True), \
                patch.object(setup, "browser_helper_available", return_value=True), \
                patch.object(native, "find_existing") as find, patch.object(setup, "_launch") as launch:
            with self.assertRaises(ApiError):
                setup.operation("start", "task", "owner", sku=SKU, promotion_id=PROMOTION, ranking_metric="gmv")
            find.assert_not_called()
            launch.assert_not_called()

    def test_promotion_from_url_accepts_only_the_official_product_page(self):
        base = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting"
        self.assertEqual(native.promotion_from_url(base + "?id=123"), "123")
        self.assertEqual(native.promotion_from_url(base + "?id=123&universal_page_params_id=x"), "123")
        for value in (base + "?id=abc", base + "?id=1&id=2", base + "#id=123",
                      base.replace("https://", "http://") + "?id=123",
                      base.replace("buyin.jinritemai.com", "example.test") + "?id=123",
                      "https://buyin.jinritemai.com/dashboard?id=123"):
            with self.subTest(value=value):
                self.assertIsNone(native.promotion_from_url(value))

    def test_find_existing_returns_the_official_window_when_login_is_not_yet_verified(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": False}
        with patch.object(native, "invoke", return_value={"ok": True, "window": window}):
            self.assertEqual(native.find_existing(), window)

    def test_find_product_accepts_only_the_exact_selection_square_result(self):
        window = {"handle": 123456, "pid": 1234,
                  "url": "https://buyin.jinritemai.com/dashboard/merch-picking-library", "loggedIn": True}
        with patch.object(native, "invoke",
                          return_value={"ok": True, "promotionId": PROMOTION, "window": window}) as invoke:
            self.assertEqual(native.find_product(window, SKU, "本期商品"),
                             {"promotionId": PROMOTION, "window": window})
        invoke.assert_called_once_with("find-product", window, sku=SKU, name="本期商品")
        with patch.object(native, "invoke") as invoke:
            for sku in ("", "abc", "12x", "0" * 40):
                with self.subTest(sku=sku), self.assertRaises(ApiError):
                    native.find_product(window, sku, "本期商品")
            invoke.assert_not_called()
        with patch.object(native, "invoke", return_value={"ok": True}):
            with self.assertRaises(ApiError):
                native.find_product(window, SKU, "本期商品")

    def test_existing_window_attaches_a_controller_without_replacing_the_browser(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), \
                patch.object(setup.settings, "buyin_browser_mode", "existing", create=True), \
                patch.object(native, "find_existing", return_value=window), patch.object(setup, "_launch") as launch:
            result = setup.operation("start", "task", "owner", sku=SKU, promotion_id=PROMOTION)
            state = store.read(Path(tmp))
            self.assertEqual(state["bridgeMode"], "native")
            self.assertEqual(state["nativeWindow"], window)
            self.assertTrue(result["existingWindow"])
            self.assertEqual(launch.call_count, 1)  # Hidden controller, never a browser launch.

    def test_existing_window_without_verified_login_still_attaches_controller(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": False}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), \
                patch.object(setup.settings, "buyin_browser_mode", "existing", create=True), \
                patch.object(native, "find_existing", return_value=window), patch.object(setup, "_launch") as launch:
            result = setup.operation("start", "task", "owner", sku=SKU, promotion_id=PROMOTION)
            state = store.read(Path(tmp))
            self.assertEqual(state["bridgeMode"], "native")
            self.assertEqual(state["nativeWindow"], window)
            self.assertEqual(result["status"], "opening")
            self.assertEqual(launch.call_count, 1)

    def test_switching_product_keeps_native_window_and_controller_mode(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), \
                patch.object(setup.settings, "buyin_browser_mode", "existing"), \
                patch.object(setup, "worker_alive", return_value=True), \
                patch.object(native, "find_existing") as find, patch.object(setup, "_launch") as launch:
            folder, browser = Path(tmp), "a" * 32
            store.save(folder, {"runId": "b" * 32, "browserId": browser, "protocol": 4, "bridgeMode": "native",
                               "nativeWindow": window, "actor": "owner", "taskId": "old", "sku": SKU,
                               "status": "ready", "loginVerified": True, "heartbeat": store.time.time(), "message": "ready"})
            setup.operation("start", "new", "owner", sku="12345", promotion_id="66666")
            state = store.read(folder)
            self.assertEqual((state["bridgeMode"], state["protocol"], state["nativeWindow"]), ("native", 4, window))
            self.assertEqual(state["browserId"], browser)
            find.assert_not_called()
            launch.assert_not_called()

    def test_inspect_on_another_tab_does_not_drop_the_connection(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp:
            folder, run_id = Path(tmp), "a" * 32
            state = {"runId": run_id, "browserId": run_id, "actor": "owner", "taskId": "task", "sku": SKU,
                     "status": "waiting", "heartbeat": store.time.time(), "message": "已连接你现有的百应窗口。",
                     "loginVerified": True, "nativeWindow": window}
            store.save(folder, state)
            def stop(_):
                current = store.read(folder)
                current["status"] = "cancelled"
                store.save(folder, current)
            with patch.object(native, "invoke", side_effect=ApiError(409, "another tab", {"nativeCode": "wrong_page"})), \
                    patch.object(worker.time, "sleep", side_effect=stop):
                worker.run(run_id, folder)
            after = store.read(folder)
            self.assertEqual(after["message"], "已连接你现有的百应窗口。")
            self.assertTrue(after["loginVerified"])
            self.assertNotIn("nativeFailure", after)

    def test_same_task_receives_a_new_manual_promotion_without_reconnecting(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), \
                patch.object(setup.settings, "buyin_browser_mode", "existing"), \
                patch.object(setup, "worker_alive", return_value=True), \
                patch.object(native, "find_existing") as find, patch.object(setup, "_launch") as launch:
            folder, browser = Path(tmp), "a" * 32
            store.save(folder, {"runId": "b" * 32, "browserId": browser, "protocol": 4, "bridgeMode": "native",
                               "nativeWindow": window, "actor": "owner", "taskId": "task", "sku": SKU,
                               "status": "waiting", "loginVerified": True, "heartbeat": store.time.time(),
                               "message": "waiting"})
            setup.operation("start", "task", "owner", sku=SKU, promotion_id=PROMOTION)
            state = store.read(folder)
            self.assertEqual((state["browserId"], state["initialPromotionId"], state["verifiedPromotionId"],
                              state["openPromotionId"]), (browser, PROMOTION, PROMOTION, PROMOTION))
            find.assert_not_called()
            launch.assert_not_called()

    def test_switching_back_and_forth_keeps_one_window_and_each_tasks_promotion(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), \
                patch.object(setup, "desktop", return_value=True), \
                patch.object(setup.settings, "buyin_browser_mode", "existing"), \
                patch.object(setup, "worker_alive", return_value=True), \
                patch.object(native, "find_existing") as find, patch.object(setup, "_launch") as launch:
            folder, browser = Path(tmp), "a" * 32
            store.save(folder, {"runId": "b" * 32, "browserId": browser, "protocol": 4, "bridgeMode": "native",
                               "nativeWindow": window, "actor": "owner", "taskId": "old", "sku": SKU,
                               "status": "ready", "loginVerified": True, "heartbeat": store.time.time(),
                               "message": "ready", "verifiedPromotionId": PROMOTION})
            setup.operation("start", "new", "owner", sku="12345", promotion_id="66666")
            switched = store.read(folder)
            self.assertEqual((switched["taskId"], switched["sku"], switched["verifiedPromotionId"]),
                             ("new", "12345", "66666"))
            self.assertEqual((switched["browserId"], switched["nativeWindow"]), (browser, window))
            setup.operation("start", "old", "owner", sku=SKU, promotion_id=PROMOTION)
            back = store.read(folder)
            self.assertEqual((back["taskId"], back["sku"], back["verifiedPromotionId"]),
                             ("old", SKU, PROMOTION))
            self.assertEqual((back["browserId"], back["nativeWindow"]), (browser, window))
            find.assert_not_called()
            launch.assert_not_called()

    def test_rejected_snapshot_returns_to_waiting_without_repeated_captures(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp:
            folder, run_id = Path(tmp), "a" * 32
            store.save(folder, {"runId": run_id, "browserId": run_id, "actor": "owner", "taskId": "task",
                               "sku": SKU, "status": "checking", "heartbeat": store.time.time(),
                               "message": "checking", "verifiedPromotionId": PROMOTION, "nativeWindow": window})
            statuses = []
            def stop_after_attempt(_):
                state = store.read(folder)
                statuses.append(state["status"])
                state["status"] = "cancelled"
                store.save(folder, state)
            with patch.object(native, "invoke", return_value={"report": observation()}) as capture, \
                    patch.object(store, "publish", return_value=False), patch.object(worker.time, "sleep", side_effect=stop_after_attempt):
                worker.run(run_id, folder)
            self.assertEqual(statuses, ["waiting"])
            self.assertEqual(capture.call_count, 1)

    def test_existing_mode_replaces_old_owned_private_controllers(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        for protocol in (2, 3):
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory() as tmp, \
                    patch.dict(os.environ, {"BUYIN_AUTH_DIR": tmp}), patch.object(setup, "desktop", return_value=True), \
                    patch.object(setup.settings, "buyin_browser_mode", "existing"), \
                    patch.object(setup, "worker_alive", return_value=True), \
                    patch.object(native, "find_existing", return_value=window), patch.object(setup, "_launch") as launch:
                folder, old = Path(tmp), "a" * 32
                store.save(folder, {"runId": old, "browserId": old, "protocol": protocol, "actor": "owner",
                                   "taskId": "task", "sku": SKU, "status": "waiting", "loginVerified": True,
                                   "heartbeat": store.time.time(), "message": "old private window"})
                result = setup.operation("start", "task", "owner", sku=SKU, promotion_id=PROMOTION)
                self.assertTrue(result["existingWindow"])
                self.assertEqual(store.read(folder)["nativeWindow"], window)
                self.assertNotEqual(result["runId"], old)
                launch.assert_called_once()

    def test_superseded_controller_cannot_mark_new_owners_window_as_logged_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            current = {"runId": "b" * 32, "browserId": "b" * 32, "actor": "other-owner", "taskId": "new-task",
                       "status": "opening", "heartbeat": store.time.time(), "message": "opening",
                       "nativeWindow": {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard"}}
            store.save(folder, current)
            with patch.object(native, "invoke") as invoke:
                worker.run("a" * 32, folder)
            self.assertEqual(store.read(folder), current)
            invoke.assert_not_called()

    def test_failed_navigation_waits_for_an_explicit_retry(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp:
            folder, run_id = Path(tmp), "a" * 32
            store.save(folder, {"runId": run_id, "browserId": run_id, "actor": "owner", "taskId": "task", "sku": SKU,
                               "status": "waiting", "heartbeat": store.time.time(), "message": "waiting",
                               "openPromotionId": PROMOTION, "verifiedPromotionId": PROMOTION, "nativeWindow": window})
            cycles = []
            def stop_after_two_cycles(_):
                cycles.append(True)
                if len(cycles) == 2:
                    state = store.read(folder); state["status"] = "cancelled"; store.save(folder, state)
            with patch.object(native, "invoke", side_effect=ApiError(409, "focus changed")) as invoke, \
                    patch.object(worker.time, "sleep", side_effect=stop_after_two_cycles):
                worker.run(run_id, folder)
            self.assertEqual(invoke.call_count, 1)
            self.assertFalse(store.read(folder).get("openPromotionId"))

    def test_explicit_native_login_failure_immediately_overrides_cached_login(self):
        window = {"handle": 123456, "pid": 1234, "url": "https://buyin.jinritemai.com/dashboard", "loggedIn": True}
        with tempfile.TemporaryDirectory() as tmp:
            folder, run_id = Path(tmp), "a" * 32
            store.save(folder, {"runId": run_id, "browserId": run_id, "actor": "owner", "taskId": "task", "sku": SKU,
                               "status": "checking", "heartbeat": store.time.time(), "message": "checking",
                               "verifiedPromotionId": PROMOTION, "nativeWindow": window, "loginVerified": True})
            def stop(_):
                state = store.read(folder); state["status"] = "cancelled"; store.save(folder, state)
            with patch.object(native, "invoke", side_effect=ApiError(409, "expired", {"nativeCode": "login_expired"})), \
                    patch.object(worker.time, "sleep", side_effect=stop):
                worker.run(run_id, folder)
            state = store.read(folder)
            self.assertFalse(state["loginVerified"])
            self.assertTrue(state["loginExpired"])


class ExistingWindowSource(unittest.IsolatedAsyncioTestCase):
    async def test_cancelled_or_stopped_window_is_not_reported_as_connected(self):
        task = {"id": "task", "productUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + SKU}
        for status, alive, expected in (("waiting", True, True), ("cancelled", True, False), ("waiting", False, False)):
            with self.subTest(status=status, alive=alive), \
                    patch.object(sources.settings, "buyin_browser_mode", "existing"), \
                    patch.object(sources, "get_connection", AsyncMock(return_value=None)), \
                    patch.object(buyin_snapshots, "pending_snapshot", return_value=None), \
                    patch.object(store, "get", return_value={"bridgeMode": "native", "taskId": "task", "sku": SKU,
                                                           "status": status, "loginVerified": True}), \
                    patch.object(setup, "worker_alive", return_value=alive), \
                    patch.object(sources, "browser_status", AsyncMock()) as replay:
                result = await sources.buyin_status(task)
                self.assertEqual(result["authenticated"], expected)
                self.assertFalse(result["ready"])
                replay.assert_not_awaited()

    async def test_missing_native_snapshot_does_not_fall_back_to_cloned_session(self):
        task = {"id": "task", "productUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + SKU,
                "productName": "商品", "category": "美妆", "candidateCount": 2, "sampleSize": 10,
                "windowStart": "2026-01-01", "windowEnd": "2026-01-31", "query": "商品"}
        with patch.object(sources.settings, "buyin_browser_mode", "existing"), \
                patch.object(sources, "get_connection", AsyncMock(return_value=None)), \
                patch.object(buyin_snapshots, "pending_snapshot", return_value=None), \
                patch.object(sources, "browser_status", AsyncMock(return_value={"ready": True})) as replay:
            with self.assertRaises(sources.BuyinSourceUnavailable):
                await sources.collect(task, "buyin")
            replay.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()