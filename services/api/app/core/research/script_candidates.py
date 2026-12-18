"""Generate, rewrite and adopt complete script candidates from every selected benchmark."""

from __future__ import annotations

import asyncio
import json
import uuid
from pathlib import Path

from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core import rbac
from app.core.research import store as store
from app.core.ai_drafts import SYSTEM_PROMPT
from app.core.scripts.benchmark import SENTENCE
from app.core.errors import ApiError
from app.core.memories import memories_for_script
from app.core.research.model import Progress, _call, _json, _structured, emit
from app.core.review_decisions import recent_rejections
from app.core.skills_runtime import skills_prompt
from app.core.scripts.standard_quality import check_claims, production_prompt, repeats, repeated_phrase
from app.core.scripts.writing_references import (
    WRITING_GUIDANCE,
    allowed_libraries,
    drafting_sources,
    prompt_references,
    receipt,
    search_sources,
)

DEFAULT_CANDIDATE_COUNT = 3
MIN_CANDIDATE_COUNT = 1
MAX_CANDIDATE_COUNT = 5
TRANSCRIPT_LIMIT = 1800
TRANSCRIPT_TOTAL = 5400
STANDARD_CATALOG = Path(__file__).resolve().parents[2] / "standard_scripts" / "catalog.json"
REFERENCE_CATALOG = Path(__file__).resolve().parents[2] / "standard_scripts" / "reference_catalog.json"
MIN_TOTAL_SPEECH = 380
MIN_POINT_SPEECH = 20
MIN_EDGE_SPEECH = 20


def creator_mode(task: dict) -> str:
    return "ai" if task.get("creatorMode") == "ai" else "library"


def ai_creator(task: dict) -> dict | None:
    value = task.get("aiCreator")
    if not isinstance(value, dict):
        return None
    if not str(value.get("name") or "").strip() or not str(value.get("style") or "").strip():
        return None
    return value


def creator_name(task: dict) -> str:
    if creator_mode(task) == "ai":
        profile = ai_creator(task) or {}
        return str(profile.get("name") or "AI 虚拟达人")
    return task.get("creatorName") or task.get("creator") or "未指定达人"


def creator_style_tags(task: dict) -> list[str]:
    if creator_mode(task) == "ai":
        profile = ai_creator(task) or {}
        selected = profile.get("selectedTags")
        tags = selected if isinstance(selected, list) else profile.get("tags") or []
        return [str(tag) for tag in tags if str(tag).strip()]
    return [t.get("label") for t in task.get("creatorStyleTags") or []
            if isinstance(t, dict) and t.get("source") in ("manual", "ai") and t.get("label")]


class SegmentCopy(BaseModel):
    speech: str = Field(min_length=1, max_length=12000)
    visual: str = Field(default="", max_length=6000)


def candidate_count(task: dict) -> int:
    try:
        value = int(task.get("scriptCandidateCount") or DEFAULT_CANDIDATE_COUNT)
    except (TypeError, ValueError):
        value = DEFAULT_CANDIDATE_COUNT
    return max(MIN_CANDIDATE_COUNT, min(MAX_CANDIDATE_COUNT, value))


def candidate_batch(task: dict) -> dict | None:
    batch = task.get("scriptCandidateBatch")
    return batch if isinstance(batch, dict) and isinstance(batch.get("candidates"), list) else None


def selected_candidate_benchmarks(task: dict) -> list[dict]:
    accepted = list(dict.fromkeys(task.get("acceptedIds") or []))
    chosen = set(task["generationBenchmarkIds"]) if task.get("generationBenchmarkIds") is not None else None
    ids = accepted if chosen is None else [vid for vid in accepted if vid in chosen]
    by_id = {v["id"]: v for v in task.get("benchmarks") or []}
    if any(vid not in by_id for vid in ids):
        raise ApiError(409, "对标队列发生变化，请重新筛选。")
    if not ids:
        raise ApiError(409, "请先选择至少一条本次生成使用的对标。")
    return [by_id[vid] for vid in ids]


def _points_with_quotes(task: dict) -> list[dict]:
    from app.core.research.rankings import analysis_videos

    ranked = (task.get("points") or [])[:3]
    if len(ranked) != 3:
        raise ApiError(409, "脚本候选需要排名前三的三条商品卖点。")
    originals = {v["id"]: v for v in analysis_videos(task)}
    points = []
    for point in ranked:
        quotes = []
        evidence = []
        for entry in point.get("evidence") or []:
            quote = entry.get("quote")
            source = originals.get(entry.get("videoId"))
            if (entry.get("field") == "transcript" and isinstance(quote, str) and quote.strip()
                    and source and quote in (source.get("transcript") or "")):
                quotes.append(quote)
                evidence.append({"videoId": entry.get("videoId"), "quote": quote})
        if not quotes or not point.get("label"):
            raise ApiError(409, "本稿采用的卖点需要逐条对应百应原文证据。")
        deduped = []
        seen = set()
        for entry in evidence:
            key = (entry["videoId"], entry["quote"])
            if key not in seen:
                seen.add(key)
                deduped.append(entry)
        points.append({
            "label": point["label"],
            "quotes": list(dict.fromkeys(quotes))[:3],
            "evidence": deduped[:3],
            "writingBrief": point.get("writingBrief") if (point.get("writingBrief") or {}).get("status") == "supported" else None,
        })
    return points


def validate_candidate_inputs(task: dict) -> None:
    selected_candidate_benchmarks(task)
    _points_with_quotes(task)


def _segment_plan(points: list[dict]) -> list[dict]:
    plan = [
        {
            "id": "opening-hook",
            "label": "开头 · 场景钩子",
            "role": "opening",
            "pointIndex": None,
            "minimum": 1,
            "beats": [
                "写开头第一句：用一个具体使用场景、痛点或结果钩子，直接说给目标人群听。",
                "写开头第二句：描述常见做法或替代品的不足，为产品出场做铺垫，不要提竞品品牌。",
            ],
        },
        {
            "id": "opening-product",
            "label": "开头 · 产品亮相",
            "role": "opening",
            "pointIndex": None,
            "minimum": 1,
            "beats": [
                "写开头第三句：点出本商品名称和一个具体使用动作，让产品自然入镜，不要描述外观。",
                "写开头第四句：只写一个可核对的外观、质地或包装细节，不要重复上一句的动作和效果。",
            ],
        },
        {
            "id": "opening-context",
            "label": "开头 · 人群场景",
            "role": "opening",
            "pointIndex": None,
            "minimum": 1,
            "beats": [
                "写开头第五句：补充目标人群或使用时机，让目标观众对号入座。",
                "写开头第六句：用一句短话把观众的注意力带到接下来的实际使用，不要提前讲卖点。",
            ],
        },
    ]
    for index, point in enumerate(points, 1):
        brief = point.get("writingBrief") or {}
        benefit = str(brief.get("benefit") or "").strip()
        audience = str(brief.get("audience") or "").strip()
        detail = str(brief.get("detail") or "").strip()
        plan.append({
            "id": f"point-{index}",
            "label": f"塑品卖点{index}",
            "role": "point",
            "pointIndex": index - 1,
            "minimum": 1,
            "beats": [
                f"写第 {index} 个卖点（{point['label']}）的第一句：具体动作，手怎么拿、落在哪个部位、怎么涂/画/用。",
                f"写第 {index} 个卖点（{point['label']}）的第二句：使用后的可见结果或前后对比，优先逐字使用本段证据原话"
                + (f"（本段卖点：{benefit}）" if benefit else "")
                + "，不要写证据之外的功效。",
                f"写第 {index} 个卖点（{point['label']}）的第三句：适合的人群或使用场合"
                + (f"（参考：{audience}）" if audience else "")
                + "，不要写新的功效。",
                f"写第 {index} 个卖点（{point['label']}）的第四句：一个容易忽略的使用细节、适用部位或场景"
                + (f"（参考细节：{detail}）" if detail else "")
                + "，不要写新的功效。",
            ],
        })
    plan.extend([
        {
            "id": "closing-fit",
            "label": "结尾 · 适合人群",
            "role": "closing",
            "pointIndex": None,
            "minimum": 1,
            "beats": [
                "写结尾第一句：说适合谁、什么肤质/发质/场景。",
                "写结尾第二句：说适合的使用场合或搭配，让观众知道什么时候用。",
            ],
        },
        {
            "id": "closing-summary",
            "label": "结尾 · 整体总结",
            "role": "closing",
            "pointIndex": None,
            "minimum": 1,
            "beats": [
                "写结尾第三句：总结使用后的整体状态或最值得的一点，只写证据支持的结果。",
                "写结尾第四句：补一句使用建议或提醒，帮助观众马上照做。",
            ],
        },
        {
            "id": "closing-cta",
            "label": "结尾 · 行动号召",
            "role": "closing",
            "pointIndex": None,
            "minimum": 1,
            "beats": [
                "写结尾第五句：给一个自然的下一步行动或号召。",
                "写结尾第六句：用一句自然的话收住，不要编造库存、价格、活动或时效信息。",
            ],
        },
    ])
    return [{**item, "position": position} for position, item in enumerate(plan)]


