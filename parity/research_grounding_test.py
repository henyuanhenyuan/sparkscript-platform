"""Verify label entailment and per-sentence replacement after synonym merging."""
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/api"))
from app.core.errors import ApiError
from app.core.research.grounding import Grounding, SourceNames, ground_mentions
from app.core.research.analysis import Alias, source_aliases


def model(decide, source_names=()):
    async def answer(messages):
        rows=json.loads(messages[1].content)
        return Grounding(results=[dict(index=row["index"],**decide(row)) for row in rows])
    invocation=AsyncMock(side_effect=answer)
    def adapt(schema,**kwargs):
        if schema is SourceNames:
            return SimpleNamespace(ainvoke=AsyncMock(return_value=SourceNames(names=list(source_names))))
        return SimpleNamespace(ainvoke=invocation)
    return SimpleNamespace(with_structured_output=adapt),invocation


class GroundingTests(unittest.IsolatedAsyncioTestCase):
    def test_only_known_consistent_aliases_enter_grounding(self):
        labels={"易推开","好晕开","好推开","少量取用"}
        proposals=[Alias(label=a,canonical=b) for a,b in [("易推开","好晕开"),("好晕开","好推开"),
                   ("少量取用","容易清洗"),("陌生称呼","好推开")]]
        self.assertEqual(source_aliases(labels,proposals),{"易推开":"好推开","好晕开":"好推开","好推开":"好推开","少量取用":"少量取用"})
    async def test_bad_alias_replaced_by_exact_phrase_and_accurate_paraphrase_kept(self):
        source="指腹轻推就能晕染均匀。小刷头每次只取很少的量。"
        clips=[("轻推","晕染均匀"),("取量","每次只取很少的量")]
        rows=[dict(videoId="v",field="description",quoteStart=source.index(q),quote=q,label=l) for l,q in clips]
        m,call=model(lambda r: dict(decision="replace",phrase="晕染均匀") if r["label"]=="容易清洗"
                     else dict(decision="supported",phrase="每次只取很少的量"),source_names=["便于控量"])
        grounded=await ground_mentions(m,rows*2,[dict(id="v",description=source)],{"轻推":"容易清洗","取量":"便于控量"})
        self.assertEqual([r["label"] for r in grounded],["晕染均匀","便于控量"]*2)
        self.assertEqual(len(json.loads(call.await_args.args[0][1].content)),2)

    async def test_other_sentence_cannot_supply_the_anchor(self):
        source="只适合局部涂抹。小刷头方便携带。"
        record=dict(videoId="v",field="description",quoteStart=0,quote="只适合局部",label="全脸可用")
        m,call=model(lambda r:dict(decision="replace",phrase="方便携带"))
        with self.assertRaises(ApiError):
            await ground_mentions(m,[record],[dict(id="v",description=source)],{"全脸可用":"全脸可用"})
        self.assertEqual(call.await_count,4)
        m,_=model(lambda r:dict(decision="replace",phrase="只适合局部涂抹"))
        rows=await ground_mentions(m,[record],[dict(id="v",description=source)],{"全脸可用":"全脸可用"})
        self.assertEqual(rows[0]["label"],"只适合局部涂抹")

    async def test_false_confirmation_uses_source_phrase_and_keeps_original_negation(self):
        for label,source,phrase,expected in [("容易清洗","轻轻一推就能晕染均匀。","晕染均匀","晕染均匀"),
                                             ("防水","这款不防水。","防水","不防水"),
                                             ("防水","这款不防水。","不防水","不防水")]:
            with self.subTest(label=label,phrase=phrase):
                record=dict(videoId="v",field="description",quoteStart=0,quote=source,label=label)
                m,_=model(lambda r:dict(decision="supported",phrase=phrase),source_names=["易晕染"])
                grounded=await ground_mentions(m,[record],[dict(id="v",description=source)],{label:label})
                self.assertEqual(grounded[0]["label"],expected)


if __name__=="__main__":unittest.main()