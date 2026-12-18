"""Browser acceptance for the new creation-time product research rules."""
from dashboard_loading_test import ResearchBrowserCase, research_task
from research_stages_browser_test import evidence


class ResearchSalesBrowserTests(ResearchBrowserCase):
    permissions = ["task.read", "task.write", "task.judge"]

    async def serve(self, task):
        await self.page.route("**/api/research/fixture?view=compact", lambda r: r.fulfill(json=task))
        await self.page.route("**/api/research/fixture/runs/active", lambda r: r.fulfill(json={"run": None}))
        await self.page.route("**/api/research/fixture/buyin-source*", lambda r: r.fulfill(json={
            "mode": "unconfigured", "ready": False, "reason": "等待本商品官方 GMV 排名", "rankingMetric": "gmv"}))

    async def record_authorization_requests(self):
        await self.page.add_init_script("""window.authorizationRequests = 0;
            window.addEventListener('buyin:authorize', () => window.authorizationRequests++);""")

    async def test_old_task_can_open_its_eligible_settlement_preview(self):
        task = research_task(step="buyin", discovery={"total": 1, "sample": []})
        task["settlementPreview"] = {"status": "available", "boardCount": 3, "samples": [], "points": []}
        await self.serve(task)
        await self.page.goto(self.origin + "/research/fixture?stage=buyin")
        preview = self.page.get_by_role("region", name="同商品结算榜卖点预研")
        await preview.get_by_role("button", name="分析已保存的结算榜作品").wait_for()
        self.assertEqual(self.errors, [])

    async def test_some_linked_candidates_can_be_selected_before_search_target(self):
        _, points = evidence()
        candidate = {
            "id": "dy_21", "title": "根根分明的毛流感", "url": "https://www.douyin.com/video/21",
            "platform": "抖音", "productUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=72",
            "cartSelectionStatus": "related", "eligibilityMissing": [],
        }
        task = research_task(step="benchmarks", candidateCount=10, category="眉笔",
                             points=points, query="毛流感 眉笔", benchmarks=[candidate], batchPresented=False)
        await self.serve(task)
        posts = []

        async def review(route):
            posts.append(route.request.post_data_json)
            task.update(acceptedIds=["dy_21"], reviewed=True, revision=2, step="script")
            await route.fulfill(json=task)

        await self.page.route("**/api/research/fixture/review", review)
        await self.page.goto(self.origin + "/research/fixture?stage=benchmarks")
        await self.page.locator(".benchmark-review-item input[type=checkbox]").check(timeout=4500)
        async with self.page.expect_response("**/api/research/fixture/review"):
            await self.page.get_by_role("button", name="先采用 1 条", exact=True).click()
        self.assertEqual(posts, [{"revision": 1, "acceptedIds": ["dy_21"], "useAvailable": True, "verificationNotes": {}}])
        self.assertEqual(self.errors, [])

    async def test_rejecting_an_adopted_row_keeps_other_unsaved_checkboxes(self):
        from playwright.async_api import expect

        _, points = evidence()
        candidates = [{"id": str(i), "title": f"本轮作品 {i}", "platform": "抖音",
                       "url": f"https://www.douyin.com/video/{i}", "cartSelectionStatus": "related",
                       "eligibilityMissing": []} for i in range(1, 4)]
        task = research_task(step="script", points=points, query="轻薄 服饰", acceptedIds=["1", "3"],
                             reviewed=True, batchPresented=True, benchmarks=candidates)
        await self.serve(task)
        rejects = []

        async def reject(route):
            rejects.append(route.request.method)
            task.update(benchmarks=candidates[1:], acceptedIds=["3"], revision=2,
                        rejectedBenchmarks=[{"videoId": "1", "title": candidates[0]["title"],
                                            "url": candidates[0]["url"], "reason": "风格不符",
                                            "at": "2026-12-07", "by": "测试"}])
            await route.fulfill(json=task)

        await self.page.route("**/api/research/fixture/benchmarks/1?*", reject)
        await self.page.goto(self.origin + "/research/fixture?stage=benchmarks")
        rows = self.page.locator(".benchmark-review-item")
        pending = rows.filter(has_text="本轮作品 2").get_by_role("checkbox")
        saved = rows.filter(has_text="本轮作品 3").get_by_role("checkbox")
        await pending.check()
        await self.page.get_by_role("button", name="打回 本轮作品 1", exact=True).click()
        await self.page.get_by_label("单条打回原因").fill("风格不符")
        await self.page.get_by_role("button", name="确认打回", exact=True).click()
        await expect(rows.filter(has_text="本轮作品 1")).to_have_count(0)
        await expect(pending).to_be_checked()
        await expect(saved).to_be_checked()
        await self.page.reload()
        await expect(saved).to_be_checked()
        await expect(rows.filter(has_text="本轮作品 1")).to_have_count(0)
        await self.page.get_by_text("单条打回记录（1）", exact=True).wait_for()
        self.assertEqual(rejects, ["DELETE"])
        self.assertEqual(self.errors, [])

    async def test_round_rejection_restarts_at_saved_revision_and_displays_actual_window(self):
        _, points = evidence()
        candidate = {"id": "1", "title": "上一轮作品", "platform": "抖音",
                     "url": "https://www.douyin.com/video/1", "cartSelectionStatus": "related",
                     "publishedAt": "2026-09-09"}
        window = {"start": "2026-09-09", "end": "2026-12-07"}
        task = research_task(step="benchmarks", points=points, query="轻薄 服饰",
                             benchmarks=[candidate], batchPresented=True,
                             sourceReports={"benchmarks": {"benchmarkPublicationWindow": window}})
        await self.serve(task)
        posts = []

        async def reject(route):
            body = route.request.post_data_json
            posts.append(body)
            task.update(query=body["searchQueries"][0], searchQueries=body["searchQueries"], revision=2,
                        benchmarks=[], batchPresented=False, sourceReports={},
                        rejectedBenchmarkRounds=[{"revision": 1, "reason": body["reason"], "at": "2026-12-07",
                                                  "by": "测试", "searchQueries": ["轻薄 服饰"],
                                                  "nextSearchQueries": body["searchQueries"], "candidates": [candidate],
                                                  "acceptedIds": [], "benchmarkPublicationWindow": window}])
            await route.fulfill(json=task)

        async def start(route):
            posts.append(route.request.post_data_json)
            await route.fulfill(status=202, json={"run": {"id": "again", "taskId": "fixture",
                                                          "action": "benchmarks", "status": "queued"}})

        async def completed(route):
            task.update(revision=3, benchmarks=[{**candidate, "id": "2", "title": "重搜取得的作品",
                                                "url": "https://www.douyin.com/video/2"}],
                        sourceReports={"benchmarks": {"benchmarkPublicationWindow": window}})
            await route.fulfill(content_type="text/event-stream",
                                body='id: 1\nevent: completed\ndata: {"revision":3,"step":"benchmarks"}\n\n')

        await self.page.route("**/api/research/fixture/benchmarks/reject-round", reject)
        await self.page.route("**/api/research/fixture/runs", start)
        await self.page.route("**/api/research/fixture/runs/again/events", completed)
        await self.page.goto(self.origin + "/research/fixture?stage=benchmarks")
        await self.page.get_by_text("2026-09-09 至 2026-12-07（上海时间）", exact=False).wait_for()
        await self.page.get_by_role("button", name="打回整轮并重搜").click()
        await self.page.get_by_label("整轮打回原因").fill("改找细节展示")
        await self.page.get_by_label("重搜关键词").fill("服饰 细节展示\n防晒衣 面料")
        await self.page.get_by_role("button", name="打回并重新搜索").click()
        rows = self.page.locator(".benchmark-review-item")
        await rows.get_by_text("重搜取得的作品", exact=True).wait_for()
        self.assertEqual(await rows.get_by_text("上一轮作品", exact=True).count(), 0)
        self.assertEqual(posts, [{"revision": 1, "reason": "改找细节展示", "searchQueries": ["服饰 细节展示", "防晒衣 面料"]},
                                 {"action": "benchmarks", "revision": 2}])
        await self.page.reload()
        await self.page.get_by_text("2026-09-09 至 2026-12-07（上海时间）", exact=False).wait_for()
        await self.page.get_by_text("整轮打回记录（1）", exact=True).click()
        await self.page.get_by_role("link", name="上一轮作品", exact=True).wait_for()
        self.assertEqual(self.errors, [])

    async def test_analysis_keeps_complete_original_and_orders_points_inside_each_video(self):
        ranked, points = evidence()
        ranked[0]["transcript"] = "轻薄。\n快干。好收纳。"
        for point in points:
            point["evidence"][0]["quoteStart"] = ranked[0]["transcript"].find(point["evidence"][0]["quote"])
        task = research_task(step="analysis", buyin=ranked, points=points, category="")
        await self.serve(task)
        await self.page.goto(self.origin + "/research/fixture?stage=analysis")
        originals = self.page.get_by_role("region", name="逐视频卖点与原文")
        await originals.locator("summary").first.click()
        self.assertEqual(await originals.locator(".verbatim").first.text_content(), "轻薄。\n快干。好收纳。")
        self.assertEqual(await originals.locator("ol").first.locator("li").all_text_contents(), ["轻薄", "快干", "好收纳"])
        self.assertEqual(self.errors, [])