def validate_candidate_segments(segments: list[dict], points: list[dict], *,
                                plan: list[dict] | None = None,
                                previous: list[list[dict]] | None = None) -> None:
    plan = plan or _segment_plan(points)
    if len(segments) != len(plan):
        raise ApiError(502, "脚本候选的段落不完整，请重试。")
    all_quotes = "\n".join(quote for point in points for quote in point["quotes"])
    prior_sentences: list[str] = []
    for index, (part, spec) in enumerate(zip(segments, plan)):
        speech = part["speech"]
        if production_prompt(speech):
            raise ApiError(502, f"第 {index + 1} 段写成了镜头指令或占位内容。")
        sentences = _sentences(speech)
        if repeats(speech, prior_sentences) or any(repeats(sentence, prior_sentences)
                                                   for sentence in sentences):
            raise ApiError(502, f"第 {index + 1} 段和本稿前面的口播重复。")
        seen = list(prior_sentences)
        for sentence in sentences:
            if repeated_phrase(sentence, seen):
                raise ApiError(502, f"第 {index + 1} 段和本稿前面的口播有较长的相同片段，请换一个说法。")
            seen.append(sentence)
        minimum = MIN_POINT_SPEECH if spec["role"] == "point" else MIN_EDGE_SPEECH
        if len(speech) < minimum:
            raise ApiError(502, f"第 {index + 1} 段内容过于单薄，请补足具体动作、使用部位和可见结果。")
        proof = all_quotes
        if spec["pointIndex"] is not None:
            proof = "\n".join(points[spec["pointIndex"]]["quotes"])
        check_claims(speech + "\n" + part.get("visual", ""), _proof_with_variants(proof))
        prior_sentences.extend(_sentences(speech))
    if sum(len(part["speech"]) for part in segments) < MIN_TOTAL_SPEECH:
        raise ApiError(502, "整稿口播过于单薄，请把各段内容写足后再提交。")
    if previous:
        own = (segments[0]["speech"], segments[-1]["speech"])
        for old in previous:
            if not old:
                continue
            if repeats(own[0], [old[0]["speech"]]) or repeats(own[1], [old[-1]["speech"]]):
                raise ApiError(502, "这份候选的开头和结尾和已有候选过于相似。")


def _candidate_title(task: dict, index: int) -> str:
    creator = str(task.get("creator") or creator_name(task))
    product = task.get("productName") or task.get("product") or task.get("category") or "产品"
    return f"{product} · {creator} · 候选 {index}"[:160]


async def _candidate_model():
    from app.core.model_settings import effective_llm_config
    from app.core.research.model import _chat_model, _ollama_chat
    from app.core.research.model_selection import active_mode

    if await active_mode() == "test":
        config = await effective_llm_config()
        if config.get("provider") == "ollama" and config.get("baseUrl") and config.get("chatModel"):
            return _ollama_chat(config, context=16384, output_limit=4096)
    return await _chat_model()


def rank_hooks(task: dict, rows: list[dict]) -> list[dict]:
    """Pick hooks by category and selling-point words when no benchmark pins one."""
    category = str(task.get("category") or "").strip()
    labels = [str(point.get("label") or "").strip() for point in task.get("points") or []][:3]
    terms = [term for term in [category, *labels] if term]
    scored = []
    for row in rows:
        try:
            payload = json.loads(row.get("payload") or "{}")
        except (TypeError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        haystack = " ".join(str(payload.get(key) or "") for key in
                            ("title", "category", "openingText", "visualNotes", "whyItWorks", "sourceProduct"))
        score = sum(1 for term in terms if term and term in haystack)
        if category and payload.get("category") == category:
            score += 5
        if score:
            scored.append((score, row, payload))
    scored.sort(key=lambda item: (-item[0], str(item[1].get("title") or "")))
    return scored[:3]


async def _hooks(task: dict, benchmarks: list[dict]) -> list[dict]:
    ids = [str(v.get("hookLibraryId")) for v in benchmarks if v.get("hookLibraryId")]
    try:
        async with store.session_factory() as session:
            if ids:
                placeholders = ", ".join(f":hook{index}" for index in range(len(ids)))
                params = {f"hook{index}": value for index, value in enumerate(ids)}
                rows = (await session.execute(text(
                    f"SELECT title,status,payload FROM hooks WHERE id IN ({placeholders}) "
                    "AND status <> 'archived'"
                ), params)).mappings().all()
                picked = [(0, row, None) for row in rows]
            else:
                rows = (await session.execute(text(
                    "SELECT title,status,payload FROM hooks WHERE status IN ('ready','pending') "
                    "ORDER BY updated_at DESC LIMIT 100"
                ))).mappings().all()
                picked = rank_hooks(task, [dict(row) for row in rows])
    except Exception:  # noqa: BLE001 - hooks are optional
        return []
    hooks = []
    for _score, row, payload in picked:
        try:
            payload = payload or json.loads(row["payload"] or "{}")
        except (TypeError, json.JSONDecodeError):
            payload = {}
        hooks.append({
            "title": row["title"],
            "status": row["status"],
            "openingText": str(payload.get("openingText") or "")[:1000],
            "visualNotes": str(payload.get("visualNotes") or "")[:500],
            "whyItWorks": str(payload.get("whyItWorks") or "")[:500],
        })
    return hooks


def _standard_excerpt(script: dict, limit: int = 2800) -> str:
    lines = []
    for line in script.get("lines") or []:
        if not isinstance(line, dict):
            continue
        speech = str(line.get("speech") or "").strip()
        direction = str(line.get("direction") or "").strip()
        if not speech and not direction:
            continue
        section = str(line.get("section") or "").strip()
        item = f"[{section}] 口播：{speech}" if speech else f"[{section}]"
        if direction:
            item += f"；画面：{direction}"
        lines.append(item)
    return "\n".join(lines)[:limit]


CATEGORY_TERMS = {
    "彩妆": ("眉笔", "口红", "唇釉", "唇泥", "唇膏", "腮红", "高光", "眼影", "底妆",
             "遮瑕", "粉底", "粉饼", "妆前", "睫毛", "眼线", "修容", "彩妆", "美妆"),
    "护肤": ("面膜", "眼膜", "水乳", "精华", "面霜", "洁面", "防晒", "卸妆", "护肤"),
    "个护": ("干发帽", "洗发", "护发", "身体乳", "沐浴", "个护"),
}

SUBCATEGORY_TERMS = {
    "底妆": ("粉底", "气垫", "遮瑕", "粉饼", "妆前", "隔离", "定妆", "散粉"),
    "高光": ("高光", "修容"),
    "口红": ("口红", "唇釉", "唇膏", "唇泥"),
    "眉笔": ("眉笔", "眉粉", "眉形", "画眉", "眉毛", "眉头", "眉尾", "毛流"),
    "面膜": ("面膜", "泥膜", "眼膜"),
    "防晒": ("防晒",),
    "护肤": ("水乳", "精华", "面霜", "洁面", "卸妆"),
}


def _category_groups(value: str) -> set[str]:
    return {group for group, terms in CATEGORY_TERMS.items() if any(term in value for term in terms)}


def _script_groups(script: dict) -> set[str]:
    explicit = str(script.get("category") or "")
    if explicit:
        return _category_groups(explicit)
    return _category_groups(" ".join(str(script.get(key) or "") for key in ("title", "product")))


def _speech_chars(script: dict) -> int:
    return sum(len(str(line.get("speech") or ""))
               for line in script.get("lines") or [] if isinstance(line, dict))


from functools import lru_cache


@lru_cache(maxsize=1)
def _reference_catalog() -> tuple[dict, ...]:
    scripts = []
    for path in (STANDARD_CATALOG, REFERENCE_CATALOG):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, list):
            scripts.extend(item for item in data if isinstance(item, dict))
    return tuple(scripts)


