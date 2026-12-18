import unittest
from benchmark_candidates import rank


class SalesBenchmarkMatching(unittest.TestCase):
    def test_product_name_and_selling_point_in_the_video_text_match(self):
        result = rank({"productName": "轻雾腮红液", "category": "腮红", "query": "自然显色 腮红", "hits": [
            {"url": "https://www.douyin.com/video/1", "title": "轻雾腮红液 自然显色试色"},
            {"url": "https://www.douyin.com/video/2", "title": "今天下班路上的随手记录"}]})
        self.assertEqual([r["url"] for r in result["ranked"]], ["https://www.douyin.com/video/1"])
        self.assertNotIn("sameCategory", result["ranked"][0])
        self.assertNotIn("sameSellingPoint", result["ranked"][0])

    def test_category_and_query_point_match_a_related_video(self):
        result = rank({"category": "腮红", "query": "自然显色 腮红", "hits": [
            {"url": "https://www.douyin.com/video/1", "title": "自然显色腮红教程"},
            {"url": "https://www.douyin.com/video/2", "title": "持久保温杯实测"}]})
        self.assertEqual([r["url"] for r in result["ranked"]], ["https://www.douyin.com/video/1"])


if __name__ == "__main__":
    unittest.main()