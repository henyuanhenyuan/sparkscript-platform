"""A missing search category is filled only from an explicit product form."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
from app.core.research.categories import infer_category
from app.core.research.evidence import expand_benchmark_queries


class CategoryInference(unittest.TestCase):
    def test_makeup_and_skincare_product_names_get_a_search_category(self):
        cases = {
            "毕生之研唇油膜密集修护唇膜 润唇膏保湿滋润唇部护理DBG": "彩妆",
            "【双11】木柯诗水光蛋水光膏水光肌高光韩妆必备化妆品小香同款色号": "彩妆",
            "【双重胶原】BABI泡泡精华舒缓补水保湿泡沫透亮水光妆前乳KOC-1": "彩妆",
            "纯补水面膜": "护肤",
            "氨基酸洁面乳": "护肤",
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(infer_category(name), expected)

    def test_unrecognized_names_stay_empty(self):
        self.assertEqual(infer_category("隔离验收商品"), "")
        self.assertEqual(infer_category(""), "")

    def test_benchmark_expansion_adds_untried_product_and_point_queries_once(self):
        task = {"searchQueries": ["水光 彩妆"], "benchmarkTriedQueries": ["水光 彩妆"],
                "category": "彩妆", "productName": "木柯诗水光蛋",
                "points": [{"label": "水光肌"}]}
        added = expand_benchmark_queries(task)
        self.assertIn("木柯诗水光蛋", added)
        self.assertIn("水光肌 彩妆", added)
        self.assertEqual(len(task["searchQueries"]), len(set(task["searchQueries"])))
        self.assertEqual(expand_benchmark_queries(task), [])


if __name__ == "__main__":
    unittest.main()
