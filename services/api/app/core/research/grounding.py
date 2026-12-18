"""Check each proposed selling-point label against the sentence that was actually cited."""
from bisect import bisect_left, bisect_right
import re
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.errors import ApiError
from app.core.research.evidence import SENTENCE_END
from app.core.research.model import _call, _json, _structured, emit


class Verdict(BaseModel):
    index: int = Field(ge=1)
    decision: Literal["supported", "replace", "omit"]
    phrase: str = Field(max_length=80, description="直接从对应原句连续摘录能表达该利益的短语，保留必要条件；omit 可留空")


class Grounding(BaseModel):
    results: list[Verdict]


class SourceNames(BaseModel):
    names: list[str] = Field(max_length=4, description="依据当前原句单独提炼的商品特点或准确同义短语")


class SourceSelection(BaseModel):
    decision: Literal["supported", "replace", "omit"]
    candidate: int = Field(strict=True, ge=0, le=12)


COMMON = re.compile(r"可以|能够|有助于|适合|方便|容易|更加|使用|商品|产品|便于")
NEGATION = re.compile(r"(并非|并不|不具备|无法|不能|不支持|不|未|非)\s*$")


def _related_name(label, text):
    """Look for a shared substantive fragment, ignoring generic benefit wording."""
    raw=COMMON.sub(" ", label.casefold())
    tokens=re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+",raw)
    target=COMMON.sub(" ", text.casefold())
    if len(raw.strip()) >= 8 and raw.strip() not in target:
        sequence={token[i:i+2] for token in tokens for i in range(len(token)-1)}
        if sequence and sum(part in target for part in sequence) * 2 < len(sequence):
            return False
    return any(token in target or any(token[i:i+2] in target for i in range(len(token)-1))
               for token in tokens if len(token)>1)


async def _corroborated(model, label, sentence, phrase):
    # A model can say "supported" while citing a sentence about a different benefit.
    # When there is no common substantive wording, independently name the source with
    # the proposed label withheld. Uncertain abstractions fall back to the original phrase.
    if label in phrase and len(label) <= 5 and len(label) + 2 < len(phrase) <= 20:
        return _include_negation(phrase, sentence)
    if _related_name(label, phrase):
        return label
    suggestion=await _call(_structured(model,SourceNames),[
        SystemMessage(content="只依据所给原句，独立提炼该摘录描述的商品特点。可给出准确的同义短语。"
                      "保留否定与适用条件，没有依据时 names 返回空数组。"),
        HumanMessage(content=_json({"原句":sentence,"摘录":phrase}))])
    if any(_related_name(label, name) for name in suggestion.names):
        return label
    short = next((name for name in suggestion.names if 2 <= len(name) <= 32 and name in phrase), None)
    return _include_negation(short, sentence) if short else phrase.strip("。！？!?，, ")


def _include_negation(phrase, sentence):
    start=sentence.find(phrase)
    prefix=NEGATION.search(sentence[:start])
    return sentence[prefix.start():start+len(phrase)] if prefix else phrase


POLICY = (
    "你负责独立校对。每行给出候选标签和实际引文所在的原句。仅依据同一行原句判断，逐行返回 index。"
    "如果原句明确支持标签，或标签是无新增含义的准确概括，选 supported，同时从该句逐字摘录短语 phrase 作证。"
    "如果标签说的是别的好处、放大事实、丢失否定或适用条件，选 replace，把原句中确实表达商品特点的连续短语直接填入 phrase。"
    "准确的同义概括可保留；需要纠正时优先选用简短完整的原话。phrase 不能改写、拼接或跨句借用，保留必要限定。"
    "若当前行没有可据以命名的商品特点，选 omit。作者的生活习惯、身体状态、日常心情及玩笑，"
    "除非原文明确说明与该商品的使用有关，否则均为 omit。挂商品或进榜单本身不能证明这种联系。"
    "不要用行业常识补证，也不要依据标签反推原句。"
)


def _context(source, ends, start, quote):
    left, right = bisect_right(ends, start), bisect_left(ends, start + len(quote))
    begin = max(ends[left-1] if left else 0, start-180)
    end = min(ends[right] if right < len(ends) else len(source), start+len(quote)+180)
    return source[begin:end].strip()


