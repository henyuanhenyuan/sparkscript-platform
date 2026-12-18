"""Offline review, evidence and replacement tests for current-run benchmarks."""

import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.api import research
from app.core.benchmark_carts import selection_status
from app.core.research import store as store
from app.core.errors import ApiError
from app.core.research.evidence import CHINA, ingest
from app.core import benchmark_publication
from app.core.research import speech as research_speech


def video(i, **fields):
    return dict(url=f"https://www.douyin.com/video/{i}", title=f"候选{i}", platform="抖音", **fields)


def cart(i, title=""):
    return {"url": f"https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id={i}", "title": title}


def known(i, **changes):
    return video(i, **({"commerce": True, "followerCount": 50000, "sameCategory": True,
                       "sameSellingPoint": True, "liveClip": False, "feedAd": False,
                       "productCards": [cart(9900+i)],
                       "publishedAt": datetime.now(CHINA).date().isoformat(), "likes": 500} | changes))


class BenchmarkRules(unittest.IsolatedAsyncioTestCase):
    def test_undated_bilibili_search_hits_release_slots_without_losing_human_work(self):
        def hit(index, **fields):
            return {"url":f"https://www.bilibili.com/video/av{index}/","id":str(index),
                    "searchUrl":"https://www.bing.com/search?q=腮红",**fields}
        rows=[hit(1),hit(2),hit(3,manualImport=True),hit(4,openingText="开头"),
              hit(5,publishedAt="2026-11-12")]
        task={"acceptedIds":["2"],"benchmarks":rows,"batchPresented":True}
        moved=benchmark_publication.revisit(task)
        self.assertEqual([rows[0]],moved)
        self.assertEqual(rows[1:],task["benchmarks"])
        self.assertFalse(task["batchPresented"])
        self.assertEqual(moved,benchmark_publication.retain_leads(task,moved,[]))

    def setUp(self):
        from app.core import review_decisions
        from app.core.research import runs as research_runs
        self.task = store.new_task("https://example.org/product", "品牌 A", "唇膜", 3, 10)
        self.task.update(points=[{"label": "保湿"}], query="保湿 唇膜")
        self.user = SimpleNamespace(name="审核员")
        for owner, name, replacement in [
            (research, "check_origin", lambda _: None),
            (store, "read", AsyncMock(return_value=self.task)),
            (store, "save", AsyncMock(side_effect=store.public)),
            (review_decisions, "insert_decision", AsyncMock(return_value=None)),
            (research_runs, "start", AsyncMock(side_effect=ApiError(409, "offline"))),
        ]:
            cm = patch.object(owner, name, replacement)
            cm.start()
            self.addCleanup(cm.stop)

    def load(self, *rows):
        ingest(self.task, "benchmarks", {"query": self.task["query"], "sourceUrl": "https://www.douyin.com/search", "rows": rows})

    async def accept(self, ids, **payload):
        with patch.object(research, "body", AsyncMock(return_value=research.Review(acceptedIds=ids, **payload))):
            await research.review("task", None, self.user)

    def test_explicit_failures_are_filtered_and_unknowns_remain_visible(self):
        self.load(known(1, followerCount=50001), known(2, commerce=False), known(3, liveClip=True),
                  known(4, feedAd=True), known(5, sameCategory=False), known(6, sameSellingPoint=False),
                  known(7, productUrl="https://example.org/other-brand"), video(8))
        self.assertEqual([v["id"] for v in self.task["benchmarks"]], ["dy_7", "dy_8"])
        self.assertEqual(self.task["lastImport"]["excluded"], 6)
        verified, pending = self.task["benchmarks"]
        self.assertEqual(verified["eligibilityMissing"], [])
        self.assertEqual(len(pending["eligibilityMissing"]), 8)

    def test_search_query_evidence_likes_and_ninety_day_window(self):
        self.task["searchQueries"] = [self.task["query"], "干唇 唇膜"]
        today = datetime.now(CHINA).date()
        self.load(known(1, likes=300), known(2, likes=500, query="干唇 唇膜", searchUrl="https://www.douyin.com/search/2"),
                  known(3, publishedAt=(today - timedelta(days=90)).isoformat()),
                  known(4, likes=400, publishedAt=(today - timedelta(days=89)).isoformat()),
                  known(5, publishedAt=(today + timedelta(days=1)).isoformat()))
        self.assertEqual([v["id"] for v in self.task["benchmarks"]], ["dy_2", "dy_4", "dy_1"])
        self.assertEqual(self.task["benchmarks"][0]["searchUrl"], "https://www.douyin.com/search/2")
        self.assertEqual(self.task["lastImport"]["excluded"], 2)
        with self.assertRaises(ApiError):
            self.load(known(8, query="无关词"))

    async def test_unsigned_unknowns_cannot_be_adopted_or_self_verify_on_import(self):
        self.load(video(1, productCards=[cart(9801)], benchmarkCheck={"by": "伪造", "note": "已核准"}), known(2), known(3))
        with self.assertRaises(ApiError):
            await self.accept(["dy_1"])
        await self.accept(["dy_1"], verificationNotes={"dy_1": "查看商品卡、账号与视频，全部六项符合。"})
        checked = next(row for row in self.task["benchmarks"] if row["id"] == "dy_1")
        self.assertEqual(checked["benchmarkCheck"]["by"], "审核员")
        self.assertNotIn("followerCount", checked)

    async def test_review_requires_product_link_or_human_verification_note(self):
        self.load(video(1, cardChecked=True), known(2), known(3))
        with self.assertRaisesRegex(ApiError, "抖音商品链接"):
            await self.accept(["dy_1"])
        await self.accept(["dy_1"], verificationNotes={"dy_1": "已人工打开原视频核对挂车与品类，确认有效。"})
        checked = next(row for row in self.task["benchmarks"] if row["id"] == "dy_1")
        self.assertEqual(checked["benchmarkCheck"]["by"], "审核员")
        self.assertIn("抖音商品链接", checked["benchmarkCheck"]["criteria"])

    async def test_video_slices_do_not_replace_an_operator_corrected_transcript(self):
        self.load(known(1))
        row = self.task["benchmarks"][0]
        row.update(transcript="木柯诗。", transcriptBy="审核员")
        slices = [{"index": 1, "text": "木克氏。", "startMs": 0, "endMs": 1200, "hasFrame": True}]
        with patch.object(research_speech, "_extract", AsyncMock(return_value={"status": "ready", "slices": slices})):
            await research_speech.prepare(self.task, "benchmarks")
        self.assertEqual(row["transcript"], "木柯诗。")
        self.assertEqual(row["speech"]["slices"], slices)

    def test_card_distinguishes_same_sku_related_form_and_other_category(self):
        self.task.update(productUrl=cart(9810)["url"], category="腮红液")
        for product_id, title, status in [
            (9810, "本商品", "same"), (9811, "双头腮红", "related"), (9812, "液体腮红", "related"),
            (9813, "腮红刷", "different"), (9814, "三色眼影盘", "different"), (9815, "", "check"),
        ]:
            with self.subTest(title=title):
                self.assertEqual(selection_status(self.task, {"productCards": [cart(product_id, title)]}), status)
        self.assertEqual(selection_status(self.task, {"productCards": [{"url": "https://www.douyin.com/video/9810?product_id=9810"}]}), "missing")

    def test_self_reference_benchmark_needs_no_cart_link(self):
        from app.core.benchmark_carts import pending
        task = {"productUrl": cart(9810)["url"],
                "benchmarks": [{"id": "self_1", "url": "https://www.douyin.com/video/1",
                                "title": "本品原片", "source": "self_reference", "selfReference": True}]}
        self.assertEqual(selection_status(task, task["benchmarks"][0]), "self")
        self.assertEqual(pending(task), [])

    async def test_reject_one_refill_one_keeps_other_approvals_and_drafts(self):
        self.load(known(1), known(2), known(3))
        await self.accept(["dy_1", "dy_2", "dy_3"])
        self.task["scriptResults"] = [{"benchmarkId": f"dy_{i}", "scriptId": f"s{i}", "title": "稿", "benchmarkTitle": "参考"} for i in (1, 2, 3)]
        self.task["scriptId"] = "s1"
        self.task["generationBenchmarkIds"] = ["dy_3", "dy_2"]
        await research.delete_benchmark("task", "dy_3", None, user=self.user, reason="不符合本期风格")
        self.assertEqual(self.task["generationBenchmarkIds"], ["dy_2"])
        self.load(known(3), known(4))
        self.assertEqual(self.task["acceptedIds"], ["dy_1", "dy_2"])
        self.assertEqual([r["id"] for r in self.task["benchmarks"]], ["dy_1", "dy_2", "dy_4"])
        self.assertEqual(self.task["rejectedBenchmarks"][0]["reason"], "不符合本期风格")
        self.assertEqual(self.task["rejectedBenchmarks"][0]["by"], "审核员")
        decision=self.task["rejectedBenchmarks"][0]
        self.assertEqual(decision["snapshot"]["followerCount"],50000)
        self.assertEqual(decision["replacedBy"]["id"],"dy_4")
        self.assertFalse(decision["replacementPending"])
        await self.accept(["dy_1", "dy_2", "dy_4"])
        self.assertIsNone(self.task["scriptId"])
        self.assertEqual([r["scriptId"] for r in self.task["scriptResults"]], ["s1", "s2"])
        self.load(known(1, followerCount=60000))
        self.assertEqual(self.task["acceptedIds"], ["dy_2", "dy_4"])
        self.assertEqual([r["scriptId"] for r in self.task["scriptResults"]], ["s2"])

    async def test_round_rejection_preserves_prior_dates_and_applies_new_queries(self):
        self.load(known(1), known(2), known(3))
        await self.accept(["dy_1", "dy_2"])
        await research.delete_benchmark("task", "dy_3", None, user=self.user, reason="单条不合适")
        self.task["generationBenchmarkIds"] = ["dy_1"]
        self.task["scriptResults"] = [{"benchmarkId": "dy_1", "scriptId": "s1"}]
        self.task["sourceReports"]["benchmarks"] = {"benchmarkPublicationWindow": {
            "start": "2026-09-09", "end": "2026-12-07"}}
        before = self.task["benchmarks"][0]["publishedAt"]
        args = research.RejectBenchmarkRound(revision=self.task["revision"], reason="本轮风格不符",
                                             searchQueries=["干唇 唇膜", "润唇护理"])
        await research.reject_benchmark_round("task", args, None, self.user)
        self.assertEqual(self.task["searchQueries"], ["干唇 唇膜", "润唇护理"])
        self.assertEqual(self.task["acceptedIds"], [])
        self.assertNotIn("generationBenchmarkIds", self.task)
        self.assertNotIn("scriptResults", self.task)
        history = self.task["rejectedBenchmarkRounds"][0]
        self.assertEqual(history["candidates"][0]["publishedAt"], before)
        self.assertEqual(history["searchQueries"], ["保湿 唇膜"])
        self.assertEqual(history["benchmarkPublicationWindow"]["start"], "2026-09-09")
        self.load(known(1), known(2), known(3), known(4))
        self.assertEqual([row["id"] for row in self.task["benchmarks"]], ["dy_4"])

    async def test_refill_keeps_unreviewed_slots_and_retries_without_reassigning(self):
        self.load(known(1),known(2),known(3))
        with self.assertRaises(ApiError):
            await research.delete_benchmark("task","dy_1",None,user=self.user,reason=" ")
        await research.delete_benchmark("task","dy_1",None,user=self.user,reason="商品不适配")
        self.load(known(4,likes=1300),known(5,likes=1800),known(1,likes=9999))
        self.assertEqual({r["id"] for r in self.task["benchmarks"]},{"dy_2","dy_3","dy_5"})
        decision=self.task["rejectedBenchmarks"][0]
        self.assertEqual(decision["replacedBy"]["id"],"dy_5")
        self.load(known(4,likes=9999))
        self.assertEqual(decision["replacedBy"]["id"],"dy_5")