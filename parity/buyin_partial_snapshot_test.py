"""An exhausted official source can save fewer rows without completing a ten-row board."""
import copy
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
from app.core import buyin_native as native, buyin_setup_store as store, buyin_snapshots as snapshots
from app.core import buyin_official_rows as originals
from app.core.research import sources as sources
from app.core.errors import ApiError
from app.core.research.evidence import ingest
from app.core.research.rankings import mark_received
from app.core.research.stages import ResearchProgress
from app.core.research.store import new_task

SKU, PROMOTION = "84711", "95712"
PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + SKU
REPORT = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=" + PROMOTION


def observation(count=9):
    now = datetime.now(originals.CHINA)
    return {"productId": SKU, "promotionId": PROMOTION, "reportUrl": REPORT, "rankingMetric": "settlement",
            "periodLabel": "近30天", "observedOn": now.date().isoformat(), "observedAt": now.isoformat(),
            "sortVerified": True, "sortField": "结算金额", "sortDirection": "desc", "page": 1,
            "partial": True, "availableRows": count, "sourceExhausted": True,
            "rows": [{"settlementRank": i, "description": "完整官方文案 " + str(i), "title": "作品 " + str(i),
                      "author": "作者 " + str(i), "publishedAt": now.date().isoformat(),
                      "sourcePublishedDate": now.date().isoformat(), "settlementAmountText": "1万~2万",
                      "salesVolumeText": "100+", "url": None, "sourceUrl": REPORT} for i in range(1, count + 1)]}


def task():
    value = new_task(PRODUCT, "商品", "美妆", 2, 10)
    value["sourceReports"]["discovery"] = {"sourceUrl": PRODUCT, "searchSucceeded": True}
    value["flow"] = {"stage": "buyin", "status": "waiting", "waitReason": "authorization"}
    return value


class PartialOfficialSnapshot(unittest.IsolatedAsyncioTestCase):
    async def test_nine_real_rows_save_once_and_keep_analysis_locked(self):
        current, run_id = task(), "a" * 32
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "directory", return_value=Path(tmp)), \
                patch.object(sources.settings, "buyin_browser_mode", "existing"), \
                patch.object(sources, "get_connection", AsyncMock(return_value=None)):
            folder = Path(tmp)
            store.save(folder, {"runId": run_id, "taskId": current["id"], "sku": SKU, "status": "checking",
                               "heartbeat": store.time.time()})
            self.assertTrue(store.publish(folder, run_id, native.snapshot(observation(), SKU, PROMOTION), {}))
            metadata = snapshots.pending_snapshot(current, SKU)
            self.assertEqual((metadata["partial"], metadata["availableRows"]), (True, 9))
            status = await sources.buyin_status(current)
            self.assertTrue(status["ready"])
            self.assertIn("9/10", status["reason"])
            report = await sources.collect_snapshot(current, metadata)
            ingest(current, "buyin", report, official_rows=True)
            receipt = {}
            mark_received(current, receipt, metadata["observedAt"], report["snapshot"])
            current["sourceReports"]["buyin"] = receipt
            self.assertEqual(len(current["settlement"]), 9)
            self.assertEqual(current["buyin"], [])
            self.assertEqual(receipt["rankings"]["settlement"]["lastSnapshotId"], run_id)
            self.assertIsNone(snapshots.pending_snapshot(current, SKU))
            waiting = await sources.buyin_status(current)
            self.assertEqual((waiting["ready"], waiting["partial"], waiting["availableRows"]), (False, True, 9))
            self.assertIn("9/10", waiting["reason"])
            self.assertEqual(ResearchProgress.from_task(current).step(), "buyin")
            self.assertFalse(ResearchProgress.from_task(current).access()["analysis"]["ready"])
            self.assertIn("待补齐", current["flow"]["reason"])
            self.assertTrue(all("gmv" not in row and row["url"] is None for row in current["settlement"]))

    async def test_new_partial_observation_replaces_prior_snapshot_without_combining_periods(self):
        current = task()
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "directory", return_value=Path(tmp)):
            for count, token in ((9, "a"), (8, "b")):
                binding = native.snapshot(observation(count), SKU, PROMOTION)
                metadata = snapshots.publish_snapshot(Path(tmp), {"runId": token * 32, "taskId": current["id"], "sku": SKU}, binding)
                self.assertIsNotNone(metadata)
                report = await sources.collect_snapshot(current, metadata)
                ingest(current, "buyin", report, official_rows=True)
                self.assertEqual(len(current["settlement"]), count)
                self.assertEqual([r["settlementRank"] for r in current["settlement"]], list(range(1, count + 1)))
                self.assertEqual(len({r["sourceSnapshotId"] for r in current["settlement"]}), 1)

    async def test_partial_requires_positive_exhaustion_proof_and_contiguous_ranks(self):
        for mutate in (lambda r: r.pop("sourceExhausted"), lambda r: r.update(sourceExhausted=False),
                       lambda r: r.pop("partial"), lambda r: r.update(availableRows=10),
                       lambda r: r["rows"][-1].update(settlementRank=10), lambda r: r.update(rows=[])):
            report = copy.deepcopy(observation())
            mutate(report)
            with self.assertRaises(ApiError):
                native.snapshot(report, SKU, PROMOTION)

    async def test_distinct_partial_official_rows_with_same_caption_are_retained_with_pending_work_identity(self):
        binding=observation()
        for key in ("description","author","publishedAt","sourcePublishedDate"):
            binding["rows"][1][key]=binding["rows"][0][key]
        current=task()
        with tempfile.TemporaryDirectory() as tmp,patch.object(store,"directory",return_value=Path(tmp)):
            metadata=snapshots.publish_snapshot(Path(tmp),{"runId":"a"*32,"taskId":current["id"],"sku":SKU},
                                                native.snapshot(binding,SKU,PROMOTION))
            report=await sources.collect_snapshot(current,metadata)
            ingest(current,"buyin",report,official_rows=True)
            self.assertEqual(len(current["settlement"]),9)
            self.assertEqual(current["settlement"][0]["description"],current["settlement"][1]["description"])
            self.assertNotEqual(current["settlement"][0]["officialRowId"],current["settlement"][1]["officialRowId"])
            self.assertTrue(all(r["linkStatus"]=="pending" and r["url"] is None for r in current["settlement"]))
            self.assertFalse(ResearchProgress.from_task(current).access()["analysis"]["ready"])
        binding["rows"][0]["url"]=binding["rows"][1]["url"]="https://www.douyin.com/video/1234567890123456789"
        with self.assertRaises(ApiError):
            native.snapshot(binding,SKU,PROMOTION)


if __name__ == "__main__":
    unittest.main()