"""Name-only research intake and later product-link binding in the built UI."""
from dashboard_loading_test import ResearchBrowserCase, research_task


class ProductNameResearchBrowserTests(ResearchBrowserCase):
    permissions = ["task.read", "task.write", "script.create"]

    async def test_binding_a_link_in_buyin_refreshes_the_product_and_setup_without_a_page_reload(self):
        self.roles = ["root"]
        self.permissions = [*self.permissions, "user.manage"]
        task = research_task(productName="轻雾腮红液", productUrl="", step="buyin")
        capability_reads, setup_reads = [], []
        product_url = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65001"

        async def detail(route):
            if route.request.method == "PATCH":
                task.update(route.request.post_data_json, revision=2)
            await route.fulfill(json=task)

        async def capability(route):
            capability_reads.append(task["productUrl"])
            linked = bool(task["productUrl"])
            await route.fulfill(json={"mode": "browser", "ready": linked,
                "productId": "65001" if linked else None,
                "reason": "本商品可用。" if linked else "请补充商品链接。"})

        async def setup(route):
            setup_reads.append(task["productUrl"])
            await route.fulfill(json={"status": "idle", "runId": None, "taskId": task["id"],
                "desktopAvailable": True, "configured": bool(task["productUrl"]), "message": "待核对",
                "productId": "65001" if task["productUrl"] else None})

        base = "**/api/research/fixture"
        await self.page.route(base + "?view=compact", detail)
        await self.page.route(base, detail)
        await self.page.route(base + "/runs/active", lambda r: r.fulfill(json={"run": None}))
        await self.page.route(base + "/buyin-source*", capability)
        await self.page.route("**/api/buyin/setup?*", setup)
        await self.page.route(base + "/runs", lambda r: r.fulfill(status=503, json={"error": "测试中保留本环节。"}))
        await self.page.goto(self.origin + "/research/fixture?stage=buyin")
        await self.page.get_by_text("请补充商品链接。", exact=True).wait_for()
        await self.page.get_by_role("button", name="打开百应并保存登录", exact=True).wait_for()
        await self.page.get_by_role("button", name="编辑商品", exact=True).click()
        await self.page.get_by_label("商品链接（选填）", exact=True).fill(product_url)
        await self.page.get_by_role("button", name="保存商品资料", exact=True).click()
        await self.page.locator(".copyable-id").filter(has_text="65001").wait_for()
        await self.page.get_by_text("本商品可用。", exact=True).wait_for()
        self.assertIn("", capability_reads)
        self.assertIn(product_url, capability_reads)
        self.assertIn("", setup_reads)
        self.assertIn(product_url, setup_reads)
        self.assertEqual(self.errors, [])

    async def test_name_only_search_starts_and_the_product_link_can_be_added_later(self):
        task = research_task(productName="轻雾腮红液", productUrl="")
        submitted, launches, edits = [], [], []

        async def intake(route):
            if route.request.method == "POST":
                submitted.append(route.request.post_data_json)
                await route.fulfill(status=201, json=task)
            else:
                await route.fulfill(json={"tasks": []})

        async def detail(route):
            if route.request.method == "PATCH":
                edits.append(route.request.post_data_json)
                task.update(edits[-1], revision=2)
            await route.fulfill(json=task)

        async def start(route):
            launches.append(route.request.post_data_json)
            await route.fulfill(status=503, json={"error": "测试中保留任务供补充资料。"})

        await self.page.route("**/api/research", intake)
        await self.page.route("**/api/research/fixture?view=compact", detail)
        await self.page.route("**/api/research/fixture", detail)
        await self.page.route("**/api/research/fixture/runs/active", lambda r: r.fulfill(json={"run": None}))
        await self.page.route("**/api/research/fixture/runs", start)
        await self.page.goto(self.origin + "/research")
        name = self.page.get_by_label("商品名称", exact=True)
        await name.wait_for()
        self.assertTrue(await name.is_visible())
        await name.fill("  轻雾腮红液  ")
        await self.page.get_by_role("button", name="创建并开始研究").click()
        await self.page.get_by_role("heading", name="轻雾腮红液", exact=True).wait_for()
        self.assertEqual(len(submitted), 1)
        self.assertEqual(submitted[0]["productName"], "轻雾腮红液")
        self.assertFalse(submitted[0].get("productUrl"))
        self.assertEqual(launches, [{"action": "continue", "revision": 1}])
        self.assertEqual(await self.page.get_by_role("link", name="商品详情", exact=True).count(), 0)

        await self.page.get_by_role("button", name="编辑商品", exact=True).click()
        product_url = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65001"
        await self.page.get_by_label("商品链接（选填）", exact=True).fill(product_url)
        await self.page.get_by_role("button", name="保存商品资料", exact=True).click()
        await self.page.get_by_role("link", name="商品详情", exact=True).wait_for()
        self.assertEqual(edits[0]["productUrl"], product_url)
        self.assertEqual(self.errors, [])

    async def test_blank_name_and_link_do_not_create_research(self):
        submitted = []

        async def intake(route):
            if route.request.method == "POST":
                submitted.append(route.request.post_data_json)
                await route.fulfill(status=400, json={"error": "不应提交空搜索。"})
            else:
                await route.fulfill(json={"tasks": []})

        await self.page.route("**/api/research", intake)
        await self.page.goto(self.origin + "/research")
        await self.page.get_by_label("商品名称", exact=True).fill("   ")
        await self.page.get_by_role("button", name="创建并开始研究").click()
        await self.page.get_by_text("请输入商品名称或商品链接。", exact=True).wait_for()
        self.assertEqual(submitted, [])
        self.assertEqual(self.errors, [])
