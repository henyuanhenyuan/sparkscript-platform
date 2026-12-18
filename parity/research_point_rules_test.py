"""Offline regressions for ranking product benefits across the GMV top ten."""

import unittest

from app.core.errors import ApiError
from app.core.research.analysis import informative_mentions
from app.core.research.evidence import rank_points


def mention(video_id, label, quote, *, field="transcript", emphasis="secondary"):
    return {"videoId": video_id, "field": field, "label": label, "quote": quote, "emphasis": emphasis}


class ProductPointTests(unittest.TestCase):
    def test_same_timed_material_contributes_once_but_keeps_each_official_citation(self):
        intro, outro = "先讲轻薄贴肤。", "接着展示上妆。"
        slices = [dict(index=1, text=intro, startMs=200, endMs=2200),
                  dict(index=2, text=outro, startMs=2300, endMs=4550)]
        videos = [{"id": i, "transcript": "\n".join((intro, outro)),
                   "speech": {"status": "ready", "slices": slices}} for i in range(3)]
        videos.extend({"id": i, "transcript": f"第{i}位实拍先讲用量好控制。"} for i in range(3, 5))
        videos.extend({"id": i, "transcript": f"第{i}位没讲商品。"} for i in range(5, 10))
        rows = [mention(i, "轻薄贴肤", "轻薄贴肤") for i in range(3)]
        rows.extend(mention(i, "用量好控制", "用量好控制") for i in range(3, 5))
        rows.extend({"videoId": i, "observation": "no_supported_mention"} for i in range(5, 10))
        main, duplicate = rank_points(videos, rows)
        self.assertEqual(main["label"], "用量好控制")
        self.assertEqual((duplicate["videoCount"], duplicate["independentVideoCount"], duplicate["independentTotal"]), (3, 1, 8))
        self.assertEqual((duplicate["firstMentionCount"], duplicate["independentFirstMentionCount"]), (3, 1))
        self.assertEqual({item["videoId"] for item in duplicate["evidence"]}, {0, 1, 2})

    def test_video_coverage_then_order_outweigh_model_emphasis_and_repetition(self):
        videos, mentions = [], []
        for i in range(10):
            lines = ["早上点涂，妆面很服帖。", "细闪自然。", "再看光泽很自然。"]
            if i < 6:
                lines.append("瓶子小巧。")
            videos.append({"id": i, "transcript": "".join(lines)})
            # Deliberately return the model mentions in reverse speaking order.
            if i < 6:
                mentions.append(mention(i, "小巧", "瓶子小巧", emphasis="primary"))
            mentions.extend([mention(i, "自然光泽", "很自然"), mention(i, "自然光泽", "细闪自然"),
                             mention(i, "服帖", "妆面很服帖")])
        ranked = rank_points(videos, mentions)
        self.assertEqual([p["label"] for p in ranked], ["服帖", "自然光泽", "小巧"])
        self.assertEqual([p["videoCount"] for p in ranked], [10, 10, 6])
        self.assertEqual([p["coverageRatio"] for p in ranked], [1, 1, .6])
        self.assertEqual([p["firstMentionCount"] for p in ranked], [10, 0, 0])
        self.assertEqual([p["averageMentionOrder"] for p in ranked], [1, 2, 3])

    def test_single_supported_benefit_retains_full_original_sentences_and_sources(self):
        first, second, third = "先说上次的经历。", "厚涂也很服帖，薄涂同样适合。", "再看看瓶口。"
        slices = [dict(index=i, text=line, startMs=i*1000, endMs=i*1000+900)
                  for i,line in enumerate((first,second,third),1)]
        videos = [{"id": i, "transcript": "\n".join((first,second,third)), "speech": {"slices": slices}}
                  for i in range(10)]
        rows = [mention(i, "服帖", "很服帖") for i in range(10)]
        points = rank_points(videos, rows + rows)
        self.assertEqual([p["label"] for p in points], ["服帖"])
        evidence = points[0]["evidence"]
        self.assertEqual({(e["videoId"], e["field"], e["quote"]) for e in evidence},
                         {(i, "transcript", second) for i in range(10)})
        self.assertEqual(len(evidence), 10)
        self.assertEqual({(e["sliceIndex"],e["startMs"],e["endMs"]) for e in evidence}, {(2,2000,2900)})

    def test_publisher_caption_cannot_be_used_as_evidence_even_with_same_words(self):
        videos = [{"id": i, "description": "抹开很服帖。", "transcript": "抹开很服帖。"} for i in range(10)]
        rows = [mention(i, "服帖", "服帖") for i in range(10)]
        with self.assertRaises(ApiError):
            rank_points(videos, [dict(rows[0], field="description"), *rows[1:]])

    def test_point_first_in_more_videos_beats_higher_overall_coverage(self):
        videos, mentions = [], []
        for i in range(10):
            videos.append({"id":i,"transcript":"抹开很服帖。包装很小巧。" if i<6 else "包装很小巧。"})
            if i<6:
                mentions.append(mention(i,"服帖","很服帖"))
            mentions.append(mention(i,"小巧","很小巧"))
        result=rank_points(videos,mentions)
        self.assertEqual([(p["label"],p["videoCount"],p["firstMentionCount"]) for p in result],
                         [("服帖",6,6),("小巧",10,4)])
        self.assertTrue(result[0]["firstMentionConsensus"])

    def test_category_names_only_do_not_become_selling_points(self):
        labels=["液体腮红","高光液","收缩色腮红","两步完成底妆"]
        points=informative_mentions([{"label":label} for label in labels],{"category":"腮红液"})
        self.assertEqual([p["label"] for p in points],labels[2:])

    def test_fragment_in_a_later_extraction_window_maps_back_to_that_sentence(self):
        text = "上周出门很方便。今天试着收纳，拿取也很方便！"
        videos = [{"id": i, "transcript": text} for i in range(10)]
        rows = [dict(mention(i, "方便拿取", "很方便"), quoteStart=text.rindex("很方便")) for i in range(10)]
        result = rank_points(videos, rows)[0]
        self.assertEqual(result["evidence"][0]["quote"], "今天试着收纳，拿取也很方便！")
        rows[0]["quoteStart"] = 0
        with self.assertRaises(ApiError):
            rank_points(videos, rows)

    def test_invented_quotes_and_missing_top_ten_coverage_are_rejected(self):
        videos = [{"id": i, "transcript": "很好收纳。"} for i in range(10)]
        rows = [mention(i, "好收纳", "好收纳") for i in range(10)]
        with self.assertRaises(ApiError):
            rank_points(videos, rows[1:])
        with self.assertRaises(ApiError):
            rank_points(videos, rows + [mention(1, "防水", "防水")])
        empty = {"videoId": 0, "observation": "no_supported_mention"}
        videos[0]["transcript"] = "今天好开心。"
        verified = rank_points(videos, [empty, *rows[1:]])
        self.assertEqual(verified[0]["coverageRatio"], .9)
        with self.assertRaises(ApiError):
            rank_points(videos, [empty, *rows[1:], mention(0, "心情", "开心")])


if __name__ == "__main__":
    unittest.main()