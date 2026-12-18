import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from langchain_core.messages import AIMessage

from app.core.research import analysis as research_analysis, model as research_model
from app.core.errors import ApiError


class BriefModel:
    def __init__(self, response):
        self.response = response

    def with_structured_output(self, schema, **kwargs):
        async def respond(messages):
            self.instruction = messages[0].content
            self.evidence = json.loads(messages[-1].content)
            return schema.model_validate(self.response)

        return SimpleNamespace(ainvoke=respond)


def evidence_points():
    return [{"label": "翻盖单手开", "score": 2, "evidence": [
        {"videoId": "dy_1", "quote": "我一只手按开翻盖，另一只手还在拿包。", "field": "transcript",
         "quoteStart": 5, "sliceIndex": 2, "startMs": 2000, "endMs": 2500},
    ]}]


def supported_brief():
    return {"point": 1, "citations": [1], "status": "supported", "missing": "", "audience": "拎包出门的人",
            "scene": "一手拎包想喝水", "problem": "腾不出另一只手开盖", "detail": "用拇指按开翻盖",
            "benefit": "拎着包也能拿起杯子喝水", "speech": "我包还拿在手上，这手拇指一按，盖子就开了。",
            "visual": "中景拍一手拎包，切另一只手的拇指按开杯盖。"}


class ResearchAnalysisQuality(unittest.IsolatedAsyncioTestCase):
    async def test_ranked_point_keeps_exact_quote_and_slice_with_grounded_writing_brief(self):
        points = evidence_points()
        model = BriefModel({"points": [supported_brief()]})
        await research_analysis.enrich_points(model, {"productName": "翻盖水杯", "category": "水杯"}, points)
        brief = points[0]["writingBrief"]
        self.assertEqual(brief["evidenceIndexes"], [0])
        self.assertEqual((brief["problem"], brief["visual"]), ("腾不出另一只手开盖", supported_brief()["visual"]))
        self.assertEqual(points[0]["evidence"], evidence_points()[0]["evidence"])
        self.assertIn(points[0]["evidence"][0]["quote"], json.dumps(model.evidence, ensure_ascii=False))
        self.assertIn("待核实", model.instruction)
        self.assertIn("销量", model.instruction)

    async def test_unsupported_spec_or_unverified_copy_is_never_promoted(self):
        for model_result in (
            supported_brief() | {"speech": "这个杯子容量 850ml。"},
            supported_brief() | {"speech": "这个杯子的翻盖一直保持完好。"},
            supported_brief() | {"detail": "一体式翻盖永远不磨损。"},
            supported_brief() | {"benefit": "不易磨损，持久耐用。"},
            supported_brief() | {"status": "needs_verification", "missing": "缺少容量实标"},
        ):
            with self.subTest(model_result=model_result):
                points = evidence_points()
                await research_analysis.enrich_points(BriefModel({"points": [model_result]}), {}, points)
                brief = points[0]["writingBrief"]
                self.assertEqual(brief["status"], "needs_verification")
                self.assertTrue(brief["missing"])
                self.assertNotIn("speech", brief)
                self.assertNotIn("visual", brief)

    async def test_missing_structured_writing_fields_report_parse_failure(self):
        points = evidence_points()
        model_result = supported_brief()
        model_result.pop("detail")
        model = BriefModel({"points": [model_result]})
        with self.assertRaises(ApiError) as raised:
            await research_analysis.enrich_points(model, {}, points)
        self.assertEqual(raised.exception.details["code"], "model_invalid_output")
        self.assertEqual(points, evidence_points())

    async def test_mismatched_citation_is_retryable_and_does_not_mutate_ranked_points(self):
        points = evidence_points()
        model = BriefModel({"points": [supported_brief() | {"citations": [2]}]})
        with self.assertRaises(ApiError) as raised:
            await research_analysis.enrich_points(model, {}, points)
        self.assertIn("原话", raised.exception.message)
        self.assertEqual(points, evidence_points())

    async def test_timeouts_and_truncated_replies_have_safe_actionable_details(self):
        timeout = SimpleNamespace(ainvoke=AsyncMock(side_effect=httpx.ReadTimeout("private token in upstream error")))
        truncated = SimpleNamespace(ainvoke=AsyncMock(return_value={
            "raw": AIMessage(content='{"secret":"private token', response_metadata={"done_reason": "length"}),
            "parsed": None, "parsing_error": ValueError("private model output"),
        }))
        for Runnable, code in ((timeout, "model_timeout"), (truncated, "model_output_limit")):
            with self.subTest(code=code), self.assertRaises(ApiError) as raised:
                await research_model._call(Runnable, [])
            self.assertEqual(raised.exception.details["code"], code)
            self.assertIn("重试", raised.exception.message)
            self.assertNotIn("private", raised.exception.message + str(raised.exception.details))