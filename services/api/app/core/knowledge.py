import asyncio
import hashlib
import json
import logging
import math
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from app.core.config import settings
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_chunks import Block, script_blocks, split_text as _split, transcript_blocks
from app.core.knowledge_rerank import rerank_candidates
from app.core.model_settings import effective_llm_config
from app.core.scripts.standard_scripts import five_sections, production_rows, section_for_saved_row, standard_script_records

log = logging.getLogger(__name__)

KINDS = [
    "rule",
    "hook",
    "script",
    "feedback",
    "standard",
    "case",
    "method",
    "memory",
    "collection",
    "creator",
    "decision",
    "task",
]

# Which account permission unlocks each knowledge kind for retrieval.
KIND_PERMISSIONS = {
    "rule": "knowledge.read",
    "standard": "knowledge.read",
    "method": "knowledge.read",
    "case": "knowledge.read",
    "hook": "hook.read",
    "collection": "collection.read",
    "creator": "creator.read",
    "script": "script.read",
    "feedback": "script.read",
    "task": "task.read",
    "memory": "memory.read",
    "decision": "task.read",
}


def kinds_for_permissions(permissions: list[str]) -> list[str]:
    return [kind for kind in KINDS if KIND_PERMISSIONS.get(kind) in permissions]
EMBED_DIM = 1024
EMBED_LIMIT = 6000
KEYWORD_QUERY_LIMIT = 200
HNSW_DEFAULT_CANDIDATES = 40
RRF_OFFSET = 60
_reindex_lock = asyncio.Lock()

_BENCHMARK_FROM = """
    FROM product_research t
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(t.payload->'benchmarks') = 'array' THEN t.payload->'benchmarks' ELSE '[]'::jsonb END
    ) b(video)
"""
_BENCHMARK_ADOPTED = """
    t.payload->>'deletedAt' IS NULL
    AND jsonb_typeof(t.payload->'acceptedIds') = 'array'
    AND jsonb_exists(t.payload->'acceptedIds', b.video->>'id')
"""
_BENCHMARK_DIGEST = """
    md5(jsonb_build_array(t.payload->>'productName', b.video->>'title', b.video->>'url',
                          b.video->>'transcript', b.video->'speech')::text)
"""


