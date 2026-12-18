import json
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.auth import CurrentUser
from app.core.db import session_factory
from app.core.errors import ApiError
from app.core.knowledge_sync import touch as touch_knowledge
from app.core.scripts.repo import detail, feedback_from, load_script, review_from

SENTENCE_PATTERN = re.compile(r'[^。！？!?\n]+(?:[。！？!?]+[”’」』"]*|\n+|$)|[。！？!?\n]+')
MAX_SENTENCES = 80
JSON_SEPARATORS = (",", ":")
LESSON_PREFIX = "改稿避免｜"


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4()}"


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=JSON_SEPARATORS)


def split_speech(speech: str) -> list[str]:
    parts = SENTENCE_PATTERN.findall(speech)
    return parts if "".join(parts) == speech else [speech]


def sentence_segments(segments: list[dict]) -> list[dict]:
    used = {segment["id"] for segment in segments}
    result: list[dict] = []
    for segment in segments:
        parts = split_speech(segment.get("speech", ""))
        if len(parts) < 2:
            result.append(segment)
            continue
        for index, speech in enumerate(parts):
            identifier = f"{segment['id'][:75]}_line_{index + 1}"
            while identifier in used:
                identifier += "_"
            used.add(identifier)
            visual = segment.get("visual", "")
            result.append(
                {
                    **segment,
                    "id": identifier,
                    "label": f"{segment['label'][:90]} · {index + 1}",
                    "speech": speech,
                    "visual": f"【原段共用画面，逐句调整时可细化】{visual}" if visual else "",
                }
            )
    if len(result) > MAX_SENTENCES:
        raise ValueError("逐句内容超过80行，请先按拍摄段落拆成独立脚本；原稿未改动。")
    return result


def _segments_from(value: str) -> list[dict]:
    try:
        return json.loads(value or "[]")
    except json.JSONDecodeError:
        return []


async def _feedback_row(session, feedback_id: str):
    return (
        await session.execute(text("SELECT * FROM feedback WHERE id = :id"), {"id": feedback_id})
    ).mappings().first()


async def _remember_lessons(user: CurrentUser, script: dict, items: list[dict]) -> None:
    product = str(script.get("product") or "").strip()
    if not product:
        return
    title_base = str(script.get("title") or "").strip()
    now = timestamp()
    async with session_factory() as session:
        for item in items:
            reason = str(item.get("reason") or "").strip()
            if not reason:
                continue
            label = str(item.get("label") or item.get("segmentId") or "").strip()
            title = f"{LESSON_PREFIX}{title_base} · {label}"[:200]
            tags = "、".join(item.get("tags") or []) or "未标注"
            content = "\n".join(
                [
                    f"问题标签：{tags}",
                    f"修改理由：{reason[:3000]}",
                    f"参考视频：{item.get('referenceUrl') or '未提供'}",
                    f"来源脚本：《{title_base}》V{script.get('version') or 1} · {label}",
                ]
            )[:6000]
            await session.execute(
                text(
                    """
                    INSERT INTO memories (id, scope, scope_value, title, content, status, revision, author_name, created_at, updated_at)
                    VALUES (:id, 'product', :scope_value, :title, :content, 'active', 1, :author, :now, :now)
                    ON CONFLICT (scope, scope_value, title) DO UPDATE
                    SET content = EXCLUDED.content, status = 'active',
                        revision = memories.revision + 1, updated_at = EXCLUDED.updated_at
                    """
                ),
                {
                    "id": _uid("mem"),
                    "scope_value": product,
                    "title": title,
                    "content": content,
                    "author": user.name,
                    "now": now,
                },
            )
        await session.commit()