def _standard_examples(task: dict) -> list[dict]:
    catalog = _reference_catalog()
    if not catalog:
        return []
    product = str(task.get("productName") or "")
    category = str(task.get("category") or "")
    creator = str(task.get("creatorName") or task.get("creator") or "")
    terms = [term for term in (product, category, creator) if term]
    groups = _category_groups(f"{product} {category}")

    def score(script: dict) -> tuple[int, int]:
        haystack = " ".join(str(script.get(key) or "")
                            for key in ("title", "product", "creator", "document", "category"))
        value = sum(2 for term in terms if term in haystack)
        if product and product in haystack:
            value += 10
        if groups and _script_groups(script) & groups:
            value += 5
        if any(term in haystack for term in SUBCATEGORY_TERMS.get(category, ())):
            value += 15
        if creator and creator in haystack:
            value += 4
        value += min(_speech_chars(script) // 100, 8)
        return value, _speech_chars(script)

    ranked = sorted(catalog, key=score, reverse=True)
    selected = []
    documents = set()
    for script in ranked:
        if _speech_chars(script) < 40:
            continue
        document = script.get("document")
        if document in documents:
            continue
        haystack = " ".join(str(script.get(key) or "")
                            for key in ("title", "product", "creator", "document", "category"))
        relevant = bool(groups and _script_groups(script) & groups) or bool(product and product in haystack)
        if selected and groups and not relevant:
            continue
        documents.add(document)
        selected.append(script)
        if len(selected) == 2:
            break
    return [{
        "id": script.get("id"),
        "title": script.get("title"),
        "product": script.get("product"),
        "creator": script.get("creator"),
        "document": script.get("document"),
        "excerpt": _standard_excerpt(script),
        "sentences": [str(line.get("speech") or "").strip()
                      for line in script.get("lines") or []
                      if isinstance(line, dict) and str(line.get("speech") or "").strip()],
        "lines": [{"section": str(line.get("section") or "").strip(),
                   "speech": str(line.get("speech") or "").strip(),
                   "direction": str(line.get("direction") or "").strip()}
                  for line in script.get("lines") or []
                  if isinstance(line, dict) and (line.get("speech") or line.get("direction"))],
    } for script in selected]


async def _creator_style(task: dict) -> str:
    if creator_mode(task) == "ai":
        return str((ai_creator(task) or {}).get("style") or "")
    creator_id = task.get("creatorId")
    if not creator_id:
        return ""
    try:
        async with store.session_factory() as session:
            row = (await session.execute(text(
                "SELECT payload FROM creators WHERE id=:id AND status='active'"
            ), {"id": creator_id})).mappings().first()
    except Exception:  # noqa: BLE001 - style is optional
        return ""
    if not row:
        return ""
    profile = row["payload"]
    if isinstance(profile, str):
        try:
            profile = json.loads(profile)
        except ValueError:
            return ""
    if not isinstance(profile, dict):
        return ""
    return str(profile.get("style") or "")[:1200]


def _task_video_style(task: dict) -> list[dict]:
    from app.core.research.rankings import analysis_videos

    result = []
    for video in analysis_videos(task):
        speech = video.get("speech") or {}
        text = str(video.get("transcript") or "").strip()
        if not text:
            text = "\n".join(str(line.get("text") or "") for line in speech.get("slices") or []).strip()
        if not text:
            continue
        result.append({"title": str(video.get("title") or "")[:120], "transcript": text[:500]})
        if len(result) >= 2:
            break
    return result


def _source_frames(task: dict) -> list[dict]:
    from app.core.research.rankings import analysis_videos

    videos = [*(task.get("benchmarks") or []), *analysis_videos(task)]
    result = []
    seen = set()
    for video in videos:
        if not isinstance(video, dict) or not video.get("id") or video["id"] in seen:
            continue
        slices = [line for line in (video.get("speech") or {}).get("slices") or []
                  if isinstance(line, dict) and line.get("hasFrame") and isinstance(line.get("index"), int)]
        if not slices:
            continue
        seen.add(video["id"])
        result.append({**video, "slices": slices})
    return result


async def _materials(task: dict, user) -> dict:
    benchmarks = selected_candidate_benchmarks(task)
    points = _points_with_quotes(task)
    mode = creator_mode(task)
    if mode == "ai" and ai_creator(task) is None:
        raise ApiError(409, "请先生成 AI 达人风格，再生成脚本候选。")
    creator = creator_name(task)
    product = task.get("productName") or task.get("category") or ""
    permissions = await rbac.permissions_for(user.id)
    allowed = allowed_libraries(permissions)
    benchmark_scope = (
        benchmarks[0]["id"],
        benchmarks[0].get("url") or "",
        "" if mode == "ai" else (task.get("creatorId") or ""),
    )
    query = " ".join(filter(None, [task.get("category"), product, creator, points[0]["label"]]))[:200]
    async def search_library(library):
        try:
            return library, await search_sources(library, query, allowed, product, creator, benchmark_scope)
        except Exception:  # noqa: BLE001 - knowledge is optional, never block generation
            return library, []

    library_refs: dict = {}
    for library, rows in await asyncio.gather(*(search_library(item) for item in allowed)):
        for row in rows:
            key = (library, row.get("sourceId") or row.get("id"))
            library_refs.setdefault(key, row)
    references = drafting_sources(library_refs.values())
    negative = await recent_rejections(limit=6, target_id=task.get("id"))
    memories = await memories_for_script(product, creator)
    facts = task.get("facts") if isinstance(task.get("facts"), dict) else {}
    transcript_limit = max(600, min(TRANSCRIPT_LIMIT, TRANSCRIPT_TOTAL // max(1, len(benchmarks))))
    standards = _standard_examples(task)
    return {
        "product": product,
        "category": task.get("category"),
        "creatorMode": mode,
        "creator": creator,
        "creatorStyle": await _creator_style(task),
        "creatorStyleTags": creator_style_tags(task),
        "benchmarks": [{
            "id": v["id"],
            "title": str(v.get("title") or "")[:240],
            "url": v.get("url"),
            "matchReason": str(v.get("matchReason") or v.get("similarityEvidence") or "")[:600],
            "transcript": str(v.get("transcript") or "")[:transcript_limit],
            "productCards": [{"title": c.get("title"), "url": c.get("url")} for c in (v.get("productCards") or [])[:3]],
        } for v in benchmarks],
        "points": points,
        "facts": [str(item)[:1000] for item in facts.get("evidenceUrls") or []],
        "memories": [{"title": item.get("title"), "content": str(item.get("content") or "")[:1000]}
                     for item in memories],
        "hooks": await _hooks(task, benchmarks),
        "knowledgeReferences": [receipt(row) for row in library_refs.values()],
        "writingReferences": [receipt(row) for row in references],
        "_writingPromptReferences": prompt_references(references),
        "standardExamples": [{key: value for key, value in script.items()
                              if key not in ("sentences", "lines")}
                             for script in standards],
        "standardSentences": [sentence for script in standards for sentence in script["sentences"]],
        "_referenceLines": [{"scriptId": script["id"], "title": script["title"],
                             "document": script["document"], **line}
                            for script in standards for line in script["lines"]],
        "taskId": task["id"],
        "taskVideoStyle": _task_video_style(task),
        "_sourceFrames": _source_frames(task),
        "avoidRepeating": [str(item.get("reason") or "")[:500] for item in negative],
        "plan": [{"library": library, "query": query} for library in allowed],
    }


def _reference_for_segment(materials: dict, spec: dict) -> list[dict]:
    lines = materials.get("_referenceLines") or []
    if not lines:
        return []
    if spec["role"] == "opening":
        matched = [line for line in lines if line.get("section") == "开头"]
        return (matched or lines)[:2]
    if spec["role"] == "closing":
        matched = [line for line in lines if line.get("section") == "结尾"]
        return (matched or lines[-2:])[:2]
    body = [line for line in lines if line.get("section") == "正文"]
    pool = body or (lines[1:-1] if len(lines) > 2 else lines)
    per = max(1, len(pool) // 3)
    start = spec["pointIndex"] * per
    return (pool[start:start + per] or pool)[:2]


def _micro_instruction(materials: dict, spec: dict, beat: str, *,
                       old_text: str = "", reason: str = "", feedback: str = "",
                       previous: list[list[dict]] | None = None) -> str:
    point = materials["points"][spec["pointIndex"]] if spec["pointIndex"] is not None else None
    instruction = (
        beat
        + "只写一句中文口播，28–55 字，像真人直接说出来的话；不要写成卖点标题、分镜指令或一句泛泛推荐。"
        + "同时给一句画面，写与这句口播同时发生的手部动作、部位和取景。"
        + "口播是直接念给观众听的话，不要描述画面、镜头、屏幕上的字样或观众能看到什么。"
        + "提到本商品时使用材料里的本商品名称；转写里的错别字、口头碎片和语病不要照抄，用自己的话表达。"
        + "材料里的现成标准脚本只学段落密度、动作拆解和口播/画面配合，不要照抄商品事实、原句、价格或活动。"
        + "不要写本段证据里没有的功效、价格、比较或商品表现；结果句只写动作后直接可见的样子。"
        + "只能写本商品和材料里出现的品类、工具与步骤，不要写眉笔、口红、面膜等其它品类。"
        + "只返回 JSON：{\"speech\":\"\",\"visual\":\"\"}。"
    )
    if spec["role"] == "opening":
        instruction += "这是开头段，先让观众停下来，不要写成产品说明书。"
    elif spec["role"] == "closing":
        instruction += "这是结尾段，不要提出新的卖点或证据之外的结论。"
    else:
        instruction += "这是正文卖点段，句子要落在具体动作和画面能拍到的结果上。"
    if materials.get("creatorStyle"):
        instruction += ("达人风格原文：" + str(materials["creatorStyle"])[:600]
                        + "。语气、讲解方式和节奏要贴这个风格；风格原文只作表达参考，不是商品事实。")
    video_style = materials.get("taskVideoStyle") or []
    if video_style:
        instruction += ("本任务搜索视频的口播表达（只学语气和节奏，不要照抄原句或商品事实）："
                        + " / ".join(str(item.get("transcript") or "")[:180] for item in video_style))
    references = _reference_for_segment(materials, spec)
    snippets = []
    for line in references:
        item = "口播：" + line["speech"] if line.get("speech") else ""
        if line.get("direction"):
            item += ("；" if item else "") + "画面：" + line["direction"]
        if item:
            snippets.append(item)
    if snippets:
        instruction += ("资料脚本里相近段落的写法（只学动作拆解和声画配合，不照抄商品事实或原句）："
                        + " / ".join(snippets)[:600])
    kb_refs = materials.get("_writingPromptReferences") or []
    if kb_refs:
        instruction += ("知识库写稿参考（仅作语气、结构与避坑参考，不编造商品事实）："
                        + _json(kb_refs[:4])[:1200])
    if point:
        instruction += "本段卖点：" + _json(point)
        if point.get("quotes"):
            instruction += "本段证据原话：" + " / ".join(point["quotes"][:3])
            instruction += "效果词请逐字使用证据中的说法（如‘不会掉色’‘防水又防汗’），不要改写成‘不脱妆’等词。"
    if reason.strip():
        instruction += "本次重写原因：" + reason.strip()[:600]
    if feedback.strip():
        instruction += "整段上一次不合格：" + feedback.strip()[:300] + "。这一句必须换一个信息点，不要重复前面段落。"
    if old_text:
        instruction += ("上一版这一段只用来定位问题，不要照抄；重写原因和本轮要求优先。上一版这一段："
                        + old_text[:2000])
    if previous:
        similar = [old[spec["position"]]["speech"] for old in previous
                   if len(old) > spec["position"] and old[spec["position"]].get("speech")]
        if similar:
            instruction += "已有候选的同类段落（不要相似）：" + " / ".join(item[:160] for item in similar[:3])
    return instruction + WRITING_GUIDANCE


def _sentences(text: str) -> list[str]:
    return [match.group().strip() for match in SENTENCE.finditer(text or "") if match.group().strip()]


def _copied(sentence: str, references: list[str]) -> bool:
    text = str(sentence or "").strip("，。！？；、 ")
    if len(text) < 6:
        return False
    return any(reference and len(reference) >= 6 and (reference in sentence or text in reference)
               for reference in references)


FALLBACK_SENTENCES = {
    "opening-hook": [
        "画眉时线条总是不够细？先看看这支笔的实际表现。",
        "想要自然的毛流感，普通眉笔画出来往往太粗。",
        "每次画眉都卡在眉尾？这支笔可能更适合细画。",
    ],
    "opening-product": [
        "这支眉笔的笔尖很细，适合一根一根补眉毛。",
        "笔杆拿在手里轻巧，画眉时更容易控制落点。",
        "这支眉笔的笔尖偏细，画眉尾时更好收住。",
    ],
    "opening-context": [
        "想画自然眉形的姐妹，可以接着看实际画法。",
        "平时爱化妆又怕画粗的，可以看看后面的演示。",
        "日常通勤想快速画眉的，这支用起来比较省事。",
    ],
    "point": [
        "用笔尖顺着眉形补几笔，把空缺的位置填完整。",
        "画完后对照两侧眉形，哪里空就轻轻补一下。",
        "眉头位置下笔轻一点，眉尾顺着方向带出去。",
        "每次少取一点，分几次叠上去更好控制。",
        "笔尖立起来画眉头，放平一点画眉尾。",
        "画之前先把眉毛梳顺，再顺着毛流补线条。",
        "从眉头往眉尾慢慢带，手腕放松更容易控制。",
        "两边画完对照一下，哪边空就再补几笔。",
        "先定眉形轮廓，再在空缺处补细线。",
        "画的时候别来回蹭，一笔一笔往前推。",
        "最后用刷子顺一下，把多余的粉扫掉。",
    ],
    "closing-fit": [
        "适合日常通勤或约会时想画自然眉形的人。",
        "喜欢细线条眉形的姐妹，可以试试这种画法。",
    ],
    "closing-summary": [
        "画完顺手理一下眉尾，整体看起来会更干净。",
        "最后检查一下两侧眉形，对称了就可以收尾。",
    ],
    "closing-cta": [
        "喜欢这种自然眉形的姐妹，可以试试这支眉笔。",
        "想画细一点眉尾的，不妨从这支开始。",
        "日常画眉需要细笔尖的，可以看看这支。",
        "如果你也在找好控制的眉笔，这支可以试试。",
        "想试试这种画法的，可以点开看看。",
        "喜欢自然眉形的，别错过这支。",
    ],
}


GENERIC_FALLBACKS = {
    "opening-hook": ["换季上妆总卡粉斑驳？先看看这次的实际演示。",
                     "想要更服帖的妆效，先看看这款产品的实际表现。"],
    "opening-product": ["这就是本次要试的产品，跟着镜头看一遍实际用法。",
                        "先把产品拿出来，接下来看具体的使用步骤。"],
    "opening-context": ["有同样困扰的姐妹，可以接着看后面的实际演示。",
                        "日常想快速上妆的，可以看看接下来的步骤。"],
    "point": ["取少量涂在需要的位置，轻轻拍开看实际效果。",
              "少量多次叠加，更容易控制用量和妆感。",
              "顺着需要修饰的位置轻轻带过，再看贴合度。",
              "用手指把边缘拍开，妆感会更自然一些。"],
    "closing-fit": ["适合日常通勤或出门前想快速上妆的人。",
                    "喜欢自然妆效的姐妹，可以按这个步骤试试。"],
    "closing-summary": ["整体妆感自然，步骤也不复杂。",
                        "按这个顺序上妆，日常出门更省事。"],
    "closing-cta": ["想试试的姐妹，可以点开链接看看。",
                    "有需要的姐妹，可以去看看实际到手的样子。"],
}


def _fallback_options(spec: dict, materials: dict) -> list[str]:
    product = str(materials.get("product") or "")
    points = materials.get("points") or []
    point = (points[spec["pointIndex"]] if spec["pointIndex"] is not None
             and spec["pointIndex"] < len(points) else None)
    brief = (point or {}).get("writingBrief") or {}
    first = (points[0].get("writingBrief") or {}) if points else {}
    options: list[str] = []
    if spec["role"] == "point":
        if brief.get("speech"):
            options.append(str(brief["speech"]))
        options.extend(str(quote) for quote in (point or {}).get("quotes") or [])
    elif spec["id"] == "opening-hook":
        if first.get("problem"):
            options.append(str(first["problem"]).rstrip("。") + "？先看看这次的实际演示。")
    elif spec["id"] == "opening-product":
        if product and first.get("benefit"):
            options.append(f"这就是{product}，{first['benefit']}。")
    elif spec["id"] == "opening-context":
        if first.get("audience"):
            options.append(f"{first['audience']}可以接着看后面的实际演示。")
    elif spec["id"] == "closing-fit":
        if first.get("audience"):
            options.append(f"适合{first['audience']}，日常用起来也更省事。")
    elif spec["id"] == "closing-summary" and first.get("benefit"):
        options.append(f"{first['benefit']}，整体妆感更自然。")
    options.extend(GENERIC_FALLBACKS.get("point" if spec["role"] == "point" else spec["id"], []))
    if any(term in f"{product} {materials.get('category') or ''}" for term in ("眉笔", "眉粉", "眉形", "画眉")):
        options.extend(FALLBACK_SENTENCES["point"] if spec["role"] == "point"
                       else FALLBACK_SENTENCES.get(spec["id"], []))
    return list(dict.fromkeys(option for option in options if option))


def _fallback_micro(spec: dict, materials: dict, prior: list[str]) -> tuple[str, str]:
    options = _fallback_options(spec, materials)
    visual = "镜头展示产品使用动作和上妆后的实际效果。"
    for sentence in options:
        if repeats(sentence, prior):
            continue
        if _copied(sentence, materials.get("standardSentences") or []):
            continue
        try:
            _validate_micro(sentence, visual, spec, materials, prior)
            return sentence, visual
        except ApiError:
            continue
    return "", ""


def _clean_punctuation(sentence: str) -> str:
    for bad, good in (("，。", "。"), ("，！", "！"), ("，？", "？"),
                      ("。，", "。"), ("，，", "，"), ("。。", "。")):
        sentence = sentence.replace(bad, good)
    return sentence


def _bad_punctuation(sentence: str) -> bool:
    return any(mark in sentence for mark in ("，。", "，！", "，？", "。，", "，，", "。。"))


def _proof_with_variants(proof: str) -> str:
    variants = []
    if any(word in proof for word in ("掉色", "脱色", "脱妆")):
        variants.extend(("不掉色", "不脱色", "不脱妆", "不会掉色"))
    if "防水" in proof:
        variants.extend(("防水", "防水防汗", "防水又防汗"))
    if "防汗" in proof:
        variants.append("防汗")
    if "持久" in proof:
        variants.append("持久")
    if "持妆" in proof:
        variants.extend(("持妆", "持妆久", "不脱妆", "不易脱妆", "不花妆", "不易花妆"))
    if "牢固" in proof:
        variants.extend(("牢固", "不脱落", "不易脱落"))
    return proof + ("\n" + " ".join(dict.fromkeys(variants)) if variants else "")


def _proof_for(spec: dict, materials: dict) -> str:
    if spec["pointIndex"] is not None:
        return "\n".join(materials["points"][spec["pointIndex"]]["quotes"])
    return "\n".join(quote for item in materials["points"] for quote in item["quotes"])


OFF_TOPIC_TERMS = (
    "眉笔", "眉形", "画眉", "眉毛", "眉头", "眉尾", "眉骨", "毛流", "眉粉", "眉刷", "修眉",
    "口红", "唇釉", "唇膏", "唇泥", "面膜", "泥膜", "眼膜",
    "眼影", "眼线", "睫毛", "睫毛膏", "腮红", "修容", "高光", "粉饼", "散粉", "隔离",
    "妆前", "粉底", "气垫", "遮瑕", "防晒", "洗发", "护发", "身体乳", "沐浴", "洁面",
    "水乳", "精华", "面霜",
)


def _off_topic_term(speech: str, materials: dict) -> str:
    allowed = [str(materials.get("product") or ""), str(materials.get("category") or ""),
               str(materials.get("creatorStyle") or "")]
    for point in materials.get("points") or []:
        allowed.append(str(point.get("label") or ""))
        allowed.extend(str(quote) for quote in point.get("quotes") or [])
    for video in materials.get("benchmarks") or []:
        allowed.append(str(video.get("title") or ""))
        allowed.append(str(video.get("transcript") or ""))
    for video in materials.get("taskVideoStyle") or []:
        allowed.append(str(video.get("transcript") or ""))
    for video in materials.get("_sourceFrames") or []:
        allowed.append(str(video.get("title") or ""))
    source = " ".join(allowed)
    return next((term for term in OFF_TOPIC_TERMS if term in speech and term not in source), "")


def _validate_micro(speech: str, visual: str, spec: dict, materials: dict, prior: list[str]) -> None:
    if production_prompt(speech):
        raise ApiError(502, "这一句写成了镜头指令或占位内容。")
    if len(_sentences(speech)) > 1:
        raise ApiError(502, "这一句写成了多句，请只写一句。")
    if _bad_punctuation(speech):
        raise ApiError(502, "这一句标点不完整，请重新写一句通顺的话。")
    if _copied(speech, materials.get("standardSentences") or []):
        raise ApiError(502, "这一句照抄了参考稿，请用自己的话写。")
    if repeats(speech, prior):
        raise ApiError(502, "这一句和前面已经写过的句子重复。")
    if repeated_phrase(speech, prior):
        raise ApiError(502, "这一句和前面已经写过的句子有较长的相同片段，请换一个说法。")
    if term := _off_topic_term(speech, materials):
        raise ApiError(502, f"这一句写入了本任务资料没有的品类「{term}」，请只写本商品和证据里的内容。")
    check_claims(speech + "\n" + visual, _proof_with_variants(_proof_for(spec, materials)))


async def _micro(model, materials: dict, spec: dict, beat: str, *,
                 old_text: str = "", reason: str = "", feedback: str = "",
                 prior_text: str = "", prior_texts: list[str] | None = None,
                 previous: list[list[dict]] | None = None) -> tuple[str, str]:
    instruction = _micro_instruction(materials, spec, beat, old_text=old_text,
                                     reason=reason, feedback=feedback, previous=previous)
    if prior_text:
        instruction += "这一段前面已经写了：" + prior_text[-1200:]
    prompt_materials = {key: value for key, value in materials.items() if not key.startswith("_")}
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "材料：\n" + _json(prompt_materials)},
        {"role": "user", "content": instruction},
    ]
    last_error = "上一版为空"
    for _ in range(5):
        try:
            result = await _call(_structured(model, SegmentCopy), messages)
            speech = _clean_punctuation(str(result.speech or "").strip())
            visual = str(result.visual or "").strip()
            if speech and not repeats(speech, prior_texts or []):
                try:
                    _validate_micro(speech, visual, spec, materials, prior_texts or [])
                    return speech, visual
                except ApiError as exc:
                    last_error = exc.message
            else:
                last_error = "和这一段前面已经写过的句子重复，请换一个角度"
        except ApiError as exc:
            last_error = exc.message
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "材料：\n" + _json(prompt_materials)},
            {"role": "user", "content": instruction
             + f"上一版不合格：{last_error}。请换一个和前面不同的具体说法，只写一句 28–55 字的中文口播，并给一句画面。"},
        ]
    return _fallback_micro(spec, materials, prior_texts or [])


