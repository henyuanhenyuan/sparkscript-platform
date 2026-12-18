"""A malformed long alias response is retried using bounded label indices."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))
from app.core.research import analysis as analysis
from app.core.errors import ApiError


class AliasRecovery(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_name_objects_do_not_block_a_valid_indexed_alias_response(self):
        class Model:
            def with_structured_output(self, schema, **kwargs):
                class Invocation:
                    async def ainvoke(self, messages):
                        if schema is analysis.Aliases: raise ApiError(502, "Malformed repeated name objects")
                        return schema(canonical=[1, 1, 3, 3])
                return Invocation()
        result = await analysis.merge_aliases(Model(), ["免削", "不用削", "防水", "不怕水"])
        self.assertEqual(result, {"免削":"免削", "不用削":"免削", "防水":"防水", "不怕水":"防水"})

    async def test_invalid_or_incomplete_indexed_choices_are_rejected(self):
        for choices in ([1], [1, 99], [0, 1]):
            class Model:
                def with_structured_output(self, schema, **kwargs):
                    class Invocation:
                        async def ainvoke(self, messages):
                            if schema is analysis.Aliases: raise ApiError(502, "Malformed aliases")
                            return schema(canonical=choices)
                    return Invocation()
            with self.subTest(choices=choices), self.assertRaises(ApiError):
                await analysis.merge_aliases(Model(), ["免削", "防水"])