"""Transactional pgvector rebuild and database-call budget; use an isolated RESEARCH_TEST_DB."""
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import knowledge, llm, model_settings
from app.core.config import settings


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires the isolated PostgreSQL database")
class KnowledgeRebuildTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(self.engine.dispose)
        self.connection = await self.engine.connect()
        self.addAsyncCleanup(self.connection.close)
        transaction = await self.connection.begin()
        self.addAsyncCleanup(transaction.rollback)
        await self.connection.execute(text("""
            CREATE TEMP TABLE knowledge_documents (
                id text PRIMARY KEY, kind text NOT NULL, source_id text NOT NULL, chunk_index integer NOT NULL,
                title text NOT NULL, content text NOT NULL, metadata text NOT NULL, content_hash text NOT NULL,
                embedding vector(1024), embedding_space text NOT NULL DEFAULT '', updated_at text NOT NULL,
                UNIQUE(kind, source_id, chunk_index)
            )
        """))
        self.factory = async_sessionmaker(self.connection, expire_on_commit=False,
                                         join_transaction_mode="create_savepoint")
        self.writes = []

        def statement(conn, cursor, sql, parameters, context, executemany):
            normalized = sql.lstrip().upper()
            if normalized.startswith(("INSERT INTO KNOWLEDGE_DOCUMENTS", "UPDATE KNOWLEDGE_DOCUMENTS",
                                      "DELETE FROM KNOWLEDGE_DOCUMENTS")):
                self.writes.append(sql)

        event.listen(self.engine.sync_engine, "before_cursor_execute", statement)
        self.config = {"provider": "ollama", "baseUrl": "http://model.test", "embedModel": "embedding"}
        self.embedding_inputs = []

    async def rebuild(self, chunks, *, force=False):
        async def embeddings(values, *args, **kwargs):
            self.embedding_inputs.extend(values)
            return [[1.0] + [0.0] * 1023 for _ in values]

        with patch.object(knowledge, "session_factory", self.factory), \
             patch.object(model_settings, "_load", AsyncMock(return_value=self.config)), \
             patch.object(knowledge, "_collect_chunks", AsyncMock(return_value=chunks)), \
             patch.object(llm, "embed", side_effect=embeddings):
            return await knowledge.rebuild_knowledge(force=force)

    def chunks(self, count, *, prefix="script"):
        return [knowledge.Chunk("script", f"{prefix}_{i}", 0, f"Title {i}", f"Content {i}", {"version": i})
                for i in range(count)]

    async def test_many_changed_and_removed_documents_use_two_batched_writes(self):
        await self.rebuild(self.chunks(64, prefix="obsolete") + self.chunks(64))
        original_ids = dict((await self.connection.execute(text(
            "SELECT source_id,id FROM knowledge_documents WHERE source_id LIKE 'script_%'"
        ))).all())
        self.writes.clear()
        chunks = self.chunks(128)
        for chunk in chunks[:64]:
            chunk.content += " updated"
        result = await self.rebuild(chunks)
        rows = (await self.connection.execute(text(
            "SELECT id,source_id,title,content,metadata,content_hash,embedding::text AS vector FROM knowledge_documents"
        ))).mappings().all()
        self.assertEqual(result["embedded"], 128)
        self.assertEqual(result["removed"], 64)
        self.assertEqual(len(rows), 128)
        by_id = {row["source_id"]: row for row in rows}
        self.assertEqual(set(by_id), {chunk.source_id for chunk in chunks})
        for chunk in chunks:
            row = by_id[chunk.source_id]
            if chunk.source_id in original_ids:
                self.assertEqual(row["id"], original_ids[chunk.source_id])
            self.assertEqual((row["title"], row["content"]), (chunk.title, chunk.content))
            self.assertEqual(json.loads(row["metadata"]), chunk.metadata)
            self.assertEqual(row["content_hash"], knowledge._digest(chunk))
            self.assertEqual(json.loads(row["vector"]), [1] + [0] * 1023)
        self.assertLessEqual(len(self.writes), 2, "Rebuild should batch writes rather than await every row")

    async def test_unchanged_documents_keep_ids_and_need_no_writes(self):
        chunks = self.chunks(4)
        await self.rebuild(chunks)
        before = (await self.connection.execute(text("SELECT id FROM knowledge_documents ORDER BY id"))).scalars().all()
        self.writes.clear()
        result = await self.rebuild(chunks)
        after = (await self.connection.execute(text("SELECT id FROM knowledge_documents ORDER BY id"))).scalars().all()
        self.assertEqual(before, after)
        self.assertEqual((result["embedded"], result["skipped"], result["removed"]), (0, 4, 0))
        self.assertEqual(self.writes, [])

    async def test_failed_batch_preserves_the_previous_index(self):
        await self.rebuild(self.chunks(1, prefix="original"))
        invalid = self.chunks(2)
        invalid[1].title = None
        with self.assertRaises(IntegrityError):
            await self.rebuild(invalid)
        rows = (await self.connection.execute(text("SELECT source_id FROM knowledge_documents"))).scalars().all()
        self.assertEqual(rows, ["original_0"])

    async def test_metadata_updates_reuse_only_unchanged_text_in_the_current_space(self):
        chunks = self.chunks(2)
        await self.rebuild(chunks)
        before = (await self.connection.execute(text("""
            SELECT id, embedding::text FROM knowledge_documents WHERE source_id = 'script_0'
        """))).one()
        self.embedding_inputs.clear()
        chunks[0].metadata = {"version": 2, "status": "approved"}
        chunks[1].content = "修订口播"

        result = await self.rebuild(chunks)
        self.assertEqual(self.embedding_inputs, ["Title 1\n修订口播"])
        self.assertEqual((result["embedded"], result["skipped"]), (1, 1))
        updated = (await self.connection.execute(text("""
            SELECT id, embedding::text, metadata FROM knowledge_documents WHERE source_id = 'script_0'
        """))).one()
        self.assertEqual(updated[:2], before)
        self.assertEqual(json.loads(updated.metadata), {"version": 2, "status": "approved"})

        self.writes.clear()
        self.assertEqual((await self.rebuild(chunks))["skipped"], 2)
        self.assertEqual(self.writes, [])

        self.config["embedModel"] = "new-embedding"
        self.assertEqual((await self.rebuild(chunks))["embedded"], 2)
        self.assertEqual((await self.rebuild(chunks, force=True))["embedded"], 2)
