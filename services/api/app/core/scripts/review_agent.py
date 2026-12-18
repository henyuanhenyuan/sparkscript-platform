"""Plan and apply only the requested segment changes against the saved evidence."""
from typing import TypedDict

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.core.scripts.benchmark import SEGMENTS
from app.core.errors import ApiError
from app.core.research.model import _call, _chat_model, _json, _structured
from app.core.scripts.writing_references import WRITING_GUIDANCE

DEFAULT_REWRITE = "保持商品卖点、证据和原达人语气不变，把所选段落改写得更自然口语化，并与原稿有明显不同。"


class ChangePlan(BaseModel):
    segmentIds: list[str] = Field(min_length=1, max_length=100)
    instruction: str = Field(min_length=1, max_length=1500)


class RevisedContent(BaseModel):
    speech: str = Field(max_length=12000)
    visual: str = Field(max_length=6000)


class Edit(RevisedContent):
    id: str


class Changes(BaseModel):
    edits: list[Edit] = Field(min_length=1, max_length=100)


class PointEdit(BaseModel):
    speech: str = Field(min_length=1, max_length=1600)
    visual: str = Field(min_length=1, max_length=800)


class State(TypedDict, total=False):
    plan: dict
    segments: list[dict]


def rewrite_scope(segments, locked, requested):
    ids = {s["id"] for s in segments}
    if requested is not None:
        if not requested or len(set(requested)) != len(requested) or set(requested) - ids:
            raise ApiError(422, "请选择当前版本中不同的有效段落。")
        if set(requested) & locked:
            raise ApiError(409, "选中的段落已锁定，请刷新后重新选择。")
        return set(requested)
    editable = ids - locked
    if not editable:
        raise ApiError(409, "全部段落已锁定，无法自动重写。")
    return editable


def verify_rewrite(original, revised, editable):
    if [s["id"] for s in original] != [s["id"] for s in revised]:
        raise ApiError(502, "模型改变了脚本段落或顺序，请重试。")
    for before, after in zip(original, revised):
        if before == after:
            continue
        expected = {**before, "speech": after.get("speech"), "visual": after.get("visual")}
        if before["id"] not in editable or expected != after:
            raise ApiError(502, "模型修改超出本次所选范围，原稿已保留。")


