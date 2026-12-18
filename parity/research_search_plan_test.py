import unittest
from urllib.parse import quote

from app.core.errors import ApiError
from app.core.research.evidence import refresh_query
from app.core.research.operations import search_history
from app.core.research.sources import buyin_sku


class SearchPlanTests(unittest.TestCase):
    def test_discovery_product_id_from_a_video_share_remains_available_for_buyin(self):
        product = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"
        share = "https://www.iesdouyin.com/share/video/456/"
        self.assertIsNone(buyin_sku({"productUrl": share}))
        self.assertEqual(buyin_sku({"productUrl": share, "resolvedProductUrl": product}), "123")
        self.assertIsNone(buyin_sku({"productUrl": share.replace("www.iesdouyin.com", "example.test"),
                                    "resolvedProductUrl": product}))

    def test_discovery_receipt_preserves_slashes_and_symbols_in_the_search_term(self):
        task = {"query": "", "discoveryPool": []}
        for keyword in ("https://v.douyin.com/share-code/", "液体腮红 + 高光"):
            with self.subTest(keyword=keyword):
                path = quote(keyword, safe="")
                receipt = {"query": keyword, "searchQuery": keyword,
                           "searchUrl": f"https://www.douyin.com/search/{path}/?type=video",
                           "candidates": 0}
                [saved] = search_history(task, {"searches": [receipt]}, "time", "discovery")
                self.assertEqual(saved["searchQuery"], keyword)
                self.assertEqual(saved["candidates"], 0)
                with self.assertRaises(ApiError):
                    search_history(task, {"searches": [receipt | {"searchUrl": receipt["searchUrl"].replace("/search/", "/video/")}]},
                                   "time", "discovery")

    def test_multiple_searches_link_only_observed_and_admitted_candidates(self):
        video = "https://www.douyin.com/video/321"
        excluded = "https://www.douyin.com/video/322"
        task = {"query": "面膜", "searchQueries": ["面膜", "保湿"], "benchmarks": [{"id": "dy_321"}]}
        first = {"query": "面膜", "searchUrl": "https://www.douyin.com/search/面膜",
                 "candidates": 2, "candidateUrls": [video, excluded]}
        second = {"query": "保湿", "searchUrl": "https://www.douyin.com/search/保湿",
                  "candidates": 1, "candidateUrls": [video]}
        rows = [{"url": video, "searchQuery": "面膜", "searchUrl": first["searchUrl"]}, {"url": excluded}]
        receipts = [first, second, dict(first, candidates=0), dict(first, status="failed", candidates=None)]
        history = search_history(task, {"rows": rows, "searches": receipts}, "snapshot")
        self.assertEqual([r["candidateIds"] for r in history], [["dy_321"], ["dy_321"], [], []])
        self.assertEqual([r["candidates"] for r in history], [2, 1, 0, None])
        self.assertNotIn("candidateUrls", history[0])
        private = {"query": "面膜", "searchQuery": "面膜 产品名", "provider": "SearXNG",
                   "candidateUrls": [video], "candidates": 1, "status": "partial"}
        history = search_history(task, {"rows": rows, "searches": [private]}, "snapshot")
        self.assertEqual(history[0]["candidateIds"], ["dy_321"])
        self.assertNotIn("searchUrl", history[0])
        with self.assertRaises(ApiError):
            search_history(task, {"searches": [dict(private, provider="unverified")]}, "snapshot")
        with self.assertRaises(ApiError):
            search_history(task, {"searches": [dict(first, status="failed")]}, "snapshot")

    def test_search_terms_come_from_product_and_can_be_extended(self):
        task = {"points": [{"label": "保湿"}], "category": "面膜", "searchTerms": ["补水面膜", "面膜"]}
        refresh_query(task)
        self.assertEqual(task["searchQueries"], ["保湿 面膜", "面膜", "补水面膜", "保湿"])
        task.update(category="提亮液", points=[{"label": "自然提亮"}], searchTerms=[])
        refresh_query(task)
        self.assertEqual(task["searchQueries"], ["自然提亮 提亮液", "提亮液", "高光", "提亮", "底妆", "自然提亮"])
        task["points"] = []
        refresh_query(task)
        self.assertEqual(task["searchQueries"], [])

    def test_search_history_keeps_empty_and_previous_batches_only_for_actual_queries(self):
        task = {"query": "保湿 面膜", "searchQueries": ["保湿 面膜", "面膜"]}
        receipt = {"query": "面膜", "searchUrl": "https://www.douyin.com/search/%E9%9D%A2%E8%86%9C",
                   "observedOn": "2026-12-02", "candidates": 0}
        history = search_history(task, {"searches": [receipt]}, "time1")
        task["sourceReports"] = {"benchmarks": {"searches": history}}
        self.assertEqual(search_history(task, {}, "time2"), history)
        self.assertEqual(search_history(task, {"searches": [receipt]}, "time3")[-1]["candidates"], 0)
        for wrong in ({"query": "另一品类"}, {"searchUrl": "https://www.douyin.com/search/other"}):
            with self.assertRaises(ApiError):
                search_history(task, {"searches": [receipt | wrong]}, "time4")