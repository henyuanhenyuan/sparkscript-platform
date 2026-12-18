import json
import os
import unittest

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from research_workflow_test import migrate_research


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires the isolated PostgreSQL database")
class DirectionLocks(unittest.IsolatedAsyncioTestCase):
    async def test_only_known_automatic_camera_locks_are_retired(self):
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(engine.dispose)
        async with engine.connect() as conn:
            tx = await conn.begin()
            try:
                await conn.execute(text("CREATE TEMP TABLE scripts(id text PRIMARY KEY,segments text)"))
                await conn.execute(text("CREATE TEMP TABLE app_meta(key text PRIMARY KEY,value text)"))
                await conn.execute(text("CREATE TEMP TABLE research_script_links(script_id text,source_snapshot jsonb)"))
                parts = [{"id":"1","sectionId":"opening","sourceKind":"speech","benchmarkBoundary":"opening","speech":"原句"},
                         {"id":"2","sectionId":"opening","sourceKind":"image","speech":""}]
                await conn.execute(text("INSERT INTO scripts VALUES ('r',:parts),('other',:parts)"),{"parts":json.dumps(parts)})
                await conn.execute(text("INSERT INTO research_script_links VALUES ('r',jsonb_build_object('standardScript',true))"))
                boundary={"segmentId":"1","benchmarkQuote":True,"name":"对标原句"}
                auto={"segmentId":"2","benchmarkQuote":True,"name":"首尾分镜"}
                manual={"segmentId":"2","name":"人工复核"}
                rows=[boundary,auto,manual]
                await conn.execute(text("INSERT INTO app_meta VALUES ('sentence_locks:r',:locks),('sentence_locks:other',:locks)"),
                                   {"locks":json.dumps(rows)})
                await conn.run_sync(migrate_research,"0019_review_shooting_directions.py")
                values=dict((await conn.execute(text("SELECT key,value FROM app_meta"))).all())
                self.assertEqual(json.loads(values["sentence_locks:r"]),[boundary,manual])
                self.assertEqual(json.loads(values["sentence_locks:other"]),rows)
                self.assertEqual(json.loads(values["review_direction_locks_v19:r"]),[auto])
            finally:
                await tx.rollback()
