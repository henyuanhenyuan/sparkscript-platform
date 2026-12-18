"""Missing work links are recovered before ASR, and failed checks are not successes."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
from app.core.research import speech as speech, store as research_store
from app.core.errors import ApiError
from parity.buyin_native_test import observation, SKU, PROMOTION

PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + SKU


def board():
    task = research_store.new_task(PRODUCT, "眉笔", "美妆", 2, 10)
    task["settlement"] = [{**row, "id": "row-" + str(row["settlementRank"]), "evidenceType": "official_report_row",
                           "linkStatus": "pending"} for row in observation()["rows"]]
    return task


class SpeechProgress(unittest.IsolatedAsyncioTestCase):
    async def test_saved_official_board_supplies_its_entry_even_without_discovery_anchors(self):
        from app.core import buyin_work_links, buyin_product_entry
        task = board(); report = observation()
        for i, row in enumerate(report["rows"]): row["url"] = "https://www.douyin.com/video/" + str(7701268314216044400 + i)
        state = {"actor": "owner", "taskId": task["id"], "bridgeMode": "native", "sku": SKU,
                 "status": "ready", "loginVerified": True, "nativeWindow": {"handle": 123, "pid": 456}}
        with patch.object(buyin_work_links.store, "get", return_value=state), \
                patch.object(buyin_product_entry, "find_promotion", AsyncMock(return_value=None)), \
                patch.object(buyin_work_links.native, "invoke", return_value={"report": report}):
            self.assertEqual(await buyin_work_links.resolve(task, "owner"), 10)

    async def test_failed_checks_report_zero_extracted_without_claiming_success(self):
        task = board(); events = []
        async def progress(stage, data): events.append((stage, data))
        with patch.object(speech, "_extract", AsyncMock(side_effect=ApiError(422, "作品链接尚待核实。"))):
            await speech.prepare(task, "analysis", progress)
        final = [data for stage, data in events if stage == "speech.video"][-1]
        self.assertEqual((final["completed"], final["total"]), (10, 10))
        self.assertEqual((final.get("succeeded"), final.get("failed")), (0, 10))
        self.assertTrue(all(not row.get("transcript") for row in task["settlement"]))

    async def test_missing_links_are_resolved_before_transcription(self):
        from app.core import buyin_work_links
        task = board(); task["settlement"] = task["settlement"][:1]
        url = "https://www.douyin.com/video/7701268314216044453"
        async def resolve(current, actor_id, progress=None):
            current["settlement"][0].update(url=url, linkStatus="verified")
            return 1
        async def extract(row):
            self.assertEqual(row["url"], url)
            return {"status": "ready", "assetId": "dy_7701268314216044453", "slices": [{"text": "这支笔很细。"}]}
        with patch.object(buyin_work_links, "resolve", side_effect=resolve), patch.object(speech, "_extract", side_effect=extract):
            await speech.prepare(task, "analysis", actor_id="owner")
        self.assertEqual(task["settlement"][0]["transcript"], "这支笔很细。")


class OfficialRowLinks(unittest.TestCase):
    def test_verified_links_keep_original_row_ids_and_do_not_invent_transcripts(self):
        from app.core import buyin_work_links
        task = board(); report = observation()
        for index, row in enumerate(report["rows"]): row["url"] = "https://www.douyin.com/video/" + str(7701268314216044400 + index)
        self.assertEqual(buyin_work_links.apply_links(task, report), 10)
        self.assertEqual([row["id"] for row in task["settlement"]], ["row-" + str(i) for i in range(1, 11)])
        self.assertTrue(all(row["linkStatus"] == "verified" and not row.get("transcript") for row in task["settlement"]))

    def test_changed_official_rows_cannot_supply_links_for_the_saved_board(self):
        from app.core import buyin_work_links
        for mutate in (lambda r: r["rows"][0].update(author="另一作者"),
                       lambda r: r["rows"][0].update(description="另一作品"),
                       lambda r: r["rows"][0].update(settlementAmountText="9999万")):
            task = board(); report = observation()
            mutate(report)
            with self.assertRaises(ApiError): buyin_work_links.apply_links(task, report)
            self.assertTrue(all(row["url"] is None for row in task["settlement"]))


if __name__ == "__main__": unittest.main()