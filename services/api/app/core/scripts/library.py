"""Manual library drafts and versioned updates shared with script review."""

import csv
import json
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.errors import ApiError
from app.core.scripts.repo import script_document, validate_id

COLUMNS = 'id,title,product,creator,status,version,segments,"references",tags,facts,created_at,updated_at'
METADATA = ("title", "product", "creator", "status", "references", "tags", "facts", "createdAt", "updatedAt")


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def merge_segments(parts, original=(), namespace=None, *, allow_incomplete=False):
    by_id = {part["id"]: part for part in original}
    records = []
    seen = set()
    for index, fields in enumerate(parts):
        segment_id = fields.get("id")
        if not segment_id:
            unique = uuid.uuid5(namespace, str(index)) if namespace else uuid.uuid4()
            segment_id = f"seg_{unique.hex}"
        if segment_id in seen:
            raise ApiError(400, "段落编号不能重复。")
        seen.add(segment_id)
        prior = by_id.get(segment_id)
        # Legacy scripts can carry timing, creator and shot metadata beyond editable fields.
        segment = dict(prior) if prior is not None else {
            "id": segment_id, "mode": "口播", "speech": "", "visual": ""}
        segment.update({k: v for k, v in fields.items() if k in {"label", "mode", "speech", "visual"}})
        if (prior is None or "label" in fields) and not (segment.get("label") or "").strip():
            raise ApiError(400, f"请填写第 {index + 1} 段的名称。")
        changed_content = prior is None or any(segment.get(k) != prior.get(k) for k in ("speech", "visual"))
        if (changed_content and not (allow_incomplete or segment.get("templateMapping"))
                and not ((segment.get("speech") or "").strip() or (segment.get("visual") or "").strip())):
            raise ApiError(400, f"第 {index + 1} 段需要填写文案或画面。")
        records.append(segment)
    return records


async def locked_document(session, script_id, expected_version):
    row = (await session.execute(text(f"SELECT {COLUMNS} FROM scripts WHERE id=:id FOR UPDATE"),
                                 {"id": validate_id(script_id)})).mappings().first()
    if not row:
        raise ApiError(404, "找不到这份脚本。")
    if row["version"] != expected_version:
        raise ApiError(409, "脚本已产生新版本，请重新读取并核对更改。", {"currentVersion": row["version"]})
    return script_document(row)


async def version_snapshot(session, script, author, summary):
    await session.execute(text("""
        INSERT INTO script_versions(id,script_id,number,segments,summary,author_name,created_at,metadata_snapshot)
        VALUES(:id,:sid,:n,:segments,:summary,:author,:now,CAST(:metadata AS jsonb))
        ON CONFLICT(script_id,number) DO UPDATE SET metadata_snapshot=EXCLUDED.metadata_snapshot
    """), {"id": f"version_{uuid.uuid4().hex}", "sid": script["id"], "n": script["version"],
           "segments": dump(script["segments"]), "summary": summary, "author": author, "now": script["updatedAt"],
           "metadata": dump({k: script[k] for k in METADATA})})