async def create_feedback(
    user: CurrentUser,
    script_id: str,
    segment_id: str,
    base_version: int,
    proposed_text: str,
    proposed_visual: str,
    reason: str,
    tags: list[str],
    reference_url: str,
) -> dict:
    script = await load_script(script_id)
    if script["status"] == "rejected":
        raise ApiError(409, "这条稿件已否决，撤销后可继续反馈。")
    if any(lock["segmentId"] == segment_id for lock in script.get("sentenceLocks") or []):
        raise ApiError(409, "这句已确认OK，请先解除锁定再反馈。")

    async with session_factory() as session:
        source = (
            await session.execute(
                text("SELECT segments FROM script_versions WHERE script_id = :sid AND number = :number"),
                {"sid": script_id, "number": base_version},
            )
        ).mappings().first()
        if not source:
            raise ApiError(409, "所选原稿版本不存在，请刷新后重新选择。")
        segment = next(
            (part for part in _segments_from(source["segments"]) if part.get("id") == segment_id),
            None,
        )
        if not segment:
            raise ApiError(400, "这段内容不属于所选原稿版本。")
        current = next(
            (part for part in script["segments"] if part.get("id") == segment_id), None
        )
        if current != segment:
            raise ApiError(409, "这句已有新修改，请刷新这句后再反馈；输入仍保留。")

        locks_raw = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"),
                {"key": f"sentence_locks:{script_id}"},
            )
        ).scalar_one_or_none()
        locks_raw = locks_raw if locks_raw is not None else "[]"

        feedback_id = _uid("feedback")
        now = timestamp()
        result = await session.execute(
            text(
                """
                INSERT INTO feedback (
                    id, script_id, segment_id, base_version, original_text,
                    proposed_text, proposed_visual, reason, tags, reference_url, author_name,
                    author_session_id, status, revision, created_at, updated_at
                )
                SELECT :id, :script_id, :segment_id, :base_version, :original_text,
                       :proposed_text, :proposed_visual, :reason, :tags, :reference_url, :author_name,
                       :author_id, 'submitted', 1, :now, :now
                FROM scripts s
                WHERE s.id = :script_id AND s.status != 'rejected' AND s.version = :version
                  AND COALESCE(
                      (SELECT value FROM app_meta WHERE key = 'sentence_locks:' || s.id), '[]'
                  ) = :locks
                """
            ),
            {
                "id": feedback_id,
                "script_id": script_id,
                "segment_id": segment_id,
                "base_version": base_version,
                "original_text": segment.get("speech", ""),
                "proposed_text": proposed_text,
                "proposed_visual": proposed_visual,
                "reason": reason,
                "tags": _dump(tags),
                "reference_url": reference_url,
                "author_name": user.name,
                "author_id": user.id,
                "now": now,
                "version": script["version"],
                "locks": locks_raw,
            },
        )
        if not result.rowcount:
            raise ApiError(409, "这条稿件已否决，反馈未保存，请刷新状态。")
        await session.execute(
            text(
                """
                UPDATE scripts SET status = 'in_review', updated_at = :now
                WHERE id = :script_id AND status != 'rejected'
                  AND EXISTS (SELECT 1 FROM feedback WHERE id = :feedback_id)
                """
            ),
            {"now": now, "script_id": script_id, "feedback_id": feedback_id},
        )
        row = await _feedback_row(session, feedback_id)
        await session.commit()
    await _remember_lessons(
        user,
        script,
        [
            {
                "label": segment.get("label") or segment_id,
                "reason": reason,
                "tags": tags,
                "referenceUrl": reference_url,
            }
        ],
    )
    touch_knowledge("feedback")
    return feedback_from(row, user.id)


