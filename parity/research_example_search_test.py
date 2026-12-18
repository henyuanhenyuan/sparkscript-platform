"""The five script samples supply search vocabulary, never product facts or candidate links."""
import unittest

from app.core.research.evidence import refresh_query


def plan(category, name, labels, manual=()):
    task = {"category": category, "productName": name, "points": [{"label": label} for label in labels],
            "searchTerms": list(manual)}
    refresh_query(task)
    return task["searchQueries"]


class ExampleSearchTests(unittest.TestCase):
    def test_five_supported_product_types(self):
        cases = [
            ("腮红", "腮红盘", ["取粉方便", "缎光妆效"], "缎光腮红"),
            ("彩妆", "双头多用液", ["细腻"], "双头多用液"),
            ("高光粉", "高光盘", ["粉质细腻", "清透光泽"], "清透高光"),
            ("面膜", "面膜尝鲜装", ["片型贴合"], "体验装面膜"),
            ("眼膜", "眼周护理", ["可刷涂厚敷"], "涂抹式眼膜"),
        ]
        for category, name, labels, expected in cases:
            with self.subTest(category=category):
                self.assertIn(expected, plan(category, name, labels))

    def test_unrelated_negated_and_unsubstantiated_claims_do_not_expand(self):
        cases = [
            ("提亮液", "品牌某款", ["自然提亮"], ["自然提亮 提亮液", "提亮液", "高光", "提亮", "底妆", "自然提亮"]),
            ("眼膜", "活动款", ["补水"], ["补水 眼膜", "眼膜", "补水"]),
            ("腮红", "品牌腮红", ["没有缎光感"], ["没有缎光感 腮红", "腮红", "液体腮红", "双头腮红", "腮红液", "液态腮红", "没有缎光感"]),
            ("洗面奶", "普通产品", ["带有水光"], ["带有水光 洗面奶", "洗面奶", "带有水光"]),
        ]
        for category, name, labels, expected in cases:
            with self.subTest(category=category):
                self.assertEqual(plan(category, name, labels), expected)

    def test_existing_order_manual_priority_and_no_duplicates(self):
        old = plan("提亮液", "", ["自然提亮"], ["手工1", "手工2", "手工3", "手工4"])
        added = plan("提亮液", "水光高光液", ["自然提亮"], ["手工1", "手工2", "手工3", "手工4"])
        self.assertEqual(added[:len(old)], old)
        self.assertLessEqual(len(added), 10)
        self.assertEqual(len(added), len(set(added)))
        repeated = plan("面膜", "尝鲜装面膜", ["保湿"], ["体验装面膜"])
        self.assertEqual(repeated.count("体验装面膜"), 1)
        self.assertEqual(repeated[:4], ["保湿 面膜", "面膜", "体验装面膜", "保湿"])