def _validate_segment(speech: str, visual: str, spec: dict, materials: dict, prior: list[str]) -> None:
    if not speech.strip():
        raise ApiError(502, f"「{spec['label']}」缺少口播。")
    if production_prompt(speech):
        raise ApiError(502, f"「{spec['label']}」写成了镜头指令或占位内容。")
    sentences = _sentences(speech)
    if _bad_punctuation(speech):
        raise ApiError(502, f"「{spec['label']}」标点不完整，请改写通顺。")
    if any(_copied(sentence, materials.get("standardSentences") or []) for sentence in sentences):
        raise ApiError(502, f"「{spec['label']}」照抄了参考稿，请用自己的话写。")
    if repeats(speech, prior) or any(repeats(sentence, prior) for sentence in sentences):
        raise ApiError(502, f"「{spec['label']}」和本稿前面的口播重复。")
    seen = list(prior)
    for sentence in sentences:
        if repeated_phrase(sentence, seen):
            raise ApiError(502, f"「{spec['label']}」有句子和本稿前面的口播有较长的相同片段，请换一个说法。")
        seen.append(sentence)
    minimum = MIN_POINT_SPEECH if spec["role"] == "point" else MIN_EDGE_SPEECH
    if len(speech) < minimum:
        raise ApiError(502, f"「{spec['label']}」内容过于单薄，请补足具体动作、使用部位和可见结果。")
    if term := _off_topic_term(speech, materials):
        raise ApiError(502, f"「{spec['label']}」写入了本任务资料没有的品类「{term}」，请只写本商品和证据里的内容。")
    check_claims(speech + "\n" + visual, _proof_with_variants(_proof_for(spec, materials)))