async def create_feedbacks_batch(user: CurrentUser, script_id: str, items: list[dict]) -> dict:
    if not items:
        raise ApiError(400, "请至少填写一条反馈。")
    script = await load_script(script_id)
    if script["status"] == "rejected":
        raise ApiError(409, "这条稿件已否决，撤销后可继续反馈。")
    locked_ids = {lock["segmentId"] for lock in script.get("sentenceLocks") or []}
    base_version = script["version"]
    now = timestamp()
    created: list[str] = []
    async with session_factory() as session:
        source = (
            await session.execute(
                text("SELECT segments FROM script_versions WHERE script_id = :sid AND number = :number"),
                {"sid": script_id, "number": base_version},
            )
        ).mappings().first()
        if not source:
            raise ApiError(409, "当前原稿版本不存在，请刷新后重试。")
        source_segments = {part.get("id"): part for part in _segments_from(source["segments"])}
        current_segments = {part.get("id"): part for part in script["segments"]}
        locks_raw = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"),
                {"key": f"sentence_locks:{script_id}"},
            )
        ).scalar_one_or_none()
        locks_raw = locks_raw if locks_raw is not None else "[]"
        prepared = []
        for item in items:
            segment_id = item["segmentId"]
            if segment_id in locked_ids:
                raise ApiError(409, "有句子已确认OK，请先解除锁定再反馈。")
            segment = source_segments.get(segment_id)
            if not segment or current_segments.get(segment_id) != segment:
                raise ApiError(409, "有句子已更新，请刷新后重新填写。")
            feedback_id = _uid("feedback")
            prepared.append(
                {
                    "id": feedback_id,
                    "segment_id": segment_id,
                    "original_text": segment.get("speech", ""),
                    "proposed_text": item["proposedText"],
                    "proposed_visual": item["proposedVisual"],
                    "reason": item["reason"],
                    "tags": _dump(item["tags"]),
                    "reference_url": item["referenceUrl"],
                }
            )
        for entry in prepared:
            result = await session.execute(
                text(
                    """
                    INSERT INTO feedback (
                        id, script_id, segment_id, base_version, original_text,
                        proposed_text, proposed_visual, reason, tags, reference_url, author_name,
                        author_session_id, status, revision, created_at, updated_at
                    )
                    SELECT :id, :script_id, :segment_id, :base_version, :original_text,
                           :proposed_text, :proposed_visual, :reason, :tags, :reference_url, :author_name,
                           :author_id, 'submitted', 1, :now, :now
                    FROM scripts s
                    WHERE s.id = :script_id AND s.status != 'rejected' AND s.version = :version
                      AND COALESCE(
                          (SELECT value FROM app_meta WHERE key = 'sentence_locks:' || s.id), '[]'
                      ) = :locks
                    """
                ),
                {
                    **entry,
                    "script_id": script_id,
                    "base_version": base_version,
                    "author_name": user.name,
                    "author_id": user.id,
                    "now": now,
                    "version": base_version,
                    "locks": locks_raw,
                },
            )
            if not result.rowcount:
                await session.rollback()
                raise ApiError(409, "稿件状态已变化，反馈未保存，请刷新后重试。")
            created.append(entry["id"])
        await session.execute(
            text(
                """
                UPDATE scripts SET status = 'in_review', updated_at = :now
                WHERE id = :script_id AND status != 'rejected'
                  AND EXISTS (SELECT 1 FROM feedback WHERE id = ANY(:ids))
                """
            ),
            {"now": now, "script_id": script_id, "ids": created},
        )
        rows = (
            await session.execute(
                text("SELECT * FROM feedback WHERE id = ANY(:ids) ORDER BY created_at, id"),
                {"ids": created},
            )
        ).mappings().all()
        await session.commit()
    await _remember_lessons(
        user,
        script,
        [
            {
                "label": (source_segments.get(item["segmentId"]) or {}).get("label") or item["segmentId"],
                "reason": item["reason"],
                "tags": item["tags"],
                "referenceUrl": item["referenceUrl"],
            }
            for item in items
        ],
    )
    touch_knowledge("feedback")
    return {"feedback": [feedback_from(row, user.id) for row in rows], "count": len(rows)}


