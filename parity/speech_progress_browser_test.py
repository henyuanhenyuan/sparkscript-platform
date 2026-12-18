"""An all-failed speech run stays in analysis and explains its missing links."""
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dashboard_loading_test import ResearchBrowserCase, research_task


class SpeechProgressBrowserTests(ResearchBrowserCase):
    async def test_ten_failed_checks_show_zero_transcripts_and_the_real_missing_links(self):
        from playwright.async_api import expect
        rows = [{"id": "official-" + str(i), "title": "官方作品 " + str(i), "platform": "抖音", "url": None,
                 "evidenceType": "official_report_row", "linkStatus": "pending", "settlementRank": i,
                 "sourceUrl": "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=95712",
                 "speech": {"status": "error", "message": "作品链接尚待核实。", "slices": []}} for i in range(1, 11)]
        task = research_task(step="analysis", settlement=rows, analysisBasis="settlement")
        base = "**/api/research/fixture"
        await self.page.route(base + "?view=compact", lambda r: r.fulfill(json=task))
        await self.page.route(base + "/runs/active", lambda r: r.fulfill(json={"run": None}))
        await self.page.route(base + "/runs", lambda r: r.fulfill(status=202, json={
            "run": {"id": "speech", "taskId": "fixture", "action": "analyze", "status": "queued"}}))
        events = "id: 1\nevent: progress\ndata: " + json.dumps({"stage": "speech.video", "completed": 10, "total": 10,
                    "succeeded": 0, "failed": 10, "message": "已完成十条作品的口播检查。"}) + "\n\n"
        events += "id: 2\nevent: completed\ndata: " + json.dumps({"revision": 1,
                    "message": "还有 10 条作品缺少已核实的抖音链接。", "workflowStatus": "waiting", "workflowStage": "analysis"}) + "\n\n"
        await self.page.route(base + "/runs/speech/events", lambda r: r.fulfill(content_type="text/event-stream", body=events))
        await self.page.goto(self.origin + "/research/fixture?stage=analysis")
        await expect(self.page.get_by_text(re.compile("已有口播原文 0/10 条.*待核实作品链接 10 条"))).to_be_visible()
        await self.page.get_by_role("button", name="提取口播并分析卖点", exact=True).click()
        await expect(self.page.get_by_text(re.compile("口播检查 10 / 10.*已提取 0 条.*失败 10 条"))).to_be_visible()
        await expect(self.page.get_by_role("heading", name="视频卖点提炼与原文对照", exact=True)).to_be_visible()
        self.assertEqual(self.errors, [])
