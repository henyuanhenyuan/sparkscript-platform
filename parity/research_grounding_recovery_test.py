"""A local model cannot invent the text used by the source-selection retry."""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))
from app.core.research import grounding as grounding
from app.core.errors import ApiError


class GroundingRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_cross_row_or_rewritten_quotes_retry_using_real_source_choices(self):
        class Model:
            def with_structured_output(self, schema, **kwargs):
                class Invocation:
                    async def ainvoke(self, messages):
                        if schema is grounding.Grounding:
                            return schema(results=[{"index":1,"decision":"replace","phrase":"别的句子里的话"}])
                        data = json.loads(messages[-1].content)
                        choice = next(item["id"] for item in data["options"] if item["text"] == data["label"])
                        return schema(decision="supported", candidate=choice)
                return Invocation()
        source = "这支眉笔不用削。画出来很细。"
        rows = [{"videoId":"v","field":"transcript","quoteStart":source.index(label),"quote":label,"label":label}
                for label in ("不用削", "很细")]
        result = await grounding.ground_mentions(Model(), rows, [{"id":"v","transcript":source}], {"不用削":"不用削","很细":"很细"})
        self.assertEqual([row["label"] for row in result], ["不用削", "很细"])
        self.assertTrue(all(row["quote"] in source for row in result))

    async def test_unknown_source_choice_does_not_approve_a_mention(self):
        class Model:
            def with_structured_output(self, schema, **kwargs):
                class Invocation:
                    async def ainvoke(self, messages):
                        if schema is grounding.Grounding:
                            return schema(results=[{"index":1,"decision":"replace","phrase":"其他视频"}])
                        return schema(decision="supported", candidate=99)
                return Invocation()
        source = "只适合局部涂抹。"
        with self.assertRaises(ApiError):
            await grounding.ground_mentions(Model(), [{"videoId":"v","field":"transcript","quoteStart":0,
                "quote":source,"label":"全脸可用"}], [{"id":"v","transcript":source}], {"全脸可用":"全脸可用"})