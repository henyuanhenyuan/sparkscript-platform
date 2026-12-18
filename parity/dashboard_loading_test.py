"""Run against a built web directory with DASHBOARD_BROWSER_TEST=1 and optional DASHBOARD_DIST."""
import asyncio
import json
import os
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
from threading import Thread
import unittest
from urllib.parse import parse_qs, urlsplit


class StaticFiles(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


@unittest.skipUnless(os.getenv("DASHBOARD_BROWSER_TEST") == "1", "requires built web and Playwright browser")
class ResearchBrowserCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright

        dist = Path(os.getenv("DASHBOARD_DIST", "apps/web/dist")).resolve()
        self.assertTrue((dist / "index.html").is_file(), dist)
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(StaticFiles, directory=str(dist)))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.origin = "http://127.0.0.1:" + str(server.server_port)
        browser_api = await async_playwright().start()
        self.addAsyncCleanup(browser_api.stop)
        options = {"channel": "msedge"} if os.name == "nt" else {}
        browser = await browser_api.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.page.set_default_timeout(5000)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        async def local_only(route):
            url = route.request.url
            if url.startswith(self.origin + "/") and not url.startswith(self.origin + "/api/"):
                await route.continue_()
            else:
                await route.abort()
        await self.page.route("**/*", local_only)
        await self.page.route(re.compile(rf"^{re.escape(self.origin)}/research(?:/[^/?]+)?(?:\?.*)?$"),
                              lambda r: r.fulfill(path=dist / "index.html"))
        await self.page.route("**/api/session", lambda r: r.fulfill(json={
            "authenticated": True, "roles": self.roles, "name": "测试", "permissions": self.permissions}))

    roles = ["employee"]
    permissions = ["task.read", "task.write"]