async def _write_segment(model, materials: dict, spec: dict, prior: list[str], *,
                         old_text: str = "", reason: str = "", previous: list[list[dict]] | None = None,
                         previous_segment: str = ""):
    prior_sentences = [sentence for speech in prior for sentence in _sentences(speech)]
    minimum = spec["minimum"]
    combined = ""
    visual_text = ""
    last_error = ""
    for _ in range(2):
        texts: list[str] = []
        visuals: list[str] = []
        failed = False
        for beat in spec["beats"]:
            speech, visual = await _micro(
                model, materials, spec, beat,
                old_text=old_text, reason=reason, feedback=last_error,
                prior_text=(previous_segment + "".join(texts))[-1200:],
                prior_texts=[*prior_sentences, *texts], previous=previous,
            )
            if not speech:
                if len(texts) >= minimum:
                    break
                failed = True
                break
            texts.append(_clean_punctuation(
                speech if speech.endswith(("。", "！", "？", "；")) else speech + "。"
            ))
            if visual:
                visuals.append(visual)
        combined = "".join(texts)
        visual_text = "；".join(dict.fromkeys(visuals))[:6000]
        if failed:
            last_error = f"「{spec['label']}」有一句没有写出来，请换一个具体说法。"
            continue
        try:
            _validate_segment(combined, visual_text, spec, materials, prior_sentences)
            return combined, visual_text, None
        except ApiError as exc:
            last_error = exc.message
    if len(combined) and last_error:
        return combined, visual_text, last_error
    return combined, visual_text, f"「{spec['label']}」生成失败，请重试。"