async def update_feedback(
    user: CurrentUser,
    feedback_id: str,
    expected_revision: int,
    proposed_text: str,
    proposed_visual: str,
    reason: str,
    tags: list[str],
    reference_url: str,
) -> dict:
    async with session_factory() as session:
        record = await _feedback_row(session, feedback_id)
        if not record:
            raise ApiError(404, "找不到这条反馈。")
        script = await load_script(str(record["script_id"]))
        if script["status"] == "rejected":
            raise ApiError(409, "这条稿件已否决，撤销后可继续反馈。")
        if record["author_session_id"] != user.id:
            raise ApiError(403, "只能修改自己保存的反馈草稿。")
        if record["status"] != "draft":
            raise ApiError(409, "这条反馈已进入待修改或已处理，请另存一条补充反馈。")

        now = timestamp()
        result = await session.execute(
            text(
                """
                UPDATE feedback
                SET proposed_text = :proposed_text, proposed_visual = :proposed_visual,
                    reason = :reason, tags = :tags, reference_url = :reference_url, status = 'submitted',
                    revision = revision + 1, updated_at = :now
                WHERE id = :id AND author_session_id = :author_id
                  AND status = 'draft' AND revision = :revision
                  AND EXISTS (
                      SELECT 1 FROM scripts
                      WHERE scripts.id = feedback.script_id AND scripts.status != 'rejected'
                  )
                """
            ),
            {
                "proposed_text": proposed_text,
                "proposed_visual": proposed_visual,
                "reason": reason,
                "tags": _dump(tags),
                "reference_url": reference_url,
                "now": now,
                "id": feedback_id,
                "author_id": user.id,
                "revision": expected_revision,
            },
        )
        if not result.rowcount:
            raise ApiError(409, "反馈已被更新，请刷新后再编辑。")
        await session.execute(
            text(
                """
                UPDATE scripts SET status = 'in_review', updated_at = :now
                WHERE id = :script_id AND status != 'rejected'
                  AND EXISTS (
                      SELECT 1 FROM feedback
                      WHERE id = :id AND author_session_id = :author_id
                        AND status = 'submitted' AND revision = :revision
                  )
                """
            ),
            {
                "now": now,
                "script_id": record["script_id"],
                "id": feedback_id,
                "author_id": user.id,
                "revision": expected_revision + 1,
            },
        )
        row = await _feedback_row(session, feedback_id)
        await session.commit()
    segment = next(
        (part for part in script.get("segments") or [] if part.get("id") == record["segment_id"]),
        {},
    )
    await _remember_lessons(
        user,
        script,
        [
            {
                "label": segment.get("label") or record["segment_id"],
                "reason": reason,
                "tags": tags,
                "referenceUrl": reference_url,
            }
        ],
    )
    touch_knowledge("feedback")
    return feedback_from(row, user.id)


