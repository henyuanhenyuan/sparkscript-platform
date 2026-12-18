"""Every persist inside a run belongs to that run, even if a helper replaces flow."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
from app.core.research.store import stamp_run_flow
from app.core.research.self_benchmarks import create_self_benchmarks
from app.core.research.product_identity import product_url, product_urls


class RunFlowStamp(unittest.TestCase):
    def test_missing_flow_is_created_with_the_run_id(self):
        task = {}
        stamp_run_flow(task, "run_a")
        self.assertEqual(task["flow"]["runId"], "run_a")

    def test_existing_flow_fields_are_preserved(self):
        task = {"flow": {"status": "waiting", "stage": "analysis", "reason": "等待证据"}}
        stamp_run_flow(task, "run_b")
        self.assertEqual(task["flow"], {"status": "waiting", "stage": "analysis",
                                        "reason": "等待证据", "runId": "run_b"})

    def test_non_dict_flow_is_replaced(self):
        task = {"flow": None}
        stamp_run_flow(task, "run_c")
        self.assertEqual(task["flow"], {"runId": "run_c"})

    def test_product_own_transcribed_videos_become_explicit_writing_references(self):
        task = {"candidateCount": 2, "points": [{"label": "水光肌"}],
                "settlement": [{"id": "row_a", "url": "https://www.douyin.com/video/1",
                                "title": "原视频", "transcript": "真实口播原文",
                                "productUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=1"}]}
        self.assertEqual(create_self_benchmarks(task), 1)
        row = task["benchmarks"][0]
        self.assertTrue(row["selfReference"])
        self.assertEqual(row["source"], "self_reference")
        self.assertEqual(row["transcript"], "真实口播原文")
        self.assertNotIn("acceptedIds", task)

    def test_no_transcript_means_no_self_reference(self):
        task = {"candidateCount": 2, "settlement": [{"id": "row_a", "url": "https://www.douyin.com/video/1"}]}
        self.assertEqual(create_self_benchmarks(task), 0)
        self.assertNotIn("benchmarks", task)

    def test_manual_sku_is_the_canonical_product_identity(self):
        task = {"manualSku": "3836533106383388880", "productUrl": "https://v.douyin.com/uFDf-K2Mfr0/"}
        expected = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=3836533106383388880"
        self.assertEqual(product_url(task), expected)
        self.assertEqual(product_urls(task)[0], expected)
        self.assertIn(task["productUrl"], product_urls(task))


if __name__ == "__main__":
    unittest.main()
