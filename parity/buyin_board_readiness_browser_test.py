"""The official-window board becomes readable after confirmation arrives."""
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dashboard_loading_test import ResearchBrowserCase, research_task


class BuyinBoardReadinessBrowserTests(ResearchBrowserCase):
    roles = ["root"]
    permissions = ["*"]

    async def test_name_only_task_can_start_a_real_read_without_preconfirmed_source(self):
        from playwright.async_api import expect
        task = research_task(step="buyin", productName="黛庄薄刃眉笔", productUrl="")
        setup = {"status": "idle", "taskId": "fixture", "runId": None, "desktopAvailable": True,
                 "existingBrowserOnly": True, "configured": False}
        requests = []
        async def capability(route):
            await route.fulfill(json={"mode": "unconfigured", "ready": False, "rankingMetric": "settlement",
                "productId": "65001" if task["productUrl"] else None, "reason": "请核对本商品结算金额榜。"})
        async def read_board(route):
            requests.append(route.request.post_data_json)
            task.update(productUrl="https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65001", revision=2)
            setup.update(status="checking", runId="a" * 32, readPending=True, productId="65001", existingWindow=True)
            await route.fulfill(json=setup)
        await self.page.route("**/api/research/fixture?view=compact", lambda route: route.fulfill(json=task))
        await self.page.route("**/api/research/fixture/runs/active", lambda route: route.fulfill(json={"run": None}))
        await self.page.route("**/api/research/fixture/buyin-source*", capability)
        await self.page.route("**/api/buyin/setup?*", lambda route: route.fulfill(json=setup))
        await self.page.route("**/api/buyin/setup/read", read_board)
        await self.page.goto(self.origin + "/research/fixture?stage=buyin")
        board = self.page.get_by_role("region", name="百应逐视频排名")
        read = board.get_by_role("button", name="读取本榜", exact=True)
        await expect(read).to_be_enabled()
        await read.click()
        await expect(self.page.locator(".copyable-id").filter(has_text="65001").first).to_be_visible()
        self.assertEqual(requests, [{"taskId": "fixture"}])
        await board.get_by_role("button", name="精确成交 GMV 榜 · 0/10", exact=True).click()
        await expect(board.get_by_role("button", name="处理中…", exact=True)).to_be_disabled()
        self.assertEqual(self.errors, [])

    async def test_existing_window_can_prepare_settlement_while_exact_gmv_remains_independent(self):
        from playwright.async_api import expect

        task = research_task(step="buyin", productUrl="https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65001")
        source = {"mode": "unconfigured", "ready": False, "authenticated": True,
                  "rankingMetric": "settlement", "reason": "请核对本商品结算金额榜。"}

        async def source_status(route):
            metric = parse_qs(urlsplit(route.request.url).query).get("rankingMetric", [None])[0]
            await route.fulfill(json={**source, **({"mode": "unconfigured", "ready": False, "rankingMetric": "gmv",
                                      "reason": "精确成交 GMV 需要授权成交明细。"} if metric == "gmv" else {})})

        await self.page.route("**/api/research/fixture?view=compact", lambda route: route.fulfill(json=task))
        await self.page.route("**/api/research/fixture/runs/active", lambda route: route.fulfill(json={"run": None}))
        await self.page.route("**/api/research/fixture/buyin-source", source_status)
        await self.page.route("**/api/research/fixture/buyin-source?*", source_status)
        await self.page.route("**/api/buyin/setup?*", lambda route: route.fulfill(json={
            "status": "waiting", "taskId": "fixture", "runId": "a" * 32, "desktopAvailable": True,
            "existingWindow": True, "existingBrowserOnly": True, "loginVerified": True}))
        await self.page.goto(self.origin + "/research/fixture?stage=buyin")
        board = self.page.get_by_role("region", name="百应逐视频排名")
        settlement = board.get_by_role("button", name="结算金额榜 · 0/10", exact=True)
        read = board.get_by_role("button", name="读取本榜", exact=True)
        await expect(settlement).to_have_attribute("aria-pressed", "true")
        await expect(read).to_be_enabled()

        source.update(mode="snapshot", ready=True, reason="本商品前十条结算金额榜已核对。")
        await self.page.evaluate("window.dispatchEvent(new Event('focus'))")
        await expect(read).to_be_enabled()
        await board.get_by_role("button", name="精确成交 GMV 榜 · 0/10", exact=True).click()
        await expect(read).to_be_disabled()
        await settlement.click()
        await expect(read).to_be_enabled()
        self.assertEqual(self.errors, [])