async def submit_review(user: CurrentUser, script_id: str, feedback_ids: list[str]) -> tuple[dict, bool]:
    ordered = sorted(feedback_ids)
    script = await load_script(script_id)
    if script["status"] == "rejected":
        raise ApiError(409, "这条稿件已否决，撤销后可继续反馈。")

    async with session_factory() as session:
        existing = (
            await session.execute(
                text(
                    """
                    SELECT * FROM reviews
                    WHERE script_id = :sid AND author_session_id = :author_id
                    ORDER BY created_at DESC, id DESC
                    """
                ),
                {"sid": script_id, "author_id": user.id},
            )
        ).mappings().all()
        for entry in existing:
            try:
                stored = sorted(json.loads(entry["feedback_ids"] or "[]"))
            except json.JSONDecodeError:
                stored = []
            if stored == ordered:
                return review_from(entry), False

        placeholders = ", ".join(f":id{i}" for i in range(len(ordered)))
        id_params = {f"id{i}": value for i, value in enumerate(ordered)}
        selected = (
            await session.execute(
                text(f"SELECT * FROM feedback WHERE id IN ({placeholders})"),
                id_params,
            )
        ).mappings().all()
        if len(selected) != len(ordered) or any(
            str(item["script_id"]) != script_id or item["author_session_id"] != user.id
            for item in selected
        ):
            raise ApiError(403, "只能提交当前脚本中自己的反馈。")
        if any(item["status"] not in ("draft", "submitted") for item in selected):
            raise ApiError(409, "部分反馈已处理，请刷新反馈列表。")

        review_id = _uid("review")
        now = timestamp()
        result = await session.execute(
            text(
                f"""
                INSERT INTO reviews (
                    id, script_id, author_name, author_session_id, status, feedback_ids, created_at
                )
                SELECT :id, :sid, :author_name, :author_id, 'pending', :feedback_ids, :now
                FROM scripts s
                WHERE s.id = :sid AND s.status != 'rejected'
                  AND (
                      SELECT count(*) FROM feedback
                      WHERE id IN ({placeholders}) AND script_id = :sid
                        AND author_session_id = :author_id AND status IN ('draft', 'submitted')
                  ) = :count
                  AND NOT EXISTS (
                      SELECT 1 FROM reviews r,
                          jsonb_array_elements_text(r.feedback_ids::jsonb) picked
                      WHERE r.script_id = :sid AND picked.value IN ({placeholders})
                  )
                """
            ),
            {
                "id": review_id,
                "sid": script_id,
                "author_name": user.name,
                "author_id": user.id,
                "feedback_ids": _dump(ordered),
                "now": now,
                "count": len(ordered),
                **id_params,
            },
        )
        if not result.rowcount:
            raise ApiError(409, "反馈状态已改变，请刷新后重试。")
        await session.execute(
            text(
                f"""
                UPDATE feedback SET status = 'submitted', revision = revision + 1, updated_at = :now
                WHERE id IN ({placeholders})
                  AND EXISTS (SELECT 1 FROM reviews WHERE id = :review_id)
                """
            ),
            {"now": now, "review_id": review_id, **id_params},
        )
        await session.execute(
            text(
                """
                UPDATE scripts SET status = 'in_review', updated_at = :now
                WHERE id = :sid AND status != 'rejected'
                  AND EXISTS (SELECT 1 FROM reviews WHERE id = :review_id)
                """
            ),
            {"now": now, "sid": script_id, "review_id": review_id},
        )
        row = (
            await session.execute(text("SELECT * FROM reviews WHERE id = :id"), {"id": review_id})
        ).mappings().first()
        await session.commit()
    touch_knowledge("feedback")
    return review_from(row), True