async def revise(session, current, *, title, product, creator, segments, author, summary, status="needs_work"):
    """The caller owns the transaction and has locked the expected script version."""
    locks = (await session.execute(text("SELECT value FROM app_meta WHERE key=:key"),
                                   {"key": "sentence_locks:" + current["id"]})).scalar_one_or_none()
    lock_rows = json.loads(locks or "[]")
    locked = {item["segmentId"] for item in lock_rows}
    if any(p.get("templateMapping") for p in current["segments"]):
        if len(segments) != len(current["segments"]) or any(
            {**old, "speech": new.get("speech"), "visual": new.get("visual")} != new
            for old, new in zip(current["segments"], segments)
        ):
            raise ApiError(409, "请保留模板的各行、顺序、阶段和声画类型。")
        if any(part["mode"] == "画面" and part["speech"].strip() for part in segments):
            raise ApiError(400, "画面行请将说明填在画面栏。")
    elif any(p.get("standardScriptId") for p in current["segments"]):
        if len(segments) != len(current["segments"]):
            raise ApiError(409, "请保留本稿标准中的各行和顺序。")
        for old, new in zip(current["segments"], segments):
            if {**old, "speech": new.get("speech"), "visual": new.get("visual")} != new:
                raise ApiError(409, "请保留各行原有的标准位置、功能和声画类型。")
            is_voice = old.get("sourceKind", "direction" if old.get("mode") == "画面" else "speech") == "speech"
            if old.get("speech") != new.get("speech") and is_voice != bool((new.get("speech") or "").strip()):
                raise ApiError(409, "口播行需要口播，画面行请将说明填在画面栏。")
            if old.get("benchmarkBoundary"):
                locked.add(old["id"])
    elif any(item.get("benchmarkQuote") for item in lock_rows):
        if [(p["id"], p.get("label")) for p in segments] != [(p["id"], p.get("label")) for p in current["segments"]]:
            raise ApiError(409, "该研究稿固定为开头、三个卖点和结尾五段。")
        spoken_ids = {
            part["id"] for part in current["segments"] if (part.get("speech") or "").strip()
        }
        if any(part["id"] in spoken_ids and not (part.get("speech") or "").strip() for part in segments):
            raise ApiError(409, "该研究稿需要保留各段口播文案，请补齐后重试。")
    revised = {item["id"]: item for item in segments}
    if any(p["id"] in locked and p != revised.get(p["id"]) for p in current["segments"]):
        raise ApiError(409, "稿件包含已锁定的段落。请保留其内容，或先由有权限的成员解除该段锁定。")
    await version_snapshot(session, current, "", "编辑前的历史版本。")
    row = (await session.execute(text(f"""
        UPDATE scripts SET title=:title,product=:product,creator=:creator,segments=:segments,
                           version=version+1,status=:status,updated_at=:now,mutation_key=:mutation
        WHERE id=:id AND version=:n RETURNING {COLUMNS}
    """), {"title": title, "product": product, "creator": creator, "segments": dump(segments), "status": status,
           "now": timestamp(), "mutation": uuid.uuid4().hex, "id": current["id"], "n": current["version"]})).mappings().one()
    updated = script_document(row)
    await version_snapshot(session, updated, author, summary)
    return updated


async def create(session, actor, title, product, creator, parts, request_id=None, *, mapping=None, references=()):
    unique = uuid.uuid5(uuid.NAMESPACE_URL, f"script-library/{actor.id}/{request_id}") if request_id else uuid.uuid4()
    script_id = f"script_{unique.hex}"
    segments = merge_segments(parts, namespace=unique, allow_incomplete=mapping is not None)
    if mapping is not None:
        for segment, row in zip(segments, mapping, strict=True):
            segment["templateMapping"] = row
    row = (await session.execute(text(f"""
        INSERT INTO scripts(id,title,product,creator,status,version,segments,"references",tags,facts,created_at,updated_at,library_origin)
        VALUES(:id,:title,:product,:creator,'needs_work',1,:segments,:references,'[]','[]',:now,:now,'manual')
        ON CONFLICT(id) DO NOTHING RETURNING {COLUMNS}
    """), {"id": script_id, "title": title, "product": product, "creator": creator, "segments": dump(segments),
           "references": dump(references),
           "now": timestamp()})).mappings().first()
    if row:
        document = script_document(row)
        await version_snapshot(session, document, actor.name, "从已采用对标的拆解套入模板。" if mapping else "在脚本库手动新建。")
        return document
    original = (await session.execute(text("""
        SELECT segments,metadata_snapshot FROM script_versions WHERE script_id=:id AND number=1
    """), {"id": script_id})).mappings().one()
    metadata = original["metadata_snapshot"]
    if (json.loads(original["segments"]) != segments or metadata["references"] != list(references)
            or any(metadata[k] != v for k,v in {"title": title, "product": product, "creator": creator}.items())):
        raise ApiError(409, "此创建请求已用于另一份草稿。")
    latest = (await session.execute(text(f"SELECT {COLUMNS} FROM scripts WHERE id=:id"),
                                    {"id": script_id})).mappings().one()
    return script_document(latest)