def _candidate_result(materials: dict, index: int, segments: list[dict], status: str, error: str | None) -> dict:
    return {
        "id": "cand_" + uuid.uuid4().hex,
        "index": index,
        "title": _candidate_title(materials, index),
        "segments": segments,
        "createdAt": store.timestamp(),
        "status": status,
        "error": error,
        "references": materials["benchmarks"],
        "knowledgeReferences": materials["knowledgeReferences"],
        "writingReferences": materials["writingReferences"],
        "plan": materials["plan"],
    }


async def _expand_segment(model, materials: dict, spec: dict, segment: dict,
                          prior: list[str], previous: list[list[dict]] | None) -> dict:
    sentences = _sentences(segment["speech"])
    if len(sentences) >= 3:
        return segment
    prior_sentences = [sentence for speech in prior for sentence in _sentences(speech)]
    beat = "再补一句：写一个具体的动作细节、适用部位或使用场景，不要重复本段已经写过的句子，不要写新的功效结论。"
    if _reference_for_segment(materials, spec):
        beat += "可以借用资料脚本相近段落的动作和画面，但不要照抄原句或商品事实。"
    speech, visual = await _micro(
        model, materials, spec, beat,
        prior_text=segment["speech"][-800:],
        prior_texts=[*prior_sentences, *sentences],
        previous=previous,
    )
    if not speech:
        return segment
    addition = speech if speech.endswith(("。", "！", "？", "；")) else speech + "。"
    combined = _clean_punctuation(segment["speech"] + addition)
    visual_text = segment["visual"]
    if visual:
        visual_text = "；".join(filter(None, (visual_text, visual)))[:6000]
    try:
        _validate_segment(combined, visual_text, spec, materials, prior_sentences)
    except ApiError:
        return segment
    return {**segment, "speech": combined, "visual": visual_text}


