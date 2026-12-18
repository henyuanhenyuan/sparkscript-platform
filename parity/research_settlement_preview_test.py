from datetime import datetime, timedelta
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from app.api import research as api
from app.core.research import analysis as research_analysis, flow as research_flow, store as store
from app.core.errors import ApiError
from app.core.research.evidence import CHINA, current_step, ingest, require_stage


def product(number):
    return f"https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id={number}"


def task():
    return store.new_task(product(101), "轻雾腮红液", "腮红", 3, 10)


def video(number, **fields):
    return {"url": f"https://www.douyin.com/video/{number}", "title": f"实拍{number}", "platform": "抖音",
            "format": "真人口播", "likes": 100, "publishedAt": task()["windowEnd"], **fields}


class SettlementPreviewTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.object(research_analysis, "_chat_model", AsyncMock()))
        self.enterContext(patch.object(research_analysis, "enrich_points", AsyncMock()))
        self.flow = {"stage": "buyin", "status": "waiting", "waitReason": "authorization", "reason": "等待官方 GMV"}
        self.last_import = {"stage": "buyin", "rankingMetric": "gmv", "received": 0}
        self.task = task() | {"discovery": {"total": 1}, "step": "buyin",
                              "flow": dict(self.flow), "lastImport": dict(self.last_import)}

    def report(self, originals, *, age=0, sku=101):
        end = datetime.now(CHINA).date() - timedelta(days=age)
        rows = [video(i, settlementRank=i, settlementAmountText=f"{100-i}元", transcript=original,
                      periodStart=(end - timedelta(days=29)).isoformat(), periodEnd=end.isoformat(),
                      observedOn=end.isoformat()) for i, original in enumerate(originals, 1)]
        return api.Batch(revision=1, rankingMetric="settlement", productUrl=product(sku), rows=rows,
                         sourceUrl=f"https://buyin.jinritemai.com/report?productId={sku}")

    async def test_different_product_is_never_saved(self):
        report = self.report(["甲的原话。", "乙的原话。", "丙的原话。"], sku=202)
        with self.assertRaises(ApiError) as error:
            ingest(self.task, "buyin", report.model_dump(mode="json", exclude_none=True))
        self.assertEqual(error.exception.status, 400)
        self.assertEqual(self.task.get("settlement"), [])

    def old_task_with_official_partial_board(self):
        report = self.report(["自然显色原话一。", "自然显色原话二。", "自然显色原话三。"])
        ingest(self.task, "buyin", report.model_dump(mode="json", exclude_none=True))
        self.task["step"] = "buyin"
        snapshot_id = "workbench-capture-" + "a" * 64
        for row in self.task["settlement"]:
            row.update(evidenceType="official_report_row", sourceSnapshotId=snapshot_id)
        snapshot = {"evidenceType": "official_report_rows", "sourceSnapshotId": snapshot_id,
                    "rankingMetric": "settlement", "partial": True, "sourceExhausted": True, "availableRows": 3}
        self.task["sourceReports"]["buyin"] = {"rankings": {"settlement": {"snapshot": snapshot}}}
        return snapshot

    async def test_legacy_task_continues_from_verified_partial_board(self):
        self.old_task_with_official_partial_board()
        self.assertEqual(store.public(self.task).get("settlementPreview", {}).get("status"), "available")
        mentions = [{"videoId": row["id"], "label": "自然显色", "field": "transcript",
                     "quote": row["transcript"], "emphasis": "primary"} for row in self.task["settlement"]]
        with patch.object(research_analysis, "analyze_preview_originals", AsyncMock(return_value=mentions)):
            result, checks = await self.continue_research()
        self.assertEqual((result["step"], result["flow"]["waitReason"]), ("benchmarks", "settlement_analysis"))
        self.assertEqual(result["buyin"], [])
        self.assertEqual(len(result["analysisVideos"]), 3)
        self.assertEqual(checks, 0)
        require_stage(self.task, "analysis")
        with patch.object(research_analysis, "analyze_preview_points", AsyncMock(return_value=result["points"])) as model:
            self.assertEqual(await research_analysis.analyze_evidence(result, SimpleNamespace(name="编辑")),
                             result["points"])
        model.assert_awaited_once_with(result, result["analysisVideos"])

    async def test_legacy_task_still_waits_if_partial_official_coverage_is_unverified(self):
        snapshot = self.old_task_with_official_partial_board()
        snapshot["sourceExhausted"] = False
        result, checks = await self.continue_research()
        self.assertEqual(result["step"], "buyin")
        self.assertNotIn("settlementPreview", result)
        self.assertEqual(checks, 1)

    async def continue_research(self):
        def persist(task):
            task["step"] = current_step(task)
            return task

        unavailable = {"ready": False, "mode": "unconfigured", "reason": "等待真实 GMV"}
        execute = AsyncMock(side_effect=AssertionError("unexpected collection or analysis"))
        with patch.object(store, "read", AsyncMock(return_value=self.task)), \
             patch.object(store, "persist", AsyncMock(side_effect=persist)), \
             patch.object(research_flow.research_sources, "buyin_status", AsyncMock(return_value=unavailable)) as status:
            result = await research_flow.advance(self.task["id"], 1, SimpleNamespace(name="编辑"), "run_preview",
                                                 execute, AsyncMock())
        execute.assert_not_awaited()
        return store.public(result), status.await_count


if __name__ == "__main__":
    unittest.main()