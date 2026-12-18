import json
from pathlib import Path

from sqlalchemy import text

from app.core.config import settings
from app.core.db import session_factory


async def seed_workbench_data() -> None:
    path = Path(settings.seed_path)
    if not path.exists():
        return
    data = json.loads(path.read_text(encoding="utf-8"))

    async with session_factory() as session:
        marker = await session.execute(text("""
            INSERT INTO app_meta (key,value) VALUES ('initial_workbench_data_loaded','1')
            ON CONFLICT DO NOTHING RETURNING key
        """))
        if marker.scalar_one_or_none() is None:
            return
        existing = (await session.execute(text("SELECT count(*) FROM scripts"))).scalar_one()
        if existing:
            await session.commit()
            return

        for script in data.get("scripts", []):
            await session.execute(
                text(
                    """
                    INSERT INTO scripts (
                        id, title, creator, product, status, version, segments,
                        "references", facts, created_at, updated_at
                    ) VALUES (
                        :id, :title, :creator, :product, :status, :version, :segments,
                        :references, :facts, :created_at, :updated_at
                    ) ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": script["id"],
                    "title": script["title"],
                    "creator": script["creator"],
                    "product": script["product"],
                    "status": script["status"],
                    "version": script["version"],
                    "segments": json.dumps(script["segments"], ensure_ascii=False),
                    "references": json.dumps(script["references"], ensure_ascii=False),
                    "facts": json.dumps(script["facts"], ensure_ascii=False),
                    "created_at": script["createdAt"],
                    "updated_at": script["updatedAt"],
                },
            )

        for version in data.get("versions", []):
            await session.execute(
                text(
                    """
                    INSERT INTO script_versions (
                        id, script_id, number, segments, summary, author_name, created_at
                    ) VALUES (
                        :id, :script_id, :number, :segments, :summary, :author_name, :created_at
                    ) ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": version["id"],
                    "script_id": version["scriptId"],
                    "number": version["number"],
                    "segments": json.dumps(version["segments"], ensure_ascii=False),
                    "summary": version["summary"],
                    "author_name": version["authorName"],
                    "created_at": version["createdAt"],
                },
            )

        for item in data.get("feedback", []):
            await session.execute(
                text(
                    """
                    INSERT INTO feedback (
                        id, script_id, segment_id, base_version, original_text,
                        proposed_text, proposed_visual, reason, tags, author_name,
                        author_session_id, status, revision, created_at, updated_at, resolution
                    ) VALUES (
                        :id, :script_id, :segment_id, :base_version, :original_text,
                        :proposed_text, :proposed_visual, :reason, :tags, :author_name,
                        'imported_history', :status, :revision, :created_at, :updated_at, :resolution
                    ) ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": item["id"],
                    "script_id": item["scriptId"],
                    "segment_id": item["segmentId"],
                    "base_version": item["baseVersion"],
                    "original_text": item["originalText"],
                    "proposed_text": item["proposedText"],
                    "proposed_visual": item["proposedVisual"],
                    "reason": item["reason"],
                    "tags": json.dumps(item["tags"], ensure_ascii=False),
                    "author_name": item["authorName"],
                    "status": item["status"],
                    "revision": item["revision"],
                    "created_at": item["createdAt"],
                    "updated_at": item["updatedAt"],
                    "resolution": item.get("resolution"),
                },
            )

        for rule in data.get("rules", []):
            await session.execute(
                text(
                    """
                    INSERT INTO rules (id, title, detail, example)
                    VALUES (:id, :title, :detail, :example)
                    ON CONFLICT (id) DO NOTHING
                    """
                ),
                {
                    "id": rule["id"],
                    "title": rule["title"],
                    "detail": rule["detail"],
                    "example": rule.get("example"),
                },
            )

        await session.commit()