@dataclass
class Chunk:
    kind: str
    source_id: str
    chunk_index: int
    title: str
    content: str
    metadata: dict


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _compact(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _uid() -> str:
    return f"kb_{uuid.uuid4()}"


def _collection_text(payload: dict, *, video: bool) -> tuple[str, str]:
    title = str(payload.get("title") or "")
    borrowable = [
        label
        for key, label in (("openingBorrowable", "开头可借鉴"), ("productBorrowable", "塑品可借鉴"))
        if payload.get(key)
    ]
    parts = [
        title,
        str(payload.get("category") or ""),
        str(payload.get("creator") or ""),
        "、".join(str(item) for item in payload.get("tags") or []),
        "、".join(str(item) for item in payload.get("applicableCategories") or []),
        "、".join(borrowable),
        str(payload.get("goldenQuote") or ""),
        "、".join(str(item) for item in payload.get("sellingPoints") or []),
        str(payload.get("transcript") or "") if not video else "",
        str(payload.get("notes") or ""),
    ]
    return title, "\n".join(part for part in parts if part)


def _hook_text(raw: str) -> str:
    try:
        hook = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if not isinstance(hook, dict):
        return raw
    parts = [
        hook.get("openingText", ""),
        hook.get("visualNotes", ""),
        hook.get("audioNotes", ""),
        hook.get("whyItWorks", ""),
        hook.get("suitableFor", ""),
        hook.get("unsuitableFor", ""),
        hook.get("evidenceNote", ""),
    ]
    tags = [
        "、".join(hook.get(key) or [])
        for key in ("needs", "emotions", "forms")
        if hook.get(key)
    ]
    metrics = hook.get("metrics") or {}
    metric_text = "、".join(f"{key}={value}" for key, value in metrics.items() if value not in (None, ""))
    return "\n".join(part for part in [*parts, *tags, metric_text] if part)


def _load_json(path: Path) -> object | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _joined(*parts: object) -> str:
    return "\n".join(str(part).strip() for part in parts if part not in (None, "", [], {}))


def _item_text(item: object) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        head = item.get("item") or item.get("rule") or item.get("title") or ""
        detail = item.get("why") or item.get("scope") or ""
        when = item.get("source_time_range") or ""
        if not (head or detail):
            return ""
        return _joined(f"- {head}" + (f"（{when}）" if when else ""), detail)
    return str(item)


def _labeled(label: str, value: object) -> str:
    return f"{label}：{value}" if value not in (None, "", [], {}) else ""


def _standard_chunks() -> list[Chunk]:
    chunks = []
    for standard in standard_script_records():
        rows, _ = production_rows(standard)
        sections = five_sections(standard)
        segments = [{"id": f"standard-line-{i}", "sectionId": sections[i], "speech": row["speech"],
                     "visual": row["direction"], "referenceImages": row["images"], "sourceParagraph": row["paragraph"]}
                    for i, row in rows]
        for index, block in enumerate(script_blocks(segments)):
            chunks.append(Chunk(
                "standard", f"standard-script:{standard['id']}", index,
                f"{standard['title']} · {block.metadata['sectionLabel']}", block.content,
                {"source": "standard_scripts", "standardScriptId": standard["id"], "document": standard["document"],
                 "url": standard["referenceUrl"], **block.metadata},
            ))
    return chunks


def _stored_script_blocks(raw: str) -> list[Block]:
    try:
        parts = json.loads(raw)
    except json.JSONDecodeError:
        return [Block(piece) for piece in _split(raw)]
    if not isinstance(parts, list):
        return []
    segments = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if not part.get("sectionId"):
            section = section_for_saved_row(part.get("standardScriptId"), part.get("sourceLine"), part.get("sourceParagraph"))
            if section:
                part = {**part, "sectionId": section}
        segments.append(part)
    return script_blocks(segments)


def _corpus_chunks() -> list[Chunk]:
    root = Path(settings.knowledge_corpus_path)
    if not root.is_dir():
        return []
    chunks: list[Chunk] = []

    def add(kind: str, source_id: str, title: str, content: str, metadata: dict) -> None:
        if len(content.strip()) < 30:
            return
        for index, piece in enumerate(_split(content)):
            chunks.append(Chunk(kind, source_id, index, title, piece, metadata))

    standard = _load_json(root / "decision-standard.json")
    if isinstance(standard, dict):
        for rule in standard.get("rules") or []:
            if not isinstance(rule, dict) or not rule.get("id"):
                continue
            cases = rule.get("cases") or []
            content = _joined(
                f"规则：{rule.get('rule', '')}",
                f"避免：{rule.get('avoid', '')}" if rule.get("avoid") else "",
                f"对比：{rule.get('contrast', '')}" if rule.get("contrast") else "",
                f"适用案例：{'、'.join(str(case) for case in cases)}" if cases else "",
            )
            add(
                "standard",
                f"standard:{rule['id']}",
                rule.get("title") or str(rule["id"]),
                content,
                {"source": "decision-standard", "ruleId": rule["id"]},
            )

    methods = _load_json(root / "teaching-method-index.json")
    if isinstance(methods, dict):
        for method in methods.get("cases") or []:
            if not isinstance(method, dict) or not method.get("method_id"):
                continue
            keywords = method.get("keywords") or []
            content = _joined(
                f"摘要：{method.get('summary', '')}",
                f"适用：{method.get('use_when', '')}",
                f"迁移边界：{method.get('transfer_boundary', '')}",
                f"证据等级：{method.get('evidence_level', '')}",
                f"关键词：{'、'.join(str(word) for word in keywords)}" if keywords else "",
            )
            add(
                "method",
                f"method:{method['method_id']}",
                f"{method.get('topic') or method['method_id']}",
                content,
                {"source": "teaching-method-index", "methodId": method["method_id"]},
            )

    for path in sorted((root / "corpus").glob("*.json")):
        data = _load_json(path)
        if not isinstance(data, dict):
            continue
        case_id = str(data.get("case_id") or path.stem)
        keep = [_item_text(item) for item in data.get("keep_items") or []]
        redo = [_item_text(item) for item in data.get("redo_or_reject_items") or []]
        rules = [_item_text(item) for item in data.get("rule_candidates") or []]
        unresolved = [_item_text(item) for item in data.get("unresolved") or []]
        header = f"案例 {case_id}"
        if data.get("product_title"):
            header += f"｜{data['product_title']}"
        if data.get("creator"):
            header += f"｜达人：{data['creator']}"
        content = _joined(
            header,
            _labeled("来源判断", data.get("source_label")),
            _labeled("保留原因", data.get("source_reason_summary")),
            "保留做法：\n" + "\n".join(item for item in keep if item) if any(keep) else "",
            "需重做或不采用：\n" + "\n".join(item for item in redo if item) if any(redo) else "",
            "规则候选：\n" + "\n".join(item for item in rules if item) if any(rules) else "",
            "未解决：\n" + "\n".join(item for item in unresolved if item) if any(unresolved) else "",
        )
        label = data.get("product_title") or data.get("title") or data.get("user_label") or ""
        add(
            "case",
            f"corpus:{case_id}",
            f"{case_id} · {label}".strip(" ·"),
            content,
            {"source": "corpus", "caseId": case_id, "label": data.get("user_label", "")},
        )

    for path in sorted((root / "cases").glob("*.json")):
        data = _load_json(path)
        if not isinstance(data, dict):
            continue
        case_id = path.stem
        corrections = [_item_text(item) for item in data.get("report_corrections") or []]
        content = _joined(
            f"校准案例 {case_id}" + (f"｜{data['title']}" if data.get("title") else ""),
            _labeled("员工反馈原文", data.get("user_feedback_verbatim")),
            _labeled("校准前判断", data.get("assistant_judgment_before")),
            _labeled("校准后判断", data.get("assistant_judgment_calibrated")),
            _labeled("修正类型", data.get("correction_type")),
            _labeled("修订依据", data.get("revision_basis")),
            "报告修正：\n" + "\n".join(item for item in corrections if item) if any(corrections) else "",
            _labeled("泛化边界", data.get("generalization_boundary")),
        )
        add(
            "case",
            f"case-file:{case_id}",
            f"校准案例 {case_id} · {data.get('title', '')}".strip(" ·"),
            content,
            {"source": "cases", "caseId": case_id},
        )

    feedback = _load_json(root / "employee-feedback-2026-11-02.json")
    if isinstance(feedback, dict):
        for entry in feedback.get("entries") or []:
            if not isinstance(entry, dict) or not entry.get("case_id"):
                continue
            case_id = str(entry["case_id"])
            rule_ids = entry.get("rule_ids") or []
            header = f"员工校准反馈 {case_id}"
            if entry.get("product_name"):
                header += f"｜{entry['product_name']}"
            if entry.get("employee"):
                header += f"｜员工：{entry['employee']}"
            content = _joined(
                header,
                _labeled("员工判断", entry.get("employee_judgment")),
                _labeled("反馈摘要", entry.get("feedback_summary")),
                _labeled("原判断", entry.get("original_judgment")),
                _labeled("修订判断", entry.get("revised_assistant_judgment")),
                _labeled("应用方式", entry.get("feedback_application")),
                f"相关规则：{'、'.join(str(rule) for rule in rule_ids)}" if rule_ids else "",
            )
            add(
                "case",
                f"feedback-case:{case_id}",
                f"员工反馈 {case_id} · {entry.get('product_name', '')}".strip(" ·"),
                content,
                {"source": "employee-feedback", "caseId": case_id},
            )

    return chunks


async def _collect_chunks() -> list[Chunk]:
    chunks: list[Chunk] = []
    async with session_factory() as session:
        rules = (
            await session.execute(text("SELECT id, title, detail, example FROM rules ORDER BY id"))
        ).mappings().all()
        for rule in rules:
            content = "\n".join(part for part in [rule["detail"], rule["example"]] if part)
            for index, piece in enumerate(_split(content)):
                chunks.append(
                    Chunk("rule", rule["id"], index, rule["title"], piece, {"source": "rules"})
                )

        hooks = (
            await session.execute(
                text("SELECT id, revision, status, title, payload, updated_at FROM hooks ORDER BY id")
            )
        ).mappings().all()
        for hook in hooks:
            content = _hook_text(hook["payload"])
            for index, piece in enumerate(_split(content)):
                chunks.append(
                    Chunk(
                        "hook",
                        hook["id"],
                        index,
                        hook["title"],
                        piece,
                        {
                            "source": "hooks",
                            "status": hook["status"],
                            "revision": hook["revision"],
                        },
                    )
                )

        collections = (
            await session.execute(
                text(
                    "SELECT id, kind, status, source_url, payload FROM collections WHERE status = 'active' ORDER BY id"
                )
            )
        ).mappings().all()
        for item in collections:
            try:
                payload = json.loads(item["payload"] or "{}")
            except json.JSONDecodeError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
            video = item["kind"] == "video"
            title, content = _collection_text(payload, video=video)
            blocks = [Block(piece) for piece in _split(content)]
            if video:
                blocks.extend(transcript_blocks(payload))
            for index, block in enumerate(blocks):
                chunks.append(
                    Chunk(
                        "collection",
                        item["id"],
                        index,
                        title or "收集库",
                        block.content,
                        {
                            "source": "collections",
                            "kind": item["kind"],
                            "url": item["source_url"],
                            "status": item["status"],
                            **block.metadata,
                        },
                    )
                )

        scripts = (
            await session.execute(
                text(
                    """
                    SELECT id, title, creator, product, status, version, segments, tags, "references"
                    FROM scripts ORDER BY id
                    """
                )
            )
        ).mappings().all()
        for script in scripts:
            try:
                tags = "、".join(json.loads(script["tags"] or "[]"))
            except (json.JSONDecodeError, TypeError):
                tags = ""
            try:
                references = [
                    {key: ref[key] for key in ("name", "url", "scope") if isinstance(ref.get(key), str)}
                    for ref in json.loads(script["references"] or "[]")
                    if isinstance(ref, dict)
                ]
            except (json.JSONDecodeError, TypeError):
                references = []
            blocks = _stored_script_blocks(script["segments"])
            overview = _joined(
                f"标签：{tags}" if tags else "",
                *(f"{ref.get('name') or '参考'}：{ref.get('url') or ''}（{ref.get('scope') or ''}）" for ref in references),
            )
            blocks.extend(Block(piece, {"sectionId": "references", "sectionLabel": "标签和出处"}) for piece in _split(overview))
            for index, block in enumerate(blocks):
                title = _joined(script["title"], script["creator"], block.metadata.get("sectionLabel")).replace("\n", " · ")
                chunks.append(
                    Chunk(
                        "script",
                        script["id"],
                        index,
                        title,
                        block.content,
                        {
                            "source": "scripts",
                            "product": script["product"],
                            "status": script["status"],
                            "version": script["version"],
                            "references": references,
                            **block.metadata,
                        },
                    )
                )

        benchmarks = (await session.execute(text(f"""
            SELECT t.id AS task_id, t.payload->>'productName' AS product, b.video, {_BENCHMARK_DIGEST} AS digest
            {_BENCHMARK_FROM}
            WHERE {_BENCHMARK_ADOPTED} AND nullif(trim(b.video->>'transcript'), '') IS NOT NULL
            ORDER BY t.id, b.video->>'id'
        """))).mappings().all()
        for row in benchmarks:
            video = row["video"]
            source_id = f"research-benchmark:{row['task_id']}:{video['id']}"
            title = " · ".join(part for part in (video.get("title") or "对标口播", row["product"]) if part)
            for index, block in enumerate(transcript_blocks(video)):
                chunks.append(Chunk(
                    "task", source_id, index, title, block.content,
                    {"source": "research_benchmark", "taskId": row["task_id"], "videoId": video["id"],
                     "sourceDigest": row["digest"], "url": video.get("url") or "", **block.metadata},
                ))

        feedback = (
            await session.execute(
                text(
                    """
                    SELECT f.id, f.script_id, f.segment_id, f.proposed_text, f.proposed_visual,
                           f.reason, f.tags, f.author_name, f.status, f.created_at, s.title
                    FROM feedback f
                    JOIN scripts s ON s.id = f.script_id
                    WHERE f.status IN ('submitted', 'resolved')
                    ORDER BY f.created_at, f.id
                    """
                )
            )
        ).mappings().all()
        for entry in feedback:
            try:
                tags = "、".join(json.loads(entry["tags"]))
            except (json.JSONDecodeError, TypeError):
                tags = ""
            content = "\n".join(
                part
                for part in [
                    f"修改意见：{entry['reason']}",
                    f"建议文案：{entry['proposed_text']}" if entry["proposed_text"] else "",
                    f"建议画面：{entry['proposed_visual']}" if entry["proposed_visual"] else "",
                    f"标签：{tags}" if tags else "",
                ]
                if part
            )
            for index, piece in enumerate(_split(content)):
                chunks.append(
                    Chunk(
                        "feedback",
                        entry["id"],
                        index,
                        f"反馈 · {entry['title']}",
                        piece,
                        {
                            "source": "feedback",
                            "scriptId": entry["script_id"],
                            "segmentId": entry["segment_id"],
                            "status": entry["status"],
                            "author": entry["author_name"],
                            "createdAt": entry["created_at"],
                        },
                    )
                )
        memories = (
            await session.execute(
                text(
                    """
                    SELECT id, scope, scope_value, title, content, revision
                    FROM memories WHERE status = 'active' ORDER BY id
                    """
                )
            )
        ).mappings().all()
        for memory in memories:
            scope_label = {"global": "全团队", "product": "产品", "creator": "达人"}.get(memory["scope"], memory["scope"])
            scope_text = f"{scope_label}：{memory['scope_value']}" if memory["scope_value"] else scope_label
            content = _joined(_labeled("适用范围", scope_text), memory["content"])
            for index, piece in enumerate(_split(content)):
                chunks.append(
                    Chunk(
                        "memory",
                        f"memory:{memory['id']}",
                        index,
                        memory["title"],
                        piece,
                        {"source": "memories", "scope": memory["scope"], "scopeValue": memory["scope_value"],
                         "revision": memory["revision"]},
                    )
                )

        creators = (
            await session.execute(
                text("SELECT id, name, status, payload, revision FROM creators WHERE status = 'active' ORDER BY id")
            )
        ).mappings().all()
        for creator in creators:
            try:
                profile = json.loads(creator["payload"] or "{}")
            except json.JSONDecodeError:
                profile = {}
            if not isinstance(profile, dict):
                profile = {}
            content = _joined(
                _labeled("达人", creator["name"]),
                _labeled("风格", profile.get("style")),
                _labeled("品类", profile.get("category")),
                _labeled("标签", "、".join(str(item) for item in profile.get("tags") or [])),
                _labeled("简介", profile.get("summary")),
                _labeled("备注", profile.get("notes")),
                _labeled(
                    "代表视频",
                    "\n".join(str(item) for item in profile.get("videoUrls") or [] if str(item).strip()),
                ),
            )
            for index, piece in enumerate(_split(content)):
                chunks.append(
                    Chunk(
                        "creator",
                        creator["id"],
                        index,
                        f"达人 · {creator['name']}",
                        piece,
                        {"source": "creators", "name": creator["name"], "status": creator["status"],
                         "revision": creator["revision"]},
                    )
                )

        tasks = (
            await session.execute(
                text("SELECT id, payload, updated_at FROM product_tasks ORDER BY updated_at DESC LIMIT 200")
            )
        ).mappings().all()
        for entry in tasks:
            try:
                task = json.loads(entry["payload"] or "{}")
            except json.JSONDecodeError:
                continue
            if not isinstance(task, dict):
                continue
            approved = set(task.get("approvedBenchmarkIds") or [])
            benchmarks = [
                f"{item.get('title')}（{item.get('role') or '参考'}）：{item.get('reason') or ''} {item.get('url') or ''}"
                for item in task.get("benchmarks") or []
                if isinstance(item, dict) and item.get("id") in approved
            ]
            adaptations = [
                f"{item.get('creator')}：{item.get('summary') or ''}"
                for item in task.get("creatorAnalysis") or []
                if isinstance(item, dict) and (item.get("summary") or "").strip()
            ]
            content = _joined(
                _labeled("产品任务", task.get("productName")),
                _labeled("规格", task.get("specification")),
                _labeled("目标达人", "、".join(str(item) for item in task.get("creators") or [])),
                _labeled("要求", task.get("brief")),
                _labeled("产品事实", (task.get("facts") or {}).get("summary")),
                _labeled("已选参考视频", "\n".join(benchmarks)),
                _labeled("达人适配", "\n".join(adaptations)),
                _labeled("阶段", task.get("stage")),
            )
            title = f"产品任务 · {task.get('productName') or entry['id']}"
            for index, piece in enumerate(_split(content)):
                chunks.append(
                    Chunk(
                        "task",
                        str(task.get("id") or entry["id"]),
                        index,
                        title,
                        piece,
                        {
                            "source": "product_tasks",
                            "stage": task.get("stage"),
                            "product": task.get("productName"),
                        },
                    )
                )

    try:
        async with session_factory() as session:
            decisions = (
                await session.execute(
                    text(
                        """
                        SELECT id, target_type, target_id, stage, verdict, reason, actor, metadata
                        FROM review_decisions
                        ORDER BY created_at DESC, id DESC
                        LIMIT 2000
                        """
                    )
                )
            ).mappings().all()
    except Exception:  # noqa: BLE001 - pre-migration installs have no decision table yet
        decisions = []
    for decision in decisions:
        verdict_label = "通过" if decision["verdict"] == "pass" else "否决"
        content = _joined(
            f"人工决定：{verdict_label}",
            f"对象：{decision['target_type']} / {decision['target_id']}",
            f"步骤：{decision['stage']}" if decision["stage"] else "",
            f"理由：{decision['reason']}",
            f"记录人：{decision['actor']}" if decision["actor"] else "",
        )
        title = f"决定 · {decision['target_type']} · {decision['stage'] or verdict_label}"
        for index, piece in enumerate(_split(content)):
            chunks.append(
                Chunk(
                    "decision",
                    f"decision:{decision['id']}",
                    index,
                    title,
                    piece,
                    {
                        "source": "review_decisions",
                        "verdict": decision["verdict"],
                        "targetType": decision["target_type"],
                        "targetId": decision["target_id"],
                        "stage": decision["stage"],
                    },
                )
            )

    chunks.extend(await asyncio.to_thread(_corpus_chunks))
    chunks.extend(await asyncio.to_thread(_standard_chunks))
    return chunks


def _embedding_space(config: dict) -> str:
    identity = _compact([config["provider"], config["baseUrl"].rstrip("/"), config["embedModel"]])
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


async def _embed_many(values: list[str], config: dict) -> list[list[float]]:
    from app.core.llm import embed as llm_embed

    vectors = await llm_embed([value[:EMBED_LIMIT] for value in values], config=config)
    if len(vectors) != len(values):
        raise ApiError(503, "嵌入模型返回的向量数量不正确。")
    for vector in vectors:
        if (len(vector) != EMBED_DIM
                or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in vector)
                or not any(vector)):
            raise ApiError(503, "嵌入模型需要返回 1024 维有效非零向量。")
    return vectors


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(str(value) for value in vector) + "]"