def _segment_source_frame(materials: dict, spec: dict) -> dict:
    videos = [video for video in materials.get("_sourceFrames") or []
              if isinstance(video, dict) and video.get("id") and video.get("slices")]
    if not videos:
        return {}
    task_id = str(materials.get("taskId") or "")
    if not task_id:
        return {}
    point = materials["points"][spec["pointIndex"]] if spec["pointIndex"] is not None else None
    chosen_video = None
    chosen_slice = None
    if point:
        for evidence in point.get("evidence") or []:
            video = next((item for item in videos if item["id"] == evidence.get("videoId")), None)
            if not video:
                continue
            quote = str(evidence.get("quote") or "")
            slices = video["slices"]
            match = next((
                line for line in slices
                if quote and (slice_text := str(line.get("text") or "").strip()) and (
                    quote[:12] in slice_text or slice_text in quote
                )
            ), None)
            if match:
                chosen_video, chosen_slice = video, match
                break
            if chosen_video is None:
                chosen_video = video
                chosen_slice = slices[min(spec["pointIndex"], len(slices) - 1)]
        if chosen_video is None:
            chosen_video = videos[0]
            slices = chosen_video["slices"]
            chosen_slice = slices[min(spec["pointIndex"], len(slices) - 1)]
    else:
        chosen_video = videos[0]
        slices = chosen_video["slices"]
        if spec["role"] == "opening":
            chosen_slice = slices[min(spec["position"], len(slices) - 1)]
        else:
            offset = max(0, 8 - spec["position"])
            chosen_slice = slices[max(0, len(slices) - 1 - offset)]
    if not chosen_video or not chosen_slice:
        return {}
    index = chosen_slice.get("index")
    if not isinstance(index, int):
        return {}
    return {
        "sourceVideoId": chosen_video["id"],
        "sourceVideoTitle": str(chosen_video.get("title") or "")[:60],
        "sourceVideoUrl": chosen_video.get("url") or "",
        "sourceFrameIndex": index,
        "sourceFrameText": str(chosen_slice.get("text") or "")[:120],
        "sourceFrameUrl": f"/api/research/{task_id}/speech/{chosen_video['id']}/frames/{index}",
    }


async def _generate_one(model, materials: dict, index: int, total: int, previous: list[list[dict]], *,
                        old: dict | None = None, reason: str = "") -> dict:
    segments: list[dict] = []
    prior: list[str] = []
    plan = _segment_plan(materials["points"])

    def old_speech(position: int) -> str:
        values = (old or {}).get("segments") or []
        return values[position].get("speech", "") if len(values) > position else ""

    def segment(spec: dict, speech: str, visual: str) -> dict:
        return {
            "id": spec["id"],
            "label": spec["label"],
            "mode": "口播",
            "speech": speech,
            "visual": visual,
            **_segment_source_frame(materials, spec),
        }

    for position, spec in enumerate(plan):
        speech, visual, error = await _write_segment(
            model, materials, spec, prior,
            old_text=old_speech(position), reason=reason, previous=previous,
            previous_segment=segments[-1]["speech"] if segments else "",
        )
        if error:
            if speech:
                segments.append(segment(spec, speech, visual))
            return _candidate_result(materials, index, segments, "error", error)
        segments.append(segment(spec, speech, visual))
        prior.append(speech)
    originals = [dict(segment) for segment in segments]
    for position, spec in enumerate(plan):
        threshold = 55 if spec["role"] == "point" else 40
        if len(segments[position]["speech"]) < threshold:
            other_speeches = [s["speech"] for j, s in enumerate(segments) if j != position and s.get("speech")]
            segments[position] = await _expand_segment(
                model, materials, spec, segments[position], other_speeches, previous
            )
            prior[position] = segments[position]["speech"]
    try:
        validate_candidate_segments(segments, materials["points"], plan=plan, previous=previous)
    except ApiError as exc:
        # Expanding a short segment can add a sentence that repeats a later
        # segment. A shorter but valid draft is better than failing the only
        # candidate.
        try:
            validate_candidate_segments(originals, materials["points"], plan=plan, previous=previous)
        except ApiError:
            return _candidate_result(materials, index, segments, "error", exc.message)
        segments = originals
    return _candidate_result(materials, index, segments, "ready", None)


def candidate_quality(candidates: list[dict]) -> dict:
    ready = [item for item in candidates if item.get("status") == "ready"]
    segments = [segment for item in ready for segment in item.get("segments") or [] if isinstance(segment, dict)]
    chars = [len(str(segment.get("speech") or "").strip()) for segment in segments]
    frames = sum(1 for segment in segments if segment.get("sourceFrameUrl"))
    return {"candidates": len(candidates), "ready": len(ready), "segments": len(segments),
            "segmentsWithFrames": frames,
            "frameCoverage": round(frames / len(segments), 3) if segments else 0,
            "minSegmentChars": min(chars) if chars else 0, "maxSegmentChars": max(chars) if chars else 0}


async def generate_candidates(task: dict, user, progress: Progress | None = None, *, count: int | None = None) -> dict:
    total = max(MIN_CANDIDATE_COUNT, min(MAX_CANDIDATE_COUNT, int(count or candidate_count(task))))
    if creator_mode(task) == "ai" and ai_creator(task) is None:
        raise ApiError(409, "请先生成 AI 达人风格，再生成脚本候选。")
    validate_candidate_inputs(task)
    materials = await _materials(task, user)
    model = await _candidate_model()
    skills = await skills_prompt() if "skill.read" in await rbac.permissions_for(user.id) else ""
    if skills:
        materials["skills"] = skills
    candidates = []
    previous: list[list[dict]] = []
    input_hash = store.candidate_input_hash(task)
    for index in range(1, total + 1):
        await emit(progress, "script.candidate.start", index=index, total=total)
        candidate = await _generate_one(model, materials, index, total, previous)
        candidate["inputHash"] = input_hash
        candidates.append(candidate)
        if candidate["status"] == "ready":
            previous.append(candidate["segments"])
        await emit(progress, "script.candidate", index=index, total=total,
                   title=candidate["title"], status=candidate["status"], error=candidate.get("error"))
    task["scriptCandidateCount"] = total
    task["scriptCandidateBatch"] = {
        "id": "batch_" + uuid.uuid4().hex,
        "createdAt": store.timestamp(),
        "inputHash": input_hash,
        "benchmarkIds": [v["id"] for v in selected_candidate_benchmarks(task)],
        "candidateCount": total,
        "materials": materials,
        "candidates": candidates,
        "quality": candidate_quality(candidates),
    }
    task["flow"] = {"status": "waiting", "stage": "script", "waitReason": "candidates",
                    "reason": f"已生成 {sum(1 for c in candidates if c['status'] == 'ready')}/{total} 份候选，请比较并采用一份。",
                    "runId": (task.get("flow") or {}).get("runId")}
    await emit(progress, "script.candidates.done", count=len(candidates))
    return await store.persist(task)


