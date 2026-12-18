import unittest
from app.core.research.script_candidates import candidate_quality, rank_hooks
from app.core.research.speech import speech_quality


class SpeechQualityTest(unittest.TestCase):
    def test_ready_speech_reports_slice_and_frame_coverage(self):
        row = {"transcript": "轻薄不厚重，快干不粘腻，收纳也方便，通勤带着很省心。",
               "speech": {"status": "ready", "slices": [
                   {"index": 1, "text": "轻薄。", "hasFrame": True},
                   {"index": 2, "text": "快干。", "hasFrame": False},
               ]}}
        quality = speech_quality(row)
        self.assertEqual((quality["status"], quality["chars"], quality["slices"], quality["frames"]),
                         ("ready", 26, 2, 1))
        self.assertEqual(quality["frameCoverage"], 0.5)
        self.assertFalse(quality["thin"])

    def test_short_transcript_is_flagged_but_keeps_its_status(self):
        quality = speech_quality({"transcript": "好。", "speech": {"status": "ready", "slices": []}})
        self.assertTrue(quality["thin"])
        self.assertEqual(quality["slices"], 0)
        self.assertEqual(quality["frameCoverage"], 0)


class CandidateQualityTest(unittest.TestCase):
    def test_candidate_quality_counts_segments_and_task_frames(self):
        quality = candidate_quality([
            {"status": "ready", "segments": [
                {"speech": "开头一句。", "sourceFrameUrl": "/frame/1"},
                {"speech": "卖点一句。", "sourceFrameUrl": "/frame/2"},
                {"speech": "", "sourceFrameUrl": ""},
            ]},
            {"status": "error", "segments": [{"speech": "失败候选"}]},
        ])
        self.assertEqual((quality["candidates"], quality["ready"], quality["segments"]), (2, 1, 3))
        self.assertEqual((quality["segmentsWithFrames"], quality["frameCoverage"]), (2, 0.667))
        self.assertEqual((quality["minSegmentChars"], quality["maxSegmentChars"]), (0, 5))


class HookRankingTest(unittest.TestCase):
    def test_category_and_selling_point_hooks_rank_before_unrelated_entries(self):
        task = {"category": "底妆", "points": [{"label": "遮瑕"}, {"label": "持妆"}]}
        rows = [
            {"title": "无关开头", "payload": '{"category":"美发工具","openingText":"数到四"}'},
            {"title": "底妆场景钩子", "payload": '{"category":"底妆","openingText":"早八通勤怎么遮瑕"}'},
            {"title": "持妆结果钩子", "payload": '{"category":"护肤","openingText":"持妆一整天"}'},
        ]
        picked = rank_hooks(task, rows)
        self.assertEqual([row["title"] for _score, row, _payload in picked],
                         ["底妆场景钩子", "持妆结果钩子"])


if __name__ == "__main__":
    unittest.main()