def template_preview(task, benchmark_id, standard_id):
    from app.core.scripts.standard_scripts import five_sections, get_standard_script, get_standard_template, production_rows

    if benchmark_id not in (task.get("acceptedIds") or []):
        raise ApiError(409, "请先在本期研究采用这条对标。")
    video = next((row for row in task.get("benchmarks", []) if row["id"] == benchmark_id), None)
    speech = (video or {}).get("speech") or {}
    slices = speech.get("slices") or []
    if speech.get("status") != "ready" or not slices:
        raise ApiError(409, "本条对标的口播与分镜切片待提取。")
    standard = get_standard_script(standard_id)
    template = get_standard_template(standard_id)
    if not standard or not template:
        raise ApiError(404, "找不到这份脚本模板。")
    production, boundaries = production_rows(standard)
    sections = five_sections(standard)
    with template[0].open(encoding="utf-8-sig", newline="") as file:
        purposes = {int(row["制作顺序"]): row["本行套写任务"] for row in csv.DictReader(file)}
    opening = (video.get("openingText") or "").strip()
    closing = (video.get("closingText") or "").strip()
    rows = []
    for order, (line, original) in enumerate(production, 1):
        boundary = boundaries.get(line)
        text = opening if boundary == "opening" else closing if boundary == "closing" else ""
        candidates = reversed(slices) if boundary == "closing" else iter(slices)
        source = next((part for part in candidates if text and text in part["text"]), None)
        rows.append({
            "line": line, "paragraph": original["paragraph"], "section": sections[line],
            "mode": "口播" if original["kind"] == "speech" else "画面",
            "purpose": purposes[order], "boundary": boundary,
            "speech": text, "visual": "", "speechSlice": source["index"] if source else None,
            "visualSlice": source["index"] if source and source.get("hasFrame") else None,
        })
    return {"taskId": task["id"], "revision": task["revision"], "benchmarkId": video["id"],
            "benchmarkTitle": video["title"], "benchmarkUrl": video["url"],
            "standardId": standard["id"], "templateTitle": standard["title"],
            "product": task.get("productName") or task.get("category") or "",
            "creator": task.get("creatorName") or "", "slices": slices, "rows": rows}


def template_segments(preview, rows):
    expected = preview["rows"]
    if [row["line"] for row in rows] != [row["line"] for row in expected]:
        raise ApiError(400, "段落需按所选模板的制作顺序提交。")
    slices = {row["index"]: row for row in preview["slices"]}
    parts, mapping = [], []
    for index, (row, standard) in enumerate(zip(rows, expected, strict=True), 1):
        speech = slices.get(row.get("speechSlice"))
        visual = slices.get(row.get("visualSlice"))
        if row.get("speechSlice") is not None and not speech:
            raise ApiError(400, f"第 {index} 段口播来源需选择该对标的一条原片切片。")
        if row.get("visualSlice") is not None and not (visual and visual.get("hasFrame")):
            raise ApiError(400, f"第 {index} 段画面来源需选择有截图的原片切片。")
        if standard["mode"] == "画面" and (row["speech"].strip() or speech):
            raise ApiError(400, f"第 {index} 段是画面行，请使用画面栏。")
        parts.append({"id": f"template-line-{standard['line']}", "label": standard["purpose"][:120],
                      "mode": standard["mode"], "speech": row["speech"], "visual": row["visual"]})
        mapping.append({
            "taskId": preview["taskId"], "benchmarkId": preview["benchmarkId"], "standardId": preview["standardId"],
            "templateTitle": preview["templateTitle"], "line": standard["line"], "paragraph": standard["paragraph"],
            "section": standard["section"], "speechSource": speech, "visualSource": visual,
            "confirmedQuote": standard["speech"] if standard["boundary"] else "",
        })
    if not any(
        source["visualSource"] or (part["speech"].strip() and (
            source["speechSource"] or part["speech"].strip() == source["confirmedQuote"]))
        for part, source in zip(parts, mapping, strict=True)
    ):
        raise ApiError(400, "请至少带入一条拆解内容或对应画面。")
    return parts, mapping