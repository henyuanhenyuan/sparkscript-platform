"""Offline checks for author-selected script edits and generation-time evidence."""
import sys
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))
from app.core.scripts import review_agent as agent
from app.core.errors import ApiError
from app.core.scripts.review_runs import rewrite_evidence


class ScriptReviewScopeTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.quote = {"videoId": "sample7", "field": "transcript", "quote": "用完很贴肤。"}
        self.evidence = [{"label": "贴肤", "quotes": [self.quote]}]
        self.parts = [{"id": "a", "speech": "开头原句。", "visual": ""},
                      {"id": "b", "speech": "原来的产品描述。", "visual": "展示产品", "pointEvidence": self.evidence},
                      {"id": "c", "speech": "编辑定稿。", "visual": ""}]
        self.doc = {"id": "script1", "title": "拍摄稿", "product": "产品", "creator": "达人", "facts": [],
                    "references": [], "segments": self.parts}

    def test_scope_and_commit_validation(self):
        self.assertEqual(agent.rewrite_scope(self.parts, {"c"}, ["b"]), {"b"})
        self.assertEqual(agent.rewrite_scope(self.parts, {"c"}, None), {"a", "b"})
        for request in ([], ["c"], ["b", "missing"], ["b", "b"]):
            with self.subTest(request=request), self.assertRaises(ApiError):
                agent.rewrite_scope(self.parts, {"c"}, request)
        changed = [self.parts[0], {**self.parts[1], "speech": "更口语。"}, self.parts[2]]
        agent.verify_rewrite(self.parts, changed, {"b"})
        for bad in ([{**self.parts[0], "visual": "越界改动"}, *changed[1:]],
                    [*changed[:2], {**self.parts[2], "speech": "改了锁定段"}],
                    [changed[0], {**changed[1], "pointEvidence": []}, changed[2]],
                    list(reversed(changed)), changed[:2]):
            with self.subTest(output=bad), self.assertRaises(ApiError):
                agent.verify_rewrite(self.parts, bad, {"b"})

    async def test_generation_snapshot_first_and_historical_validation(self):
        session = AsyncMock()
        fake_query = Mock()
        session.execute.return_value = fake_query
        fake_query.mappings.return_value.first.return_value = None
        self.doc["segments"][2]["pointEvidence"] = self.evidence
        self.assertEqual(await rewrite_evidence(session, self.doc), self.evidence)
        self.doc["segments"] = [{"id": "b", "pointEvidence": []}]
        self.assertEqual(await rewrite_evidence(session, self.doc), [])
        self.doc["segments"] = [{"id": "b"}]
        self.doc["references"] = [{"url": "approved-source"}]
        legacy = {"scriptId": "other", "buyin": [{"id": "approved", "url": "approved-source"}],
                  "points": [{"label": "旧卖点", "evidence": [{"videoId": "other", "quote": "无关来源"},
                             {"videoId": "approved", "quote": "原话"}]}]}
        fake_query.mappings.return_value.first.return_value = {"payload": legacy, "source_snapshot": None}
        self.assertEqual(await rewrite_evidence(session, self.doc), [])
        legacy["scriptId"] = self.doc["id"]
        self.assertEqual(await rewrite_evidence(session, self.doc), [{"label": "旧卖点", "quotes": ["原话"]}])
        saved = {"openingText": "原开头", "closingText": "原结尾", "points": []}
        fake_query.mappings.return_value.first.return_value = {"payload": legacy, "source_snapshot": saved}
        self.assertEqual(await rewrite_evidence(session, self.doc), saved)

    async def test_model_graph_rejects_out_of_scope_plan_and_edits(self):
        plan = agent.ChangePlan(segmentIds=["b"], instruction="仅替换产品描述")
        edit = agent.Edit(id="b", speech="轻拍就贴肤。", visual="展示产品")
        for answers, success in (
            ([agent.ChangePlan(segmentIds=["a"], instruction="越界计划")], False),
            ([plan, agent.Changes(edits=[edit.model_copy(update={"id": "c"})])], False),
            ([plan, agent.Changes(edits=[edit])], True),
        ):
            with patch.object(agent, "_chat_model", new_callable=AsyncMock), patch.object(agent, "_structured"), \
                 patch.object(agent, "_call", new_callable=AsyncMock, side_effect=answers):
                run = agent.rewrite_script(self.doc, "改第二段", "", self.evidence, {"a", "c"}, AsyncMock())
                if success:
                    actual = await run
                    self.assertEqual(actual[0], self.parts[0])
                    self.assertEqual(actual[2], self.parts[2])
                    self.assertEqual(actual[1], {**self.parts[1], "speech": edit.speech})
                else:
                    with self.assertRaises(ApiError):
                        await run

    async def test_three_and_four_point_templates_preserve_confirmed_boundaries(self):
        for count in (3, 4):
            points = [{"label": f"卖点{i}", "evidence": [{"quote": f"卖点{i}原话"}]} for i in range(1, count+1)]
            saved = {"openingText": "已确认的开头", "closingText": "已确认的结尾", "points": points}
            parts = [{"id": "opening", "speech": saved["openingText"], "visual": ""}]
            parts.extend({"id": f"point-{i}", "speech": point["label"], "visual": "原画面"}
                         for i, point in enumerate(points, 1))
            parts.append({"id": "closing", "speech": saved["closingText"], "visual": ""})
            edit_id = parts[-2]["id"]
            parts[-2]["pointEvidence"] = [{"label": points[-1]["label"],
                                           "quotes": [{"field": "transcript", "videoId": "v", "quote": "生成时的完整原话。"}]}]
            plan = agent.ChangePlan(segmentIds=[edit_id], instruction="润色最后一个卖点")
            change = agent.PointEdit(speech="按本段证据调整。", visual="调整展示画面")
            with patch.object(agent, "_chat_model", new_callable=AsyncMock), patch.object(agent, "_structured"), \
                 patch.object(agent, "_call", new_callable=AsyncMock, side_effect=[plan, change]) as model_call:
                actual = await agent.rewrite_script({**self.doc, "segments": parts}, "改这句", "", saved,
                                                   {p["id"] for p in parts if p["id"] != edit_id}, AsyncMock())
                self.assertEqual(actual[:-2], parts[:-2])
                self.assertEqual(actual[-1], parts[-1])
                self.assertEqual(actual[-2]["speech"], change.speech)
                self.assertIn("生成时的完整原话。", model_call.await_args.args[1][-1].content)
                self.assertNotIn(points[-1]["evidence"][0]["quote"], model_call.await_args.args[1][-1].content)


if __name__ == "__main__":
    main()