async def ground_mentions(model, records, videos, aliases, progress=None, *, product=None):
    sources = {v["id"]: v for v in videos}
    boundaries = {}
    cases = {}
    row_keys = []
    for row in records:
        key = (row["videoId"], row["field"])
        source = sources[key[0]][key[1]]
        if key not in boundaries:
            boundaries[key] = [m.end() for m in SENTENCE_END.finditer(source)]
        sentence = _context(source, boundaries[key], row["quoteStart"], row["quote"])
        label = aliases[row["label"]]
        case = (label, sentence, row["quote"])
        cases[case] = None
        row_keys.append(case)

    async def recover(case):
        label, sentence, cited = case
        fragments = [cited, sentence, *re.split(r"[，,。！？!?；;、\s]+", sentence)]
        options = list(dict.fromkeys(
            text.strip() for text in fragments
            if 2 <= len(text.strip()) <= 80 and text.strip() in sentence
        ))[:12]
        if not options and len(sentence.strip()) >= 2:
            cleaned = sentence.strip()
            center = cleaned.find(cited) if cited and cited in cleaned else -1
            if center >= 0:
                win_start = max(0, center - 20)
                options = [cleaned[win_start:win_start + 80].strip()]
            else:
                options = [cleaned[i:i + 80].strip() for i in range(0, min(len(cleaned), 640), 70) if len(cleaned[i:i + 80].strip()) >= 2][:12]
        if not options:
            return None
        messages = [SystemMessage(content=POLICY +
            " 当前只核对这一行。候选片段由系统直接从当前原句摘录，你只选择 candidate 编号，不要重新输出或改写片段。"
            "原句支持标签选 supported；需改为原句中的商品特点选 replace；无可用证据选 omit 且 candidate 为0。"),
            HumanMessage(content=_json({"label":label,"sentence":sentence,
                          "options":[{"id":i,"text":text} for i,text in enumerate(options,1)]}))]
        for attempt in range(2):
            try:
                choice = await _call(_structured(model, SourceSelection), messages)
            except ApiError as exc:
                if exc.status != 502:
                    raise
                if attempt == 0:
                    continue
                break
            if isinstance(choice, SourceSelection):
                if choice.decision == "omit":
                    return None
                if 1 <= choice.candidate <= len(options):
                    phrase = options[choice.candidate-1]
                    qualified = _include_negation(phrase, sentence)
                    contradicted = label in qualified and _include_negation(label, qualified) != label
                    if contradicted or qualified != phrase and qualified not in label:
                        return qualified
                    return await _corroborated(model,label,sentence,qualified) if choice.decision == "supported" else qualified
            messages.append(HumanMessage(content="请只选当前 options 中的有效编号；没有证据则选择 omit 和0。"))
        raise ApiError(502,"卖点名称未能通过逐句原文核对，请重试；已保存的口播原文会保留。", {"code": "model_invalid_output"})

    async def check(batch):
        payload = [{"index":i,"label":label,"sentence":sentence,"cited":quote} for i,(label,sentence,quote) in enumerate(batch,1)]
        messages=[SystemMessage(content=POLICY),HumanMessage(content=_json(payload))]
        if product:
            messages.insert(1, HumanMessage(content="本次核对的商品：" + _json(product)))
        partial_decisions = {}
        for attempt in range(2):
            try:
                result=await _call(_structured(model,Grounding),messages)
            except ApiError as exc:
                if exc.status != 502:
                    raise
                break
            answers={item.index:item for item in result.results}
            if len(answers)==len(result.results) and set(answers)==set(range(1,len(batch)+1)):
                decisions={}
                all_valid = True
                for i, case in enumerate(batch, 1):
                    answer=answers[i]
                    phrase=answer.phrase.strip()
                    if answer.decision == "omit":
                        decisions[case] = None
                    elif phrase and phrase in case[1] and any(c.isalnum() for c in phrase):
                        qualified = _include_negation(phrase, case[1])
                        contradicted = case[0] in qualified and _include_negation(case[0], qualified) != case[0]
                        if contradicted or (qualified != phrase and qualified not in case[0]):
                            decisions[case] = qualified
                        elif answer.decision == "supported":
                            decisions[case] = await _corroborated(model, case[0], case[1], qualified)
                        else:
                            decisions[case] = qualified
                    else:
                        all_valid = False
                partial_decisions.update(decisions)
                if all_valid and len(decisions) == len(batch):
                    cases.update(decisions)
                    return
            if not attempt:
                messages.append(HumanMessage(content="请按输入序号各返回且仅返回一次。每个非 omit 的 phrase 必须逐字符出现在它自己的 sentence 中。"))
        cases.update(partial_decisions)
        unresolved = [case for case in batch if case not in partial_decisions]
        if unresolved:
            await emit(progress, "evidence.ground.retry", count=len(unresolved))
            for case in unresolved:
                cases[case] = await recover(case)

    batch=[]
    size=0
    for case in cases:
        cost=sum(map(len,case))
        if batch and (len(batch)==8 or size+cost>2400):
            await check(batch)
            batch=[]
            size=0
        batch.append(case)
        size+=cost
    if batch:
        await check(batch)
    await emit(progress,"evidence.ground",count=len(cases))
    return [{**row,"label":cases[case]} for row,case in zip(records,row_keys) if cases[case]]