async def rewrite_candidate(task: dict, user, progress: Progress | None = None, *,
                            candidate_id: str, reason: str = "") -> dict:
    batch = candidate_batch(task)
    if not batch:
        raise ApiError(409, "当前没有可重写的脚本候选，请先生成候选。")
    stale = store.candidate_batch_stale(task)
    index = next((i for i, item in enumerate(batch["candidates"]) if item.get("id") == candidate_id), None)
    if index is None:
        raise ApiError(404, "找不到这份候选脚本。")
    materials = None if stale else batch.get("materials")
    if not isinstance(materials, dict):
        materials = await _materials(task, user)
    input_hash = store.candidate_input_hash(task)
    previous = [item["segments"] for item in batch["candidates"]
                if item.get("id") != candidate_id and item.get("status") == "ready" and item.get("segments")]
    await emit(progress, "script.candidate.start", index=batch["candidates"][index]["index"],
               total=len(batch["candidates"]), rewrite=True)
    model = await _candidate_model()
    old = batch["candidates"][index]
    candidate = await _generate_one(model, materials, old["index"], len(batch["candidates"]),
                                    previous, old=None if stale else old, reason=reason)
    if candidate["status"] != "ready":
        raise ApiError(502, candidate.get("error") or "候选重写失败，请重试。")
    candidate["inputHash"] = input_hash
    batch["candidates"][index] = candidate
    batch["quality"] = candidate_quality(batch["candidates"])
    if stale:
        batch["materials"] = materials
        batch["benchmarkIds"] = [v["id"] for v in selected_candidate_benchmarks(task)]
        batch["candidateCount"] = len(batch["candidates"])
        # Only a fully refreshed batch is fresh; other candidates keep their own hash.
        if all(item.get("inputHash") == input_hash for item in batch["candidates"]):
            batch["inputHash"] = input_hash
    task["scriptCandidateBatch"] = batch
    task["flow"] = {"status": "waiting", "stage": "script", "waitReason": "candidates",
                    "reason": "已重写这份候选，请比较后采用一份。",
                    "runId": (task.get("flow") or {}).get("runId")}
    await emit(progress, "script.candidate", index=candidate["index"], total=len(batch["candidates"]),
               title=candidate["title"], status=candidate["status"], error=None)
    return await store.persist(task)


def _candidate_script(candidate: dict, task: dict) -> dict:
    points = _points_with_quotes(task)
    creator = creator_name(task)
    references = [{
        "name": str(v.get("title") or "参考视频")[:200],
        "url": v.get("url"),
        "scope": "本次采用的对标参考",
        "productCards": v.get("productCards", []),
        "cardChecked": bool(v.get("cardChecked")),
    } for v in selected_candidate_benchmarks(task)]
    return {
        "title": candidate["title"],
        "creator": creator,
        "product": task.get("productName") or task.get("category") or "",
        "segments": candidate["segments"],
        "references": references,
        "facts": [point["label"] for point in points],
    }


async def adopt_candidate(task_id: str, user, candidate_id: str, revision: int) -> dict:
    from app.core.research.rankings import analysis_basis

    async with store.session_factory.begin() as session:
        task = await store.lock_task(session, task_id)
        if task["revision"] != revision:
            raise ApiError(409, "任务已更新，请刷新后重试。")
        batch = candidate_batch(task)
        if not batch:
            raise ApiError(409, "当前没有可采用的脚本候选。")
        candidate = next((item for item in batch["candidates"] if item.get("id") == candidate_id), None)
        if candidate is None:
            raise ApiError(404, "找不到这份候选脚本。")
        current_hash = store.candidate_input_hash(task)
        candidate_hash = candidate.get("inputHash")
        if (candidate_hash and candidate_hash != current_hash) or (
                not candidate_hash and store.candidate_batch_stale(task)):
            raise ApiError(409, "候选生成后资料已变化，请重新生成候选。")
        if candidate.get("status") != "ready" or not candidate.get("segments"):
            raise ApiError(409, "这份候选尚未生成完成，不能采用。")
        script = _candidate_script(candidate, task)
        sid = "script_" + uuid.uuid4().hex
        now = store.timestamp()
        segments = store.dump(script["segments"])
        references = store.dump(script["references"])
        facts = store.dump(script["facts"])
        await session.execute(text("""
            INSERT INTO scripts(id,title,creator,product,status,version,segments,"references",facts,tags,created_at,updated_at)
            VALUES(:sid,:title,:creator,:product,'needs_work',1,:segments,:references,:facts,'["研究生成"]',:now,:now)
        """), {"sid": sid, "title": script["title"], "creator": script["creator"], "product": script["product"],
               "segments": segments, "references": references, "facts": facts, "now": now})
        await session.execute(text("""
            INSERT INTO script_versions(id,script_id,number,segments,summary,author_name,created_at)
            VALUES(:vid,:sid,1,:segments,:summary,:actor,:now)
        """), {"vid": "version_" + uuid.uuid4().hex, "sid": sid, "segments": segments,
               "summary": "按全部采用对标和知识库自动生成的候选脚本。", "actor": user.name, "now": now})
        mode = creator_mode(task)
        profile = ai_creator(task) if mode == "ai" else None
        snapshot = {
            "analysisBasis": analysis_basis(task),
            "generationMode": "candidates",
            "benchmarkIds": [v["id"] for v in selected_candidate_benchmarks(task)],
            "candidateId": candidate_id,
            "candidateIndex": candidate.get("index"),
            "points": _points_with_quotes(task),
            "creatorMode": mode,
            "creatorId": task.get("creatorId") if mode == "library" else None,
            "creatorName": script["creator"],
            "creatorStyleTags": ([{"label": tag, "source": "ai"} for tag in creator_style_tags(task)]
                                 if profile else task.get("creatorStyleTags", [])),
            "aiCreator": profile,
            "knowledgeReferences": candidate.get("knowledgeReferences", []),
            "writingReferences": candidate.get("writingReferences", []),
            "plan": candidate.get("plan", []),
        }
        await session.execute(text("""
            INSERT INTO research_script_links(task_id,script_id,benchmark_id,source_snapshot)
            VALUES(:task,:sid,NULL,CAST(:snapshot AS jsonb))
        """), {"task": task_id, "sid": sid, "snapshot": store.dump(snapshot)})
        task["scriptId"] = sid
        task["scriptAdoptedAt"] = now
        task.pop("scriptCandidateBatch", None)
        task["flow"] = {"status": "completed", "stage": "script", "waitReason": None,
                        "reason": "已采用候选脚本，可继续编辑、审核或打回。",
                        "runId": (task.get("flow") or {}).get("runId")}
        adopted = list(dict.fromkeys([*(task.get("acceptedIds") or []), *(batch.get("benchmarkIds") or [])]))
        if adopted:
            task["scriptResults"] = [{"benchmarkId": benchmark_id, "scriptId": sid}
                                     for benchmark_id in adopted]
        await store._update(session, task)
    from app.core import knowledge_sync
    knowledge_sync.touch("research_script")
    return {"task": store.public(task), "script": {"scriptId": sid, "title": script["title"]}}