async def edit_sentences(user: CurrentUser, script_id: str, action: dict) -> dict:
    script = await load_script(script_id)
    if script["status"] == "rejected":
        return await detail(script_id, user)

    if action["action"] == "prepare":
        if script.get("sentenceMode") or script["status"] == "approved":
            return await detail(script_id, user)
        async with session_factory() as session:
            pending = (
                await session.execute(
                    text(
                        """
                        SELECT id FROM feedback
                        WHERE script_id = :sid AND status IN ('draft', 'submitted') LIMIT 1
                        """
                    ),
                    {"sid": script_id},
                )
            ).first()
            now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
            running = (
                await session.execute(
                    text(
                        """
                        SELECT script_id FROM rewrite_jobs
                        WHERE script_id = :sid AND status = 'running' AND lease_until > :now
                        """
                    ),
                    {"sid": script_id, "now": now_ms},
                )
            ).first()
            if pending or running:
                return await detail(script_id, user)

            try:
                next_segments = sentence_segments(script["segments"])
            except ValueError as error:
                raise ApiError(400, str(error))

            now = timestamp()
            mutation = _uid("sentence")
            segments_json = _dump(next_segments)
            result = await session.execute(
                text(
                    """
                    UPDATE scripts
                    SET segments = :segments, version = version + 1,
                        updated_at = :now, mutation_key = :mutation
                    WHERE id = :sid AND version = :version
                      AND status NOT IN ('approved', 'rejected')
                      AND NOT EXISTS (
                          SELECT 1 FROM feedback
                          WHERE script_id = :sid AND status IN ('draft', 'submitted')
                      )
                      AND NOT EXISTS (
                          SELECT 1 FROM app_meta WHERE key = 'sentence_mode:' || :sid
                      )
                    """
                ),
                {
                    "segments": segments_json,
                    "now": now,
                    "mutation": mutation,
                    "sid": script_id,
                    "version": script["version"],
                },
            )
            if result.rowcount:
                await session.execute(
                    text(
                        """
                        INSERT INTO script_versions (
                            id, script_id, number, segments, summary, author_name, created_at
                        )
                        SELECT :vid, id, version, segments, :summary, :author_name, :now
                        FROM scripts WHERE id = :sid AND mutation_key = :mutation
                        """
                    ),
                    {
                        "vid": _uid("version"),
                        "summary": "按原文逐句对应，未改写文案；原段画面保留为共用说明。",
                        "author_name": user.name,
                        "now": now,
                        "sid": script_id,
                        "mutation": mutation,
                    },
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO app_meta (key, value)
                        SELECT 'sentence_mode:' || id, 'true' FROM scripts
                        WHERE id = :sid AND mutation_key = :mutation
                        ON CONFLICT (key) DO NOTHING
                        """
                    ),
                    {"sid": script_id, "mutation": mutation},
                )
            await session.commit()
            if not result.rowcount:
                return await detail(script_id, user)
        touch_knowledge("scripts")
        return await detail(script_id, user)

    if script["version"] != action["expectedVersion"]:
        raise ApiError(409, "稿件已更新，请刷新后确认这句。")
    segment = next(
        (part for part in script["segments"] if part.get("id") == action["segmentId"]), None
    )
    if not segment:
        raise ApiError(404, "找不到这句。")
    lock_key = f"sentence_locks:{script_id}"
    async with session_factory() as session:
        version = (await session.execute(text("SELECT version FROM scripts WHERE id=:id FOR UPDATE"),
                                         {"id": script_id})).scalar_one_or_none()
        if version != action["expectedVersion"]:
            raise ApiError(409, "稿件已更新，请刷新后确认这句。")
        if action["locked"]:
            pending = (
                await session.execute(
                    text(
                        """
                        SELECT id FROM feedback
                        WHERE script_id = :sid AND segment_id = :segment_id
                          AND status = 'submitted' LIMIT 1
                        """
                    ),
                    {"sid": script_id, "segment_id": segment["id"]},
                )
            ).first()
            if pending:
                raise ApiError(409, "这句的反馈还在处理中，完成后再标记OK。")

        current_row = (
            await session.execute(
                text("SELECT value FROM app_meta WHERE key = :key"), {"key": lock_key}
            )
        ).scalar_one_or_none()
        current = current_row if current_row is not None else "[]"
        if any(lock.get("benchmarkQuote") and lock.get("segmentId") == segment["id"] for lock in json.loads(current)):
            raise ApiError(409, "这段是已确认的对标原话。请在研究任务中核对原句并重新生成。")
        try:
            locks = [
                lock for lock in json.loads(current) if lock.get("segmentId") != segment["id"]
            ]
        except json.JSONDecodeError:
            locks = []
        if action["locked"]:
            locks.append(
                {
                    "segmentId": segment["id"],
                    "speech": segment.get("speech", ""),
                    "visual": segment.get("visual", ""),
                    "name": user.name,
                    "at": timestamp(),
                }
            )
        result = await session.execute(
            text(
                """
                INSERT INTO app_meta (key, value)
                SELECT :key, :value FROM scripts s
                WHERE s.id = :sid AND s.version = :version
                  AND COALESCE((SELECT value FROM app_meta WHERE key = :key), '[]') = :current
                  AND NOT EXISTS (
                      SELECT 1 FROM feedback f
                      WHERE f.script_id = :sid AND f.segment_id = :segment_id
                        AND f.status = 'submitted' AND :locking = 1
                  )
                ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                """
            ),
            {
                "key": lock_key,
                "value": _dump(locks),
                "sid": script_id,
                "version": script["version"],
                "current": current,
                "segment_id": segment["id"],
                "locking": 1 if action["locked"] else 0,
            },
        )
        if not result.rowcount:
            raise ApiError(409, "这句状态已变化，请刷新后重试。")
        await session.commit()
    return await detail(script_id, user)