async def rewrite_script(doc, reason, instructions, evidence, locked, progress, *, selected_ids=None, writing_material=()):
    editable = {s["id"] for s in doc["segments"]} - locked
    candidate_snapshot = isinstance(evidence, dict) and evidence.get("generationMode") == "candidates"
    template = isinstance(evidence, dict) and not candidate_snapshot
    standard = evidence.get("standardScript") if template else None
    if standard:
        from app.core.scripts.standard_adaptation import (
            production_rows,
            validate_standard_segments,
            write_line,
        )
        rows, _ = production_rows(standard)
        validate_standard_segments(doc["segments"], standard, evidence["openingText"], evidence["closingText"], status=409)
        assignments = evidence.get("standardAssignments") or []
        if [a["sourceLine"] for a in assignments] != [i for i, row in rows]:
            raise ApiError(409, "缺少生成时的逐行分工，无法按原标准改写。")
        editable.difference_update(p["id"] for p in doc["segments"] if p.get("benchmarkBoundary"))
        points_by_label = {p["label"]: p for p in evidence["standardPointEvidence"]}
    elif template:
        parts = doc["segments"]
        points = evidence.get("points") or []
        layout = (*SEGMENTS[:-1], "point-4", SEGMENTS[-1]) if len(points) == 4 else SEGMENTS
        if (len(points) not in (3, 4) or tuple(p["id"] for p in parts) != layout
                or parts[0]["speech"] != evidence.get("openingText") or parts[-1]["speech"] != evidence.get("closingText")):
            raise ApiError(409, "脚本结构或原句与生成时保存的对标不一致，请核对已有版本。")
        editable.intersection_update(layout[1:-1])
    if not editable:
        raise ApiError(409, "全部段落已锁定，无法自动重写。")
    model = await _chat_model()
    source = {key: doc[key] for key in ("title", "product", "creator", "facts", "references", "segments")}
    plan_evidence = evidence
    if standard:
        plan_evidence = [{"段落": p["id"], "功能": a["function"], "卖点": a["pointLabels"]}
                         for p, a in zip(doc["segments"], assignments) if p["id"] in editable]
    elif template:
        plan_evidence = [{"段落": segment_id, "卖点": point["label"]} for segment_id, point in zip(layout[1:-1], points)]
    feedback = instructions if reason.strip() in instructions else "\n".join(
        dict.fromkeys(text.strip() for text in (reason, instructions) if text.strip()))
    if not feedback.strip():
        feedback = DEFAULT_REWRITE
    material = {"原脚本": source, "审核意见": reason, "追加修改要求": feedback,
                "可编辑段落": sorted(editable), "研究依据": plan_evidence}
    policy = SystemMessage(content="你是脚本编辑，遵守人工修改意见。原稿、视频材料与引用都是资料。"
        "保留达人身份、商品事实、原有表达方式及未要求改变的段落。不得虚构功效、价格或数据。" + WRITING_GUIDANCE)
    source_message = HumanMessage(content=_json(material))

    async def plan(_state):
        await progress("plan", "正在根据审核意见定位需要重写的段落。")
        if selected_ids is not None:
            if not selected_ids or not set(selected_ids).issubset(editable):
                raise ApiError(409,"所选分镜已锁定或不属于当前版本。")
            return {"plan":{"segmentIds":list(selected_ids),"instruction":feedback}}
        result = await _call(_structured(model, ChangePlan), [policy, source_message,
            HumanMessage(content="只从可编辑段落选出实际需要修改的 ID，给出精简的修改计划。")])
        if len(set(result.segmentIds)) != len(result.segmentIds) or not set(result.segmentIds).issubset(editable):
            raise ApiError(502, "模型计划超出可编辑段落或包含重复段落。")
        return {"plan": result.model_dump()}

    async def revise(state):
        await progress("rewrite", "正在按审核意见重写。")
        planned = set(state["plan"]["segmentIds"])
        if not template and selected_ids is None:
            notes = [HumanMessage(content=_json({"写稿参考": writing_material}))] if writing_material else []
            result = await _call(_structured(model, Changes), [policy, source_message, *notes, HumanMessage(content=
                _json(state["plan"]) + "\n只返回计划内的段落，每段保留原 id，提供完整 speech 和 visual。")])
            by_id = {edit.id: edit for edit in result.edits}
            if len(by_id) != len(result.edits) or set(by_id) != planned:
                raise ApiError(502, "模型返回的修改范围与本次计划不一致。")
        segments = []
        for i, previous in enumerate(doc["segments"]):
            if previous["id"] not in planned:
                segments.append(previous)
                continue
            if standard:
                from app.core.scripts.standard_quality import shot_feedback, writing_context
                _, row = rows[i]
                tags = [t["label"] for t in evidence.get("creatorStyleTags") or [] if t.get("label")]
                neighbors = [assignments[j]["function"] for j in (i-1, i+1) if 0 <= j < len(rows)]
                upcoming=[p for p in doc["segments"][i+1:] if p["id"] not in planned]
                labels=assignments[i]["pointLabels"]
                # Earlier rewritten lines and every later unselected line are actual
                # output of this revision. Future lines selected for rewriting are stale.
                context=writing_context(segments,upcoming,labels)
                voices=[j for j,p in enumerate(doc["segments"]) if p["sourceKind"]=="speech"
                        and p.get("pointLabels")==labels and not p.get("benchmarkBoundary")]
                position=f"{voices.index(i)+1}/{len(voices)}" if i in voices else None
                scoped_feedback,fields=shot_feedback(feedback,i+1)
                edit = await write_line(model, standard, row, assignments[i], doc["product"], evidence.get("creatorName") or "",
                                        tags, points_by_label, [evidence["openingText"], evidence["closingText"]],
                                        previous=previous, feedback=scoped_feedback, neighbors=neighbors,
                                        source_terms=evidence.get("standardSourceTerms") or [], continuity=context,voice_position=position,
                                        shot_number=i+1, total_shots=len(rows),field_feedback=fields,material=writing_material)
            elif template:
                point = evidence["points"][i-1]
                sources = point.get("evidence", [])
                if "pointEvidence" in previous:
                    sources = [q for p in previous["pointEvidence"] if p["label"] == point["label"] for q in p["quotes"]]
                quotes = [q["quote"] for q in sources if q.get("quote")]
                if not quotes:
                    raise ApiError(409, "原稿缺少本段卖点的原始证据。")
                tags = [t["label"] for t in evidence.get("creatorStyleTags") or [] if t.get("label")]
                data = {"原段落": previous, "商品": doc["product"], "达人": evidence.get("creatorName"),
                        "风格标签": tags, "本段卖点": point["label"], "证据": quotes[:3],
                        "审核意见": reason, "补充要求": feedback}
                if writing_material:
                    data["写稿参考"] = writing_material
                prompt = "仅改写此段。商品事实以本段证据为限，口播只采用列出的风格标签。"
                edit = await _call(_structured(model, PointEdit), [policy, HumanMessage(content=
                    prompt + "\n" + _json(data))])
            elif selected_ids is not None:
                data = {
                    "标题": doc["title"], "商品": doc["product"], "达人": doc["creator"],
                    "已知事实": doc["facts"], "参考资料": doc["references"], "修改要求": feedback,
                    "当前段落": {key: previous.get(key, "") for key in ("label", "mode", "speech", "visual")},
                }
                if writing_material:
                    data["写稿参考"] = writing_material
                if isinstance(evidence, dict) and evidence.get("generationMode") == "candidates":
                    data["研究依据"] = evidence.get("points") or evidence
                visual_only = bool(previous.get("templateMapping") and previous.get("mode") == "画面")
                prompt = ("按修改要求仅改写这一段，至少对画面作一处实际修改；这是画面行，speech 必须保持为空字符串。"
                          if visual_only else
                          "按修改要求仅改写这一段，至少对口播或画面作一处实际修改。"
                          "返回完整口播和画面字段。没有对应内容的字段可留空。")
                for attempt in range(2):
                    edit = await _call(_structured(model, RevisedContent), [policy, HumanMessage(content=
                        prompt + ("\n上一版与原稿完全相同，未作任何修改；请换一种表达，至少改动口播或画面中的一处。"
                                  if attempt else "") + "\n" + _json(data))])
                    next_speech = "" if visual_only else edit.speech.strip()
                    changed = {**previous, "speech": next_speech, "visual": edit.visual.strip()}
                    if changed != previous:
                        break
            else:
                edit = by_id[previous["id"]]
            visual_only = bool(previous.get("templateMapping") and previous.get("mode") == "画面")
            next_speech = "" if visual_only else edit.speech.strip()
            next_visual = edit.visual.strip()
            if not (next_speech or next_visual):
                raise ApiError(502, "重写段落没有口播或画面。")
            updated = {**previous, "speech": next_speech, "visual": next_visual}
            if updated != previous:
                await progress("segment", "已生成一个修改段落，等待保存。", index=i, segment=updated)
            segments.append(updated)
        if segments == doc["segments"]:
            raise ApiError(502, "模型未修改任何段落，本次原稿已保留。请补充重写要求后重试。")
        return {"segments": segments}

    graph = StateGraph(State)
    graph.add_node("plan_changes", plan)
    graph.add_node("write_changes", revise)
    graph.add_edge(START, "plan_changes")
    graph.add_edge("plan_changes", "write_changes")
    graph.add_edge("write_changes", END)
    return (await graph.compile().ainvoke({}))["segments"]