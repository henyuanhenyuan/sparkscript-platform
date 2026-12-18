"""Design a task-local virtual creator from the accepted research evidence."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.research import store as store
from app.core.ai_drafts import SYSTEM_PROMPT
from app.core.errors import ApiError
from app.core.research.model import _call, _json, _structured


class AICreatorDraft(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    style: str = Field(min_length=10, max_length=300)
    tags: list[str] = Field(min_length=3, max_length=6)


def _materials(task: dict) -> dict:
    from app.core.research.rankings import analysis_videos
    from app.core.research.script_candidates import (
        _points_with_quotes,
        selected_candidate_benchmarks,
    )

    benchmarks = selected_candidate_benchmarks(task)
    points = _points_with_quotes(task)
    searched = []
    for video in analysis_videos(task):
        speech = video.get("speech") or {}
        transcript = str(video.get("transcript") or "").strip()
        if not transcript:
            transcript = "\n".join(str(line.get("text") or "") for line in speech.get("slices") or []).strip()
        if not transcript:
            continue
        searched.append({
            "id": video.get("id"),
            "标题": str(video.get("title") or "")[:160],
            "口播": transcript[:700],
        })
        if len(searched) >= 5:
            break
    return {
        "商品": task.get("productName") or task.get("category") or "",
        "品类": task.get("category") or "",
        "本任务搜索视频": searched,
        "卖点": [{"名称": point["label"], "证据": point["quotes"][:2]} for point in points],
        "对标": [{
            "标题": str(video.get("title") or "")[:160],
            "匹配原因": str(video.get("matchReason") or video.get("similarityEvidence") or "")[:300],
            "口播": str(video.get("transcript") or "")[:500],
        } for video in benchmarks[:3]],
    }


def _fallback(source_video_ids: list[str]) -> dict:
    style = "语气直接，先给结论，再用对比和实际演示把使用细节讲清楚，像测评博主一样边操作边说。"
    return {
        "name": "AI 虚拟达人",
        "style": style,
        "tags": ["直接", "对比", "演示"],
        "sourceVideoIds": source_video_ids,
        "generatedAt": store.timestamp(),
        "fallback": True,
    }


def _clean_style(value: str) -> str:
    clauses = []
    for part in re.split(r"[，,。；;]+", value):
        part = part.strip()
        if not part or re.search(r"停帧|转场|剪辑|字幕|镜头切换|画面切换", part):
            continue
        if part not in clauses:
            clauses.append(part)
    return ("，".join(clauses)[:280].rstrip("，") + "。") if clauses else ""


def _clean(draft: AICreatorDraft) -> dict | None:
    name = re.sub(r"\s+", "", draft.name)[:20] or "AI 虚拟达人"
    style = _clean_style(re.sub(r"\s+", " ", draft.style).strip())[:300]
    if len(style) < 10:
        return None
    tags: list[str] = []
    for tag in draft.tags:
        tag = re.sub(r"\s+", "", tag)
        if 2 <= len(tag) <= 8 and tag in style and tag not in tags:
            tags.append(tag)
    if len(tags) < 3:
        for part in re.split(r"[、，,。；;/\s]+", style):
            part = part.strip()
            if 2 <= len(part) <= 8 and part not in tags:
                tags.append(part)
    if len(tags) < 3:
        return None
    return {"name": name, "style": style, "tags": tags[:5], "generatedAt": store.timestamp()}


async def _avoid_real_name(profile: dict) -> dict:
    async with store.session_factory() as session:
        exists = (await session.execute(text(
            "SELECT 1 FROM creators WHERE name=:name"
        ), {"name": profile["name"]})).scalar_one_or_none()
    if exists:
        profile["name"] = ("AI·" + profile["name"])[:20]
    return profile


async def generate(task: dict) -> dict:
    from app.core.research.script_candidates import _candidate_model

    materials = _materials(task)
    source_video_ids = [str(video["id"]) for video in materials["本任务搜索视频"] if video.get("id")]
    instruction = (
        "你是短视频达人策划。先阅读「本任务搜索视频」里的真实口播，提炼这些视频共同的语气、节奏、开场和讲解方式；"
        "达人风格必须来自这些搜索到的视频，不要根据商品卖点、达人库标签或想象编造。"
        "只返回 JSON：{\"name\":\"\",\"style\":\"\",\"tags\":[]}。"
        "name 是 2–8 字虚拟代号，不要使用真实达人姓名；"
        "style 写口播语气、讲解节奏、出镜方式，40–120 字，不要写商品功效、价格或活动；"
        "tags 3–5 个，每个 2–6 字，必须逐字出现在 style 原文中。"
    )
    model = await _candidate_model()
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "材料：\n" + _json(materials)},
        {"role": "user", "content": instruction},
    ]
    error = "上一版为空"
    for _ in range(2):
        try:
            draft = await _call(_structured(model, AICreatorDraft), messages)
            cleaned = _clean(draft)
            if cleaned:
                cleaned["sourceVideoIds"] = source_video_ids
                return await _avoid_real_name(cleaned)
            error = "标签没有落在风格原文里，请重写"
        except ApiError as exc:
            error = exc.message
        except Exception as exc:  # noqa: BLE001 - model output is optional, fall back
            error = str(exc)[:200]
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "材料：\n" + _json(materials)},
            {"role": "user", "content": instruction
             + f"上一版不合格：{error}。请确保 3–5 个标签都逐字出现在 style 中。"},
        ]
    return _fallback(source_video_ids)