def _digest(chunk: Chunk) -> str:
    payload = _compact({"title": chunk.title, "content": chunk.content, "metadata": chunk.metadata})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


async def rebuild_knowledge(force: bool = False) -> dict:
    # Serialize rebuilds in-process; compute embeddings outside the DB advisory
    # lock so library deletions do not hang waiting on local Ollama HTTP calls.
    async with _reindex_lock:
        config = await effective_llm_config()
        return await _rebuild_locked(force, config)


async def _rebuild_locked(force: bool, config: dict) -> dict:
    space = _embedding_space(config)
    chunks = await _collect_chunks()
    pending: list[tuple[Chunk, str]] = []
    reused_vectors: set[int] = set()
    skipped = 0
    async with session_factory() as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT kind, source_id, chunk_index, content_hash,
                           embedding IS NOT NULL AND embedding_space = :space AS embedded
                    FROM knowledge_documents
                    """
                ), {"space": space}
            )
        ).mappings().all()
        existing = {
            (row["kind"], row["source_id"], row["chunk_index"]): (row["content_hash"], row["embedded"])
            for row in rows
        }
        candidates = []
        for chunk in chunks:
            digest = _digest(chunk)
            key = (chunk.kind, chunk.source_id, chunk.chunk_index)
            previous_hash, embedded = existing.get(key, (None, False))
            if not force and embedded:
                if previous_hash == digest:
                    skipped += 1
                    continue
                candidates.append((len(pending), key, chunk))
            pending.append((chunk, digest))
        # The encoder sees title and content only. Compare changed rows in one
        # query without transferring all indexed text or processing new documents.
        if candidates:
            # Keep repeated source keys in the original ordered upsert batch.
            pending_keys = Counter((chunk.kind, chunk.source_id, chunk.chunk_index) for chunk, _ in pending)
            comparable = [{
                "ordinal": ordinal,
                "kind": chunk.kind,
                "source_id": chunk.source_id,
                "chunk_index": chunk.chunk_index,
                "title": chunk.title,
                "content": chunk.content,
            } for ordinal, key, chunk in candidates if pending_keys[key] == 1]
            if comparable:
                matches = await session.execute(text("""
                    SELECT c.ordinal FROM jsonb_to_recordset(CAST(:candidates AS jsonb))
                        AS c(ordinal integer, kind text, source_id text, chunk_index integer, title text, content text)
                    JOIN knowledge_documents k USING (kind, source_id, chunk_index)
                    WHERE k.embedding_space = :space AND k.embedding IS NOT NULL
                      AND k.title = c.title AND k.content = c.content
                """), {"candidates": _compact(comparable), "space": space})
                reused_vectors = set(matches.scalars())

    prepared: list[tuple[Chunk, str, str]] = []
    to_embed = [item for ordinal, item in enumerate(pending) if ordinal not in reused_vectors]
    for offset in range(0, len(to_embed), 8):
        batch = to_embed[offset:offset + 8]
        vectors = await _embed_many([f"{c.title}\n{c.content}" for c, _ in batch], config)
        prepared.extend((c, digest, _vector_literal(v)) for (c, digest), v in zip(batch, vectors, strict=True))

    # Take the advisory lock only around the short DB swap, re-reading current
    # authoritative keys so rows deleted during embedding are never resurrected.
    async with session_factory.begin() as session:
        await session.execute(text("SELECT pg_advisory_xact_lock(734509112)"))
        latest_chunks = await _collect_chunks()
        keep = {(chunk.kind, chunk.source_id, chunk.chunk_index) for chunk in latest_chunks}
        current_rows = (
            await session.execute(text("SELECT kind, source_id, chunk_index FROM knowledge_documents"))
        ).all()
        current_existing = {(row[0], row[1], row[2]) for row in current_rows}
        stale = [key for key in current_existing if key not in keep]
        prepared = [
            item for item in prepared
            if (item[0].kind, item[0].source_id, item[0].chunk_index) in keep
        ]
        reused_items = [
            (chunk, digest) for ordinal, (chunk, digest) in enumerate(pending)
            if ordinal in reused_vectors and (chunk.kind, chunk.source_id, chunk.chunk_index) in keep
        ]
        now = timestamp()
        if prepared:
            await session.execute(
                text(
                    """
                    INSERT INTO knowledge_documents (
                        id, kind, source_id, chunk_index, title, content, metadata,
                        content_hash, embedding, embedding_space, updated_at
                    ) VALUES (
                        :id, :kind, :source_id, :chunk_index, :title, :content, :metadata,
                        :content_hash, CAST(:embedding AS vector), :space, :updated_at
                    )
                    ON CONFLICT (kind, source_id, chunk_index) DO UPDATE SET
                        title = EXCLUDED.title,
                        content = EXCLUDED.content,
                        metadata = EXCLUDED.metadata,
                        content_hash = EXCLUDED.content_hash,
                        embedding = EXCLUDED.embedding,
                        embedding_space = EXCLUDED.embedding_space,
                        updated_at = EXCLUDED.updated_at
                    """
                ),
                [{
                    "id": _uid(),
                    "kind": chunk.kind,
                    "source_id": chunk.source_id,
                    "chunk_index": chunk.chunk_index,
                    "title": chunk.title,
                    "content": chunk.content,
                    "metadata": _compact(chunk.metadata),
                    "content_hash": digest,
                    "embedding": vector,
                    "space": space,
                    "updated_at": now,
                } for chunk, digest, vector in prepared],
            )
        if reused_items:
            await session.execute(text("""
                UPDATE knowledge_documents
                SET metadata = :metadata, content_hash = :content_hash, updated_at = :updated_at
                WHERE kind = :kind AND source_id = :source_id AND chunk_index = :chunk_index
            """), [{
                "kind": chunk.kind,
                "source_id": chunk.source_id,
                "chunk_index": chunk.chunk_index,
                "metadata": _compact(chunk.metadata),
                "content_hash": digest,
                "updated_at": now,
            } for chunk, digest in reused_items])
        if stale:
            await session.execute(
                text(
                    """
                    DELETE FROM knowledge_documents
                    WHERE kind = :kind AND source_id = :source_id AND chunk_index = :chunk_index
                    """
                ),
                [{"kind": kind, "source_id": source_id, "chunk_index": chunk_index}
                 for kind, source_id, chunk_index in stale],
            )

    counts = Counter(chunk.kind for chunk in latest_chunks)
    return {
        "documents": len(latest_chunks),
        "embedded": len(prepared),
        "skipped": skipped + len(reused_items),
        "removed": len(stale),
        "byKind": {kind: counts.get(kind, 0) for kind in KINDS},
    }


async def _index_ready(space: str) -> bool:
    async with session_factory() as session:
        return bool((await session.execute(text(
            "SELECT EXISTS (SELECT 1 FROM knowledge_documents WHERE embedding_space = :space)"
        ), {"space": space})).scalar_one())


def _result(row) -> dict:
    try:
        metadata = json.loads(row["metadata"])
    except json.JSONDecodeError:
        metadata = {}
    return {
        "id": row["id"],
        "kind": row["kind"],
        "sourceId": row["source_id"],
        "title": row["title"],
        "content": row["content"][:4000],
        "metadata": metadata,
        **({"score": round(float(row["score"]), 4)} if row.get("score") is not None else {}),
        **({"hybridScore": round(float(row["hybrid_score"]), 4)} if row.get("hybrid_score") is not None else {}),
    }


def _lexical_query(predicate: str):
    return text(f"""
        WITH query_text AS (
            SELECT nullif(knowledge_lexemes(:keyword_query), '') AS terms
        ), keywords AS (
            SELECT (
                SELECT to_tsquery('pg_catalog.simple', string_agg(quote_literal(term), ' | '))
                FROM unnest(tsvector_to_array(to_tsvector('pg_catalog.simple', terms))) AS words(term)
            ) AS query, phraseto_tsquery('pg_catalog.simple', terms) AS phrase
            FROM query_text
        ), lexical AS (
            SELECT id, ts_rank(search_terms, keywords.query) AS text_rank,
                   search_terms @@ keywords.phrase AS phrase_match
            FROM knowledge_documents CROSS JOIN keywords
            WHERE {predicate} AND search_terms @@ keywords.query
            ORDER BY phrase_match DESC, text_rank DESC, id LIMIT :top_k
        ), ranked AS (
            SELECT id, row_number() OVER (ORDER BY phrase_match DESC, text_rank DESC, id) AS rank_no
            FROM lexical
        )
        SELECT k.id, k.kind, k.source_id, k.title, k.content, k.metadata,
               NULL AS score,
               (:rrf_offset + 1) / (2.0 * (:rrf_offset + r.rank_no)) AS hybrid_score
        FROM ranked r JOIN knowledge_documents k USING (id)
        ORDER BY r.rank_no, k.id
    """)


def _hybrid_query(predicate: str, *, exact_dense: bool = False):
    # Keep the visibility checks inside both candidate searches so ranking and
    # limits only consider eligible rows. For a specific benchmark, scan the
    # narrowed set so HNSW does not exhaust its candidates before finding it.
    distance = "embedding <=> CAST(:vector AS vector)"
    dense_order = f"({distance}) + 0, id" if exact_dense else "distance"
    return text(f"""
        WITH query_text AS (
            SELECT nullif(knowledge_lexemes(:keyword_query), '') AS terms
        ), keywords AS (
            SELECT (
                SELECT to_tsquery('pg_catalog.simple', string_agg(quote_literal(term), ' | '))
                FROM unnest(tsvector_to_array(to_tsvector('pg_catalog.simple', terms))) AS words(term)
            ) AS query, phraseto_tsquery('pg_catalog.simple', terms) AS phrase
            FROM query_text
        ), dense AS (
            SELECT id, {distance} AS distance
            FROM knowledge_documents
            WHERE {predicate}
            ORDER BY {dense_order} LIMIT :top_k
        ), lexical AS (
            SELECT id, ts_rank(search_terms, keywords.query) AS text_rank,
                   search_terms @@ keywords.phrase AS phrase_match
            FROM knowledge_documents CROSS JOIN keywords
            WHERE {predicate} AND search_terms @@ keywords.query
            ORDER BY phrase_match DESC, text_rank DESC, id LIMIT :top_k
        ), ranks AS (
            SELECT id, row_number() OVER (ORDER BY distance, id) AS rank_no, false AS keyword_match FROM dense
            UNION ALL
            SELECT id, row_number() OVER (ORDER BY text_rank DESC, id), true FROM lexical
            WHERE phrase_match OR NOT EXISTS (SELECT 1 FROM lexical WHERE phrase_match)
        ), fused AS (
            SELECT id, sum((:rrf_offset + 1) / (2.0 * (:rrf_offset + rank_no))) AS hybrid_score,
                   min(rank_no) FILTER (WHERE keyword_match) AS keyword_rank
            FROM ranks GROUP BY id
            ORDER BY hybrid_score DESC, keyword_rank, id LIMIT :top_k
        )
        SELECT k.id, k.kind, k.source_id, k.title, k.content, k.metadata,
               1 - (k.embedding <=> CAST(:vector AS vector)) AS score, f.hybrid_score
        FROM fused f JOIN knowledge_documents k USING (id)
        ORDER BY f.hybrid_score DESC, f.keyword_rank, f.id
    """)


async def search_knowledge(
    query: str = "",
    kind: str | None = None,
    limit: int | None = None,
    allowed_kinds: list[str] | None = None,
    generation_scope: tuple[str, str] | None = None,
    benchmark_scope: tuple[str, str, str] | None = None,
    *,
    include_counts: bool = True,
) -> dict:
    """Search visible documents, rerank the candidate set and return up to the requested limit."""
    query = query.strip()
    if kind and kind not in KINDS:
        raise ApiError(400, "知识类型不正确。")
    result = {"query": query, "kind": kind, "results": []}
    top_k = settings.rag_top_k
    output_limit = settings.rag_top_n if limit is None else max(1, min(20, limit))
    top_n = min(top_k, settings.rag_top_n, output_limit) if query else output_limit
    params: dict = {}
    where = ["embedding IS NOT NULL", "embedding_space = :space"]
    # The standard library route also requires task.read. Rule-corpus standards
    # share this kind and remain visible with knowledge.read alone.
    standard_filter = ""
    if allowed_kinds is not None and "standard" in allowed_kinds and "task" not in allowed_kinds:
        standard_filter = "(kind <> 'standard' OR source_id NOT LIKE 'standard-script:%')"
        where.append(standard_filter)
    if kind:
        where.append("kind = :kind")
        params["kind"] = kind
    if allowed_kinds is not None:
        visible = [item for item in allowed_kinds if item in KINDS]
        if not visible or (kind and kind not in visible):
            if include_counts:
                result.update(counts=dict.fromkeys(KINDS, 0), indexed=0)
            return result
        placeholders = ", ".join(f":allowed{i}" for i in range(len(visible)))
        where.append(f"kind IN ({placeholders})")
        for index, item in enumerate(visible):
            params[f"allowed{index}"] = item

    if generation_scope is not None:
        # Check the authoritative rows as well as the cache. A just-archived memory
        # or rejected script must disappear immediately, even during reindexing.
        params["scopeProduct"] = generation_scope[0]
        params["scopeCreator"] = generation_scope[1]
        where.append("""(
            (kind = 'memory' AND EXISTS (
                SELECT 1 FROM memories m WHERE 'memory:' || m.id = source_id AND m.status = 'active'
                AND CAST(metadata AS jsonb)->>'revision' = CAST(m.revision AS text)
                AND (m.scope = 'global' OR (m.scope = 'product' AND m.scope_value = :scopeProduct)
                     OR (m.scope = 'creator' AND :scopeCreator <> '' AND m.scope_value = :scopeCreator))))
            OR (kind = 'script' AND EXISTS (SELECT 1 FROM scripts s WHERE s.id = source_id
                AND s.status = 'approved' AND CAST(metadata AS jsonb)->>'version' = CAST(s.version AS text)))
            OR (kind = 'hook' AND EXISTS (SELECT 1 FROM hooks h WHERE h.id = source_id
                AND h.status = 'ready' AND CAST(metadata AS jsonb)->>'revision' = CAST(h.revision AS text)))
            OR (kind = 'creator' AND EXISTS (SELECT 1 FROM creators c WHERE c.id = source_id
                AND c.status = 'active' AND (:scopeCreator = '' OR c.name = :scopeCreator)
                AND CAST(metadata AS jsonb)->>'revision' = CAST(c.revision AS text)))
        )""")

    if benchmark_scope is not None:
        params["benchmarkId"], params["benchmarkUrl"], params["creatorId"] = benchmark_scope
        where.append("""(
            kind = 'memory'
            OR (kind = 'creator' AND source_id = :creatorId)
            OR (kind = 'script' AND EXISTS (SELECT 1 FROM research_script_links link
                WHERE link.script_id = source_id AND (
                    link.benchmark_id = :benchmarkId
                    OR link.source_snapshot->'benchmarkIds' @> jsonb_build_array(:benchmarkId)
                )))
            OR (kind = 'hook' AND :benchmarkUrl <> '' AND EXISTS (SELECT 1 FROM hooks h
                WHERE h.id = source_id AND h.source_url = :benchmarkUrl))
        )""")

    if generation_scope is None and kind in (None, "script"):
        where.append("""(kind <> 'script' OR EXISTS (
            SELECT 1 FROM scripts s WHERE s.id = source_id
              AND CAST(metadata AS jsonb)->>'version' = CAST(s.version AS text)
              AND CAST(metadata AS jsonb)->>'status' = s.status))""")
    if generation_scope is None and kind in (None, "memory"):
        where.append("""(kind <> 'memory' OR EXISTS (
            SELECT 1 FROM memories m WHERE 'memory:' || m.id = source_id AND m.status = 'active'))""")
    if generation_scope is None and kind in (None, "creator"):
        where.append("""(kind <> 'creator' OR EXISTS (
            SELECT 1 FROM creators c WHERE c.id = source_id AND c.status = 'active'))""")
    if generation_scope is None and kind in (None, "collection"):
        where.append("""(kind <> 'collection' OR EXISTS (
            SELECT 1 FROM collections col WHERE col.id = source_id AND col.status = 'active'))""")
    if generation_scope is None and kind in (None, "task") and (allowed_kinds is None or "task" in allowed_kinds):
        # Retract obsolete excerpts immediately, even before the deferred index refresh.
        where.append(f"""(kind <> 'task' OR source_id NOT LIKE 'research-benchmark:%' OR EXISTS (
            SELECT 1 {_BENCHMARK_FROM}
            WHERE {_BENCHMARK_ADOPTED} AND t.id = CAST(metadata AS jsonb)->>'taskId'
              AND b.video->>'id' = CAST(metadata AS jsonb)->>'videoId'
              AND {_BENCHMARK_DIGEST} = CAST(metadata AS jsonb)->>'sourceDigest'))""")
    config = await effective_llm_config()
    params["space"] = _embedding_space(config)
    index_ready = await _index_ready(params["space"])
    if not index_ready:
        # Do not hold a search request open for a full reindex; the debounced
        # knowledge sync builds the index and the next search can use it.
        from app.core import knowledge_sync
        knowledge_sync.touch("search")
    lexical_predicate = " AND ".join(w for w in where if w not in ("embedding IS NOT NULL", "embedding_space = :space")) or "TRUE"
    predicate = " AND ".join(where)
    async with session_factory() as session:
        if query:
            params.update(
                keyword_query=query[:KEYWORD_QUERY_LIMIT],
                top_k=top_k,
                rrf_offset=RRF_OFFSET,
            )
            use_lexical = not index_ready
            if not use_lexical:
                try:
                    params["vector"] = _vector_literal((await _embed_many([query], config))[0])
                except ApiError as exc:
                    if exc.status < 500:
                        raise
                    use_lexical = True
            if use_lexical:
                rows = (
                    await session.execute(_lexical_query(lexical_predicate), params)
                ).mappings().all()
            else:
                narrow_filter = bool(
                    kind is not None
                    or generation_scope is not None
                    or benchmark_scope is not None
                    or (allowed_kinds is not None and len(set(allowed_kinds) & set(KINDS)) < len(KINDS))
                )
                exact_dense = narrow_filter
                if top_k > HNSW_DEFAULT_CANDIDATES and not exact_dense:
                    await session.execute(
                        text("SELECT set_config('hnsw.ef_search', :size, true)"), {"size": str(top_k)}
                    )
                rows = (
                    await session.execute(_hybrid_query(predicate, exact_dense=exact_dense), params)
                ).mappings().all()
        elif not index_ready:
            rows = []
        else:
            rows = (
                await session.execute(
                    text(
                        f"""
                        SELECT id, kind, source_id, title, content, metadata, NULL AS score
                        FROM knowledge_documents
                        WHERE {predicate}
                        ORDER BY updated_at DESC, id
                        LIMIT :limit
                        """
                    ),
                    {**params, "limit": top_n},
                )
            ).mappings().all()
        if include_counts:
            count_filter = " AND ".join(filter(None, ["embedding_space = :space", standard_filter]))
            counts_rows = (await session.execute(text(f"""
                SELECT kind, count(*) FROM knowledge_documents WHERE {count_filter} GROUP BY kind
            """), {"space": params["space"]})).all()
            counts = {key: int(count) for key, count in counts_rows
                      if allowed_kinds is None or key in allowed_kinds}
            result.update(
                counts={kind_key: counts.get(kind_key, 0) for kind_key in KINDS},
                indexed=sum(counts.values()),
            )

    candidates = [_result(row) for row in rows]
    if query:
        candidate_ids = [row["id"] for row in candidates]
        candidates = rerank_candidates(params["keyword_query"], candidates)
        result["retrieval"] = {
            "topK": top_k,
            "topN": top_n,
            "candidateCount": len(candidates),
            "rerank": True,
            "candidateIds": candidate_ids,
            "reranked": [{"id": row["id"], "score": row.get("rerankScore")} for row in candidates],
            "selectedSources": [{key: row[key] for key in ("id", "kind", "sourceId")} for row in candidates[:top_n]],
        }
        log.info("knowledge_retrieval %s", json.dumps(result["retrieval"], ensure_ascii=False))
    result["results"] = candidates[:top_n]
    return result