class DashboardLoadingTests(ResearchBrowserCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.report = {"days": 30, "totals": {"tasks": 3}, "formats": {"真人口播": 5}, "stages": {},
                       "trend": [{"date": "2026-12-02", "tasks": 3, "scripts": 0}], "recent": [],
                       "from": "2026-11-03", "to": "2026-12-02"}
        await self.page.route("**/api/research", lambda r: r.fulfill(json={"tasks": []}))
        await self.page.route("**/api/research/standard-scripts", lambda r: r.fulfill(json={"scripts": []}))
        await self.page.route("**/api/research-dashboard?*", lambda r: r.fulfill(json=self.report))

    async def test_chart_assets_missing_do_not_remove_the_dashboard_and_reload_recovers(self):
        pattern = "**/assets/*Chart-*.js"
        await self.page.route(pattern, lambda r: r.fulfill(status=404, body=""))
        await self.page.goto(self.origin)
        await self.page.get_by_role("heading", name="研究与脚本趋势").scroll_into_view_if_needed()
        await self.page.get_by_text("图表暂时无法显示", exact=False).first.wait_for()
        self.assertTrue(await self.page.get_by_role("heading", name="研究总览").is_visible())
        self.assertTrue(await self.page.get_by_role("heading", name="最近研究").is_visible())
        await self.page.get_by_text("按日查看数据").click()
        await self.page.get_by_role("cell", name="2026-12-02").wait_for()
        await self.page.get_by_text("5 条", exact=True).wait_for()
        await self.page.unroute(pattern)
        await self.page.get_by_role("button", name="重新加载页面").first.click()
        await self.page.get_by_role("heading", name="研究与脚本趋势").scroll_into_view_if_needed()
        await self.page.get_by_role("img", name="新建研究与入库脚本每日数量，可展开下方数据表。").wait_for()
        await self.page.get_by_role("img", name=re.compile("^真人口播 5 条")).wait_for()
        self.assertEqual(self.errors, [])

    async def test_dashboard_charts_stay_within_the_browser_script_budget(self):
        await self.page.goto(self.origin)
        await self.page.get_by_role("heading", name="研究与脚本趋势").scroll_into_view_if_needed()
        await self.page.get_by_role("img", name="新建研究与入库脚本每日数量，可展开下方数据表。").wait_for()
        await self.page.get_by_role("img", name=re.compile("^真人口播 5 条")).wait_for()
        script_bytes = await self.page.evaluate("""performance.getEntriesByType('resource')
            .filter(resource => new URL(resource.name).pathname.endsWith('.js'))
            .reduce((bytes, resource) => bytes + resource.decodedBodySize, 0)""")
        self.assertGreater(script_bytes, 0)
        self.assertLess(script_bytes, 320_000)
        self.assertEqual(self.errors, [])

    async def test_dashboard_fits_the_visible_viewport_after_pinch_zoom(self):
        task = research_task(step="benchmarks", searchQueries=["轻薄 防晒衣", "防晒衣"])
        await self.page.route("**/api/research", lambda r: r.fulfill(json={"tasks": [task]}))
        await self.page.route("**/api/research/fixture?view=compact", lambda r: r.fulfill(json=task))
        await self.page.set_viewport_size({"width": 2548, "height": 1404})
        await self.page.goto(self.origin)
        await self.page.get_by_role("heading", name="本轮对标搜索词").wait_for()
        await self.page.get_by_role("heading", name="视频形式分布").wait_for()

        browser = await self.page.context.new_cdp_session(self.page)
        panels = [".page-heading .actions", ".metrics-band article:last-child",
                  ".dashboard-materials select", ".material-columns > :last-child",
                  ".dash-pair > section:last-child"]
        for scale in (1.5, 3.5, 1):
            with self.subTest(scale=scale):
                await browser.send("Emulation.setPageScaleFactor", {"pageScaleFactor": scale})
                await self.page.wait_for_function("""({scale, panels}) => {
                    const viewport = window.visualViewport;
                    if (Math.abs(viewport.scale - scale) > 0.01) return false;
                    return panels.every(selector => {
                        const rect = document.querySelector(selector).getBoundingClientRect();
                        return rect.width > 0 && rect.left >= viewport.offsetLeft - 1 &&
                            rect.right <= viewport.offsetLeft + viewport.width + 1;
                    });
                }""", arg={"scale": scale, "panels": panels}, timeout=2000)
        self.assertEqual(self.errors, [])

    async def test_dashboard_charts_update_after_period_and_viewport_changes(self):
        await self.page.route("**/api/research-dashboard?days=7", lambda route: route.fulfill(json={
            **self.report, "days": 7, "formats": {"竖屏电子音": 2}, "from": "2026-11-26",
            "trend": [{"date": "2026-12-01", "tasks": 0, "scripts": 0},
                      {"date": "2026-12-02", "tasks": 3, "scripts": 1}],
        }))
        await self.page.goto(self.origin)
        await self.page.get_by_role("heading", name="研究与脚本趋势").scroll_into_view_if_needed()
        await self.page.get_by_role("img", name=re.compile("^真人口播 5 条")).wait_for()
        await self.page.get_by_label("看板统计范围").select_option("7")
        await self.page.get_by_text("2026-11-26 — 2026-12-02 · 上海时间").wait_for()

        await self.page.set_viewport_size({"width": 390, "height": 844})
        trend = self.page.get_by_role("img", name="新建研究与入库脚本每日数量，可展开下方数据表。")
        await trend.scroll_into_view_if_needed()
        width = (await trend.bounding_box())["width"]
        await trend.hover(position={"x": width - 25, "y": 65})
        value = trend.locator(".trend-tooltip")
        await value.wait_for()
        self.assertEqual((await value.inner_text()).split(), ["12-02", "新建研究", "3", "入库脚本", "1"])
        await self.page.get_by_text("按日查看数据").click()
        await value.wait_for(state="hidden")
        await self.page.get_by_role("cell", name="2026-12-02").wait_for()

        await self.page.get_by_role("heading", name="视频形式分布").scroll_into_view_if_needed()
        formats = self.page.get_by_role("img", name="真人口播 0 条，横屏电子音 0 条，竖屏电子音 2 条，竖屏极短视频 0 条")
        await formats.wait_for()
        self.assertEqual(await formats.locator(".format-bar span").all_inner_texts(), ["0", "0", "2", "0"])
        self.assertEqual(self.errors, [])

    async def test_research_reads_begin_while_their_route_assets_are_loading(self):
        task = research_task()
        await self.page.route("**/api/research/fixture/runs/active", lambda r: r.fulfill(json={"run": None}))
        for path, chunk, endpoint, response, heading in (
            ("/research", "ResearchHome", "**/api/research", {"tasks": [task]}, "商品研究"),
            ("/research/fixture?stage=discovery", "Research", "**/api/research/fixture?view=compact",
             task, task["productName"]),
        ):
            with self.subTest(path=path):
                requested, received, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
                count = 0

                async def hold_asset(route):
                    requested.set()
                    await release.wait()
                    await route.continue_()

                async def handle_read(route):
                    nonlocal count
                    count += 1
                    received.set()
                    await route.fulfill(json=response)

                asset = f"**/assets/{chunk}-*.js"
                await self.page.route(asset, hold_asset)
                await self.page.route(endpoint, handle_read)
                try:
                    await self.page.goto(self.origin + path, wait_until="commit")
                    await asyncio.wait_for(requested.wait(), 5)
                    await asyncio.wait_for(received.wait(), 5)
                finally:
                    release.set()
                    await self.page.unroute(asset, hold_asset)
                    await self.page.unroute(endpoint, handle_read)
                await self.page.get_by_role("heading", name=heading, exact=True).wait_for()
                self.assertEqual(count, 1)
        self.assertEqual(self.errors, [])

    async def test_dashboard_library_and_admin_reads_overlap_their_page_assets(self):
        dist = Path(os.getenv("DASHBOARD_DIST", "apps/web/dist")).resolve()
        await self.page.route("**/api/session", lambda r: r.fulfill(json={
            "authenticated": True, "roles": ["root"], "name": "测试", "permissions": ["*"]}))
        for path, chunk, endpoint, response, ready in (
            ("/", "Dashboard", "**/api/research-dashboard?days=30", self.report, "最近研究"),
            ("/knowledge/scripts", "Libraries", "**/api/scripts?view=compact", {"scripts": []}, "暂无资料"),
            ("/settings/accounts", "accounts", "**/api/users", {"users": []}, "团队成员"),
            ("/settings/integrations/http", "HttpConnections", "**/api/integrations",
             {"connections": []}, "尚未登记接口"),
        ):
            with self.subTest(path=path):
                requested, received, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
                count = 0

                async def hold_asset(route):
                    requested.set()
                    await release.wait()
                    await route.continue_()

                async def handle_read(route):
                    nonlocal count
                    count += 1
                    received.set()
                    await route.fulfill(json=response)

                await self.page.route(self.origin + path, lambda r: r.fulfill(path=dist / "index.html"))
                asset = f"**/assets/{chunk}-*.js"
                await self.page.route(asset, hold_asset)
                await self.page.route(endpoint, handle_read)
                try:
                    await self.page.goto(self.origin + path, wait_until="commit")
                    await asyncio.wait_for(requested.wait(), 2)
                    await asyncio.wait_for(received.wait(), 2)
                finally:
                    release.set()
                    await self.page.unroute(asset, hold_asset)
                    await self.page.unroute(endpoint, handle_read)
                await self.page.get_by_text(ready, exact=False).first.wait_for()
                self.assertEqual(count, 1)
        self.assertEqual(self.errors, [])

    async def test_changing_library_status_and_leaving_accounts_cancel_the_previous_reads(self):
        dist = Path(os.getenv("DASHBOARD_DIST", "apps/web/dist")).resolve()
        await self.page.route(self.origin + "/knowledge/memory", lambda r: r.fulfill(path=dist / "index.html"))
        await self.page.route("**/api/session", lambda r: r.fulfill(json={
            "authenticated": True, "roles": ["root"], "name": "测试", "permissions": ["*"]}))
        library_started, accounts_started = asyncio.Event(), asyncio.Event()

        async def hold_library(route):
            library_started.set()

        async def hold_accounts(route):
            accounts_started.set()

        await self.page.route("**/api/memories?status=active", hold_library)
        await self.page.route("**/api/memories?status=archived", lambda r: r.fulfill(json={"memories": []}))
        await self.page.route("**/api/users", hold_accounts)
        await self.page.add_init_script("""const originalFetch = window.fetch;
            window.cancelledReads = [];
            window.fetch = function (input, options) {
                if (input === '/api/memories?status=active' || input === '/api/users') {
                    options?.signal?.addEventListener('abort', () => window.cancelledReads.push(input));
                }
                return originalFetch.apply(this, arguments);
            };""")
        await self.page.goto(self.origin + "/knowledge/memory")
        await asyncio.wait_for(library_started.wait(), 5)
        await self.page.get_by_label("归档状态").select_option("archived")
        await self.page.get_by_text("暂无资料", exact=True).wait_for()
        await self.page.get_by_role("link", name="账号管理", exact=True).click()
        await asyncio.wait_for(accounts_started.wait(), 5)
        await self.page.get_by_role("link", name="团队记忆", exact=True).click()
        await self.page.wait_for_function("window.cancelledReads.includes('/api/users')")
        self.assertEqual(await self.page.evaluate("window.cancelledReads"),
                         ["/api/memories?status=active", "/api/users"])
        self.assertEqual(self.errors, [])

    async def test_timeout_keeps_materials_interactive_and_retry_recovers(self):
        started = asyncio.Event()
        async def slow(route):
            started.set()  # Keep this intercepted read outstanding until the client deadline.
        pattern = "**/api/research-dashboard?*"
        await self.page.route(pattern, slow)
        await self.page.clock.install()
        await self.page.goto(self.origin)
        await asyncio.wait_for(started.wait(), 5)
        await self.page.get_by_text("还没有商品研究。", exact=False).wait_for()
        await self.page.clock.fast_forward(13_000)
        await self.page.get_by_text("读取超时，请重试。").wait_for()
        await self.page.unroute(pattern, slow)
        await self.page.get_by_role("button", name="重试").click()
        await self.page.get_by_role("heading", name="最近研究").wait_for()
        self.assertEqual(self.errors, [])

    async def test_switching_period_aborts_stale_read_and_bad_json_is_retryable(self):
        seen = asyncio.Event()
        async def periods(route):
            day = parse_qs(urlsplit(route.request.url).query)["days"][0]
            if day == "30":
                seen.set()
                return
            if day == "90":
                await route.fulfill(content_type="text/html", body="<html>unavailable</html>")
                return
            await route.fulfill(json={**self.report, "days": 7, "from": "2026-11-26"})
        await self.page.route("**/api/research-dashboard?*", periods)
        await self.page.add_init_script("""const originalFetch = window.fetch;
          window.fetch = function(input, options) {
            if (String(input).includes('research-dashboard?days=30')) {
              options.signal?.addEventListener('abort', () => window.abortedOldPeriod = true);
            }
            return originalFetch.apply(this, arguments);
          }""")
        await self.page.goto(self.origin)
        await asyncio.wait_for(seen.wait(), 5)
        period = self.page.get_by_label("看板统计范围")
        await period.select_option("90")
        await self.page.get_by_text("服务返回的数据无法读取，请重试。").wait_for()
        self.assertTrue(await self.page.evaluate("Boolean(window.abortedOldPeriod)"))
        await period.select_option("7")
        await self.page.get_by_text("2026-11-26 — 2026-12-02 · 上海时间").wait_for()
        self.assertEqual(self.errors, [])

    async def test_failed_period_refresh_keeps_last_successful_metrics(self):
        await self.page.route("**/api/research-dashboard?days=7",
                              lambda r: r.fulfill(status=503, json={"error":"统计暂时不可用"}))
        await self.page.goto(self.origin)
        await self.page.get_by_role("region", name="研究指标").wait_for()
        await self.page.get_by_label("看板统计范围").select_option("7")
        await self.page.get_by_role("alert").filter(has_text="统计暂时不可用").wait_for()
        self.assertTrue(await self.page.get_by_role("region", name="研究指标").is_visible())
        self.assertTrue(await self.page.get_by_text("当前显示近 30 天的数据。").is_visible())

    async def test_selecting_research_reads_its_receipts(self):
        first = research_task()
        mask = research_task(id="mask", productName="试用面膜", category="面膜", step="benchmarks",
                             points=[{"label": "贴合"}], query="贴合 面膜", searchQueries=["贴合 面膜"],
                             sourceReports={"benchmarks": {"searchCount": 1}})
        self.report["recent"] = [first]
        await self.page.route("**/api/research", lambda r: r.fulfill(json={"tasks": [first, mask]}))
        for task in (first, mask):
            async def detail(route, *, saved=task):
                await route.fulfill(json=saved)
            await self.page.route(f"**/api/research/{task['id']}?view=compact", detail)

        await self.page.route("**/api/research/mask/source-report/benchmarks", lambda r: r.fulfill(json={"searches": [
            {"query": "实际检索词", "platform": "抖音", "observedOn": "2026-12-02", "candidates": 2,
             "searchUrl": "https://video.example.test/search"}]}))
        await self.page.route("**/api/research/fixture/runs/active", lambda r: r.fulfill(json={"run": None}))

        await self.page.goto(self.origin)
        materials = self.page.locator(".dashboard-materials")
        await materials.get_by_role("link", name="查看商品采样").wait_for()
        await materials.get_by_label("选择研究任务").select_option("mask")
        await materials.get_by_text("贴合 面膜", exact=True).wait_for()
        await materials.get_by_text("查看已执行搜索的 1 条回执").click()
        self.assertEqual(await materials.get_by_role("link", name="实际检索词").get_attribute("href"),
                         "https://video.example.test/search")
        self.assertEqual(await materials.get_by_text("可参考的标准成稿").count(), 0)
        self.assertEqual(await materials.get_by_text("全部标准成稿", exact=False).count(), 0)
        await self.page.get_by_role("link", name="继续处理").click()
        await self.page.get_by_role("heading", name=first["productName"], exact=True).wait_for()
        await self.page.get_by_role("link", name="研究记录", exact=True).click()
        await self.page.get_by_role("heading", name="商品研究", exact=True).wait_for()
        self.assertEqual(self.errors, [])


def research_task(**changes):
    return {"id": "fixture", "revision": 1, "productName": "测试防晒衣", "category": "服饰",
            "productUrl": "https://product.example.test/sku", "candidateCount": 2, "sampleSize": 4,
            "createdAt": "2026-12-01T00:00:00Z", "updatedAt": "2026-12-01T00:00:00Z",
            "step": "discovery", "discovery": {"total": 0, "counts": {}, "highLikes": 0, "sample": [], "ready": False},
            "buyin": [], "settlement": [], "points": [], "benchmarks": [], "query": "", "acceptedIds": [],
            "reviewed": False, "sourceReports": {}, **changes}


class ResearchNavigationTests(ResearchBrowserCase):
    permissions = ["task.read", "task.write", "task.delete", "task.judge", "script.create"]

    async def test_stale_delete_refreshes_list_and_accepts_a_new_confirmation(self):
        self.roles = ["root"]
        task = research_task()
        deleted = False
        revisions = []

        async def remove(route):
            nonlocal deleted
            revision = parse_qs(urlsplit(route.request.url).query)["revision"][0]
            revisions.append(revision)
            if revision != "2":
                task.update(revision=2)
                await route.fulfill(status=409, json={"error": "研究记录已更新，请重新选择后再删除。"})
                return
            deleted = True
            await route.fulfill(json={"deleted": task["id"]})

        await self.page.route("**/api/research", lambda r: r.fulfill(json={"tasks": [] if deleted else [task]}))
        await self.page.route("**/api/research/fixture?revision=*", remove)
        await self.page.goto(self.origin + "/research")
        search = self.page.get_by_label("搜索研究记录")
        await search.fill("不存在")
        await self.page.get_by_text("没有匹配的研究").wait_for()
        await search.fill("服饰")
        select = self.page.get_by_role("button", name="删除研究记录 测试防晒衣")
        dialog = self.page.get_by_role("dialog")
        await select.click()
        await dialog.get_by_role("button", name="取消").click()
        self.assertEqual(revisions, [])

        await select.click()
        await dialog.get_by_role("button", name="确认删除").click()
        await self.page.get_by_role("alert").get_by_text("研究记录已更新", exact=False).wait_for()
        await dialog.wait_for(state="hidden")
        await select.click()
        await dialog.get_by_role("button", name="确认删除").click()
        await self.page.get_by_role("status").get_by_text("已删除研究记录。", exact=True).wait_for()
        self.assertEqual(revisions, ["1", "2"])
        self.assertEqual(self.errors, [])

    async def test_completed_history_reconciles_an_older_research_read(self):
        older = research_task()
        saved = {**older, "revision": 2, "step": "buyin",
                 "sourceReports": {"discovery": {"searchSucceeded": True, "sourceUrl": older["productUrl"]}}}
        reads = 0
        task_read = asyncio.Event()

        async def detail(route):
            nonlocal reads
            reads += 1
            await route.fulfill(json=older if reads == 1 else saved)
            task_read.set()

        run = {"id": "completed-run", "taskId": older["id"], "action": "discovery", "status": "completed"}

        async def active(route):
            await asyncio.wait_for(task_read.wait(), 5)
            await route.fulfill(json={"run": None, "recent": run})

        await self.page.route("**/api/research/fixture?view=compact", detail)
        await self.page.route("**/api/research/fixture/runs/active", active)
        await self.page.route("**/api/research/fixture/runs/completed-run/events", lambda r: r.fulfill(
            content_type="text/event-stream",
            body='id: 1\nevent: completed\ndata: {"revision":2,"step":"buyin","message":"本次执行已完成。"}\n\n'))
        await self.page.goto(self.origin + "/research/fixture?stage=discovery")
        await self.page.get_by_text("上次运行记录 · 近三个月同商品挂车视频采样", exact=True).click()
        await self.page.get_by_role("region", name="实时运行状态").get_by_role("status").get_by_text("本次执行已完成。").wait_for()
        progress = self.page.get_by_role("region", name="任务连续执行")
        await progress.get_by_role("heading", name="第 2 步 · 巨量百应商品视频 GMV 前十").wait_for()
        self.assertEqual(reads, 2)
        self.assertTrue(await self.page.get_by_role("heading", name="近三个月同商品挂车视频采样", exact=True).is_visible())
        self.assertEqual(self.errors, [])

    async def test_create_retains_task_on_start_error_and_can_continue_edit_and_visit_every_stage(self):
        task = research_task()
        submitted = []
        launches = []

        async def intake(route):
            if route.request.method == "POST":
                submitted.append(route.request.post_data_json)
                task.update(submitted[-1])
                await route.fulfill(status=201, json=task)
            else:
                await route.fulfill(json={"tasks": []})

        async def detail(route):
            if route.request.method == "PATCH":
                self.assertEqual(route.request.post_data_json["revision"], 2)
                task.update(route.request.post_data_json, revision=3)
            await route.fulfill(json=task)

        async def launch(route):
            launches.append(route.request.post_data_json)
            if len(launches) == 1:
                await route.fulfill(status=503, json={"error": "暂时无法启动任务。"})
                return
            await route.fulfill(status=202, json={"run": {
                "id": "started", "taskId": task["id"], "action": "continue", "status": "queued"}})

        async def events(route):
            task["revision"] = 2
            await route.fulfill(content_type="text/event-stream", body=(
                'id: 1\nevent: progress\ndata: {"workflowStage":"discovery","stage":"source.received","count":1}\n\n'
                'id: 2\nevent: completed\ndata: {"revision":2,"workflowStatus":"waiting","message":"已保存执行结果。"}\n\n'))

        await self.page.route("**/api/research", intake)
        await self.page.route("**/api/research/fixture?view=compact", detail)
        await self.page.route("**/api/research/fixture", detail)
        await self.page.route("**/api/research/fixture/runs/active", lambda r: r.fulfill(json={"run": None}))
        await self.page.route("**/api/research/fixture/runs", launch)
        await self.page.route("**/api/research/fixture/runs/started/events", events)
        await self.page.route("**/api/research/standard-scripts", lambda r: r.fulfill(json={"scripts": []}))

        await self.page.goto(self.origin + "/research")
        await self.page.get_by_label("商品链接（选填）", exact=True).fill(task["productUrl"])
        await self.page.get_by_text("设置品类、样本与对标数量").click()
        await self.page.get_by_label("商品名称", exact=True).fill(task["productName"])
        await self.page.get_by_label("商品品类（选填）").fill("服饰")
        await self.page.get_by_label("均衡样本目标（偶数）").fill("8")
        await self.page.get_by_label("对标候选数").fill("5")
        await self.page.get_by_role("button", name="创建并开始研究").click()
        await self.page.get_by_text("研究已创建，启动连续执行时遇到问题：暂时无法启动任务。", exact=True).wait_for()
        self.assertRegex(submitted[0].pop("requestId"), r"^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$")
        self.assertEqual(submitted, [{"productUrl": task["productUrl"], "productName": "测试防晒衣",
                                      "category": "服饰", "sampleSize": 8, "candidateCount": 5}])
        await self.page.get_by_role("button", name="继续本任务").click()
        await self.page.get_by_role("region", name="实时运行状态").get_by_role("status").get_by_text(
            "已保存执行结果。", exact=True).wait_for()
        self.assertEqual(launches, [{"action": "continue", "revision": 1}] * 2)

        await self.page.get_by_role("button", name="编辑商品").click()
        await self.page.get_by_label("商品名称", exact=True).fill("已校正商品名称")
        await self.page.get_by_label("补充检索词", exact=False).fill("轻薄，防晒")
        await self.page.get_by_role("button", name="保存商品资料").click()
        await self.page.get_by_role("heading", name="已校正商品名称", exact=True).wait_for()
        self.assertEqual(task["searchTerms"], ["轻薄", "防晒"])

        nav = self.page.get_by_role("navigation", name="研究环节")
        for stage, heading, export in (
            ("buyin", "巨量百应商品视频 GMV 前十", "gmv-quotes"), ("analysis", "视频卖点提炼与原文对照", "gmv-quotes"),
            ("benchmarks", "全网同品类卖点对标", "search-receipts"), ("script", "脚本生成", "script-feedback"),
        ):
            with self.subTest(stage=stage):
                await nav.get_by_role("link", name=heading, exact=False).click()
                await self.page.get_by_role("heading", name=heading, exact=True).wait_for()
                await self.page.get_by_text("只读预览", exact=False).wait_for()
                self.assertEqual(parse_qs(urlsplit(self.page.url).query)["stage"], [stage])
                self.assertEqual(await self.page.locator(f'.worksheet-links a[href$="/{export}.csv"]').count(), 1)
                self.assertEqual(await self.page.get_by_role("button", name="编辑商品").count(), 0)
        self.assertEqual(await self.page.get_by_role("button", name="生成脚本").count(), 0)
        await self.page.go_back()
        await self.page.get_by_role("heading", name="全网同品类卖点对标", exact=True).wait_for()
        await self.page.get_by_role("link", name="返回当前待办", exact=False).click()
        await self.page.get_by_role("heading", name="近三个月同商品挂车视频采样", exact=True).wait_for()
        self.assertEqual(self.errors, [])

    async def test_modified_stage_link_preserves_unsaved_product_edits(self):
        task = research_task()
        await self.page.route("**/api/research/fixture?view=compact", lambda route: route.fulfill(json=task))
        await self.page.route("**/api/research/fixture/runs/active", lambda route: route.fulfill(json={"run": None}))
        current = self.origin + "/research/fixture?stage=discovery&source=queue"
        await self.page.goto(current)
        await self.page.get_by_role("button", name="编辑商品").click()
        product_name = self.page.get_by_label("商品名称", exact=True)
        await product_name.fill("尚未保存的商品名称")
        buyin_link = self.page.get_by_role("navigation", name="研究环节").get_by_role(
            "link", name="巨量百应商品视频 GMV 前十", exact=False)
        self.assertEqual(await buyin_link.get_attribute("href"), "/research/fixture?stage=buyin&source=queue")
        allowed = await buyin_link.evaluate("""link => {
            let allowed = false;
            window.addEventListener('click', event => {
                allowed = !event.defaultPrevented;
                event.preventDefault();
            }, {once: true});
            link.dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, ctrlKey: true}));
            return allowed;
        }""")

        self.assertTrue(allowed)
        self.assertEqual(self.page.url, current)
        self.assertTrue(await product_name.is_visible())
        self.assertEqual(await product_name.input_value(), "尚未保存的商品名称")
        await buyin_link.click()
        await self.page.get_by_role("heading", name="巨量百应商品视频 GMV 前十", exact=True).wait_for()
        self.assertEqual(self.page.url, self.origin + "/research/fixture?stage=buyin&source=queue")
        self.assertEqual(self.errors, [])

    async def test_discovery_collect_and_json_import_use_the_saved_continuation(self):
        task = research_task()
        payloads = []
        starts = []
        classifications = []
        base = "**/api/research/fixture"
        source_url = "https://video.example.test/discovery"
        rows = [{"url": "https://www.douyin.com/video/73000000000000001", "title": "样本视频", "platform": "抖音",
                 "publishedAt": "2026-11-25", "commerce": True, "likes": 6000, "format": "真人口播"}]
        lead = {**rows[0], "format": None, "productRelation": "same"}

        async def start(route):
            payload = route.request.post_data_json
            starts.append(payload)
            await route.fulfill(status=202, json={"run": {
                "id": payload["action"], "taskId": task["id"], "action": payload["action"], "status": "queued"}})

        async def import_report(route):
            payloads.append(route.request.post_data_json)
            task.update(revision=2, step="buyin", sourceReports={
                "discovery": {"sourceUrl": source_url, "importedAt": "2026-12-02T00:00:00Z", "leadCount": 1}})
            await route.fulfill(json={**task, "continuedRun": {
                "id": "imported", "taskId": task["id"], "action": "continue", "status": "queued"}})

        async def classify(route):
            classifications.append(route.request.post_data_json)
            task["revision"] = 3
            task["sourceReports"]["discovery"]["leadCount"] = 0
            await route.fulfill(json=task)

        await self.page.route(base + "?view=compact", lambda r: r.fulfill(json=task))
        await self.page.route(base + "/runs/active", lambda r: r.fulfill(json={"run": None}))
        await self.page.route(base + "/runs", start)
        await self.page.route(base + "/runs/discovery/events", lambda r: r.fulfill(content_type="text/event-stream",
            body='id: 1\nevent: completed\ndata: {"revision":1,"message":"采样结束，请补充来源。"}\n\n'))
        await self.page.route(base + "/runs/carts/events", lambda r: r.fulfill(content_type="text/event-stream",
            body='id: 1\nevent: completed\ndata: {"revision":2,"message":"已核验样本商品卡。"}\n\n'))
        await self.page.route(base + "/import/discovery", import_report)
        await self.page.route(base + "/source-report/discovery", lambda r: r.fulfill(json={"leads": [lead]}))
        await self.page.route(base + "/discovery/format", classify)
        await self.page.route(base + "/runs/imported/events", lambda r: r.fulfill(content_type="text/event-stream",
            body='id: 1\nevent: completed\ndata: {"revision":2,"workflowStatus":"waiting","message":"已保存导入并等待授权。"}\n\n'))
        for source in (base + "/buyin-source", base + "/buyin-source?*"):
            await self.page.route(source, lambda r: r.fulfill(json={"ready": False, "reason": "暂无授权来源"}))

        await self.page.goto(self.origin + "/research/fixture?stage=discovery")
        await self.page.get_by_role("button", name="搜索视频").click()
        progress = self.page.get_by_role("region", name="实时运行状态").get_by_role("status")
        await progress.get_by_text("采样结束，请补充来源。").wait_for()
        await self.page.get_by_role("button", name="导入来源数据").click()
        await self.page.get_by_label("搜索页或导出报告链接").fill(source_url)
        await self.page.get_by_label("视频记录").fill("[]")
        await self.page.get_by_role("button", name="提交数据").click()
        await self.page.get_by_text("请提供非空 JSON 数组", exact=False).wait_for()
        self.assertEqual(payloads, [])
        await self.page.get_by_label("读取 JSON 文件（也可直接粘贴）").set_input_files(
            {"name": "discovery.json", "mimeType": "application/json", "buffer": json.dumps(rows).encode()})
        await self.page.get_by_role("button", name="提交数据").click()
        await self.page.get_by_role("heading", name="巨量百应商品视频 GMV 前十", exact=True).wait_for()
        await progress.get_by_text("已保存导入并等待授权。").wait_for()
        self.assertEqual(starts, [{"action": "discovery", "revision": 1}])
        self.assertEqual(payloads, [{"revision": 1, "sourceUrl": source_url, "rows": rows,
                                    "productUrl": task["productUrl"]}])
        await self.page.get_by_role("navigation", name="研究环节").get_by_role(
            "link", name="近三个月同商品挂车视频采样", exact=False).click()
        await self.page.get_by_role("button", name="补查小黄车").click()
        await progress.get_by_text("已核验样本商品卡。").wait_for()
        await self.page.get_by_text("查看待核验视频链接（1）").click()
        await self.page.get_by_role("button", name="核对视频形式").click()
        format_select = self.page.get_by_role("combobox", name="视频形式", exact=False)
        await format_select.select_option("真人口播")
        await self.page.get_by_role("button", name="确认视频形式").click()
        await format_select.wait_for(state="hidden")
        self.assertEqual(starts[-1], {"action": "carts", "revision": 2})
        self.assertEqual(classifications, [{"revision": 2, "videoUrl": lead["url"], "format": "真人口播"}])
        self.assertEqual(self.errors, [])