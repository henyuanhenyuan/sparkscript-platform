"""Verify actual PostgreSQL retrieval with deterministic 1024-dimensional vectors."""

import json
import math
import os
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import knowledge, llm, model_settings
from app.core.scripts import writing_references as writing_references
from app.core.config import settings
from app.core.errors import ApiError


def vector(similarity):
    return [similarity, math.sqrt(1 - similarity ** 2), *([0] * 1022)]


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires a migrated disposable PostgreSQL database")
class KnowledgeHybridTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(engine.dispose)
        self.db = await engine.connect()
        self.addAsyncCleanup(self.db.close)
        transaction = await self.db.begin()
        self.addAsyncCleanup(transaction.rollback)
        factory = async_sessionmaker(self.db, join_transaction_mode="create_savepoint")
        config = {"provider": "ollama", "baseUrl": "http://knowledge-fixture.test", "embedModel": "fixture"}
        self.space = knowledge._embedding_space(config)
        self.enterContext(patch.object(knowledge, "session_factory", factory))
        self.enterContext(patch.object(model_settings, "_load", AsyncMock(return_value=config)))
        self.embed = self.enterContext(patch.object(llm, "embed", AsyncMock(return_value=[vector(1.0)])))

    async def add_document(self, id, title, content, *, similarity=0.0, kind="rule", metadata=None, space=None):
        await self.db.execute(text("""
            INSERT INTO knowledge_documents (id,kind,source_id,title,content,metadata,
                                             content_hash,updated_at,embedding,embedding_space)
            VALUES (:id,:kind,:id,:title,:content,:metadata,'fixture','2026-12-04T00:00:00Z',
                    CAST(:embedding AS vector),:space)
        """), {"id": id, "kind": kind, "title": title, "content": content, "metadata": json.dumps(metadata or {}),
               "embedding": json.dumps(vector(similarity)), "space": space or self.space})

    async def search(self, query, **filters):
        return (await knowledge.search_knowledge(query, **filters))["results"]

    async def test_chinese_phrase_and_model_recall_beyond_the_dense_candidates(self):
        for i in range(45):
            await self.add_document(f"dense-{i}", "素材", "展示杯底和包装", similarity=0.99 - i / 100)
        await self.add_document("exact-phrase", "拍摄指南", "拍摄首尾分镜时保持景别一致。")
        await self.add_document("exact-model", "材质", "本款采用316L不锈钢。")

        for query, expected in [("首尾分镜", "exact-phrase"), ("３１６Ｌ", "exact-model")]:
            with self.subTest(query=query):
                rows = await self.search(query, limit=3)
                by_id = {row["id"]: row for row in rows}
                self.assertIn(expected, by_id)
                self.assertEqual(by_id[expected]["score"], 0.0, "Cosine score still describes semantic similarity")
                scores = [row["hybridScore"] for row in rows]
                self.assertEqual(scores, sorted(scores, reverse=True))
                self.assertEqual(len(rows), len(by_id), "A result retrieved by both routes appears once")
                self.assertEqual((await self.search(query, limit=1))[0]["id"], expected)

    async def test_full_phrase_match_beats_distractors_with_one_common_word(self):
        for i in range(45):
            await self.add_document(f"dense-{i}", "素材", "拍摄前检查收音和背景", similarity=0.99 - i / 100)
        await self.add_document("exact-phrase", "拍摄指南", "拍摄首尾分镜时保持景别一致。")

        rows = await self.search("拍摄首尾分镜", limit=3)
        self.assertEqual(rows[0]["id"], "exact-phrase")

    async def test_changing_result_limit_keeps_the_same_ranked_prefix(self):
        for i in range(65):
            await self.add_document(f"dense-{i}", "素材", "展示杯底和包装", similarity=0.99 - i / 100)
        await self.add_document("keyword-only", "首尾分镜", "", similarity=0)
        await self.add_document("both", "说明", "首尾分镜", similarity=0.75)

        short = await self.search("首尾分镜", limit=1)
        long = await self.search("首尾分镜", limit=20)
        self.assertEqual(short, long[:1])

    async def test_both_routes_reward_the_same_document_and_track_text_updates(self):
        await self.add_document("dense-first", "画面", "前景摆放产品。", similarity=1.0)
        await self.add_document("both", "单手开盖", "对镜演示。", similarity=0.8)
        results = await self.search("单手开盖", limit=2)
        self.assertEqual([row["id"] for row in results], ["both", "dense-first"])

        await self.db.execute(text("UPDATE knowledge_documents SET title='分镜安排' WHERE id='both'"))
        results = await self.search("单手开盖", limit=2)
        self.assertEqual([row["id"] for row in results], ["dense-first", "both"])

    async def test_writing_scope_keeps_current_approved_versions_of_the_selected_benchmark(self):
        await self.db.execute(text("""
            INSERT INTO product_research (id,revision,payload,updated_at)
            VALUES ('hybrid-task',1,'{}',now())
        """))
        for name, status, version, indexed_version, benchmark, space in [
            ("eligible", "approved", 1, 1, "chosen", self.space),
            ("wrong-benchmark", "approved", 1, 1, "other", self.space),
            ("rejected", "rejected", 1, 1, "chosen", self.space),
            ("stale", "approved", 2, 1, "chosen", self.space),
            ("other-space", "approved", 1, 1, "chosen", "different-encoder"),
        ]:
            await self.db.execute(text("""
                INSERT INTO scripts (id,title,creator,product,status,version,segments,"references",facts,created_at,updated_at)
                VALUES (:name,:name,'达人甲','保温杯',:status,:version,'[]','[]','[]','2026-12-04','2026-12-04')
            """), {"name": name, "status": status, "version": version})
            await self.db.execute(text("""
                INSERT INTO research_script_links (script_id,task_id,benchmark_id)
                VALUES (:name,'hybrid-task',:benchmark)
            """), {"name": name, "benchmark": benchmark})
            await self.add_document(name, "单手开盖", "操作演示", kind="script", space=space,
                                    metadata={"status": status, "version": indexed_version},
                                    similarity=0.4 if name == "eligible" else 1.0)
        await self.add_document("hidden-kind", "单手开盖", "私人资料", kind="memory", similarity=1.0)

        filters = {"kind": "script", "allowed_kinds": ["script"], "generation_scope": ("保温杯", "达人甲"),
                   "benchmark_scope": ("chosen", "", "")}
        rows = await self.search("单手开盖", **filters)
        self.assertEqual([row["id"] for row in rows], ["eligible"])
        self.assertEqual(rows[0]["hybridScore"], 1.0)
        semantic_only = await self.search("展示操作的方法", **filters)
        self.assertEqual([row["id"] for row in semantic_only], ["eligible"])

        reads = []

        def record_read(_conn, _cursor, statement, _params, _context, _executemany):
            if statement.lstrip().upper().startswith(("SELECT ", "WITH ")):
                reads.append(statement)

        connection = self.db.sync_connection
        event.listen(connection, "before_cursor_execute", record_read)
        self.addCleanup(event.remove, connection, "before_cursor_execute", record_read)

        references = await writing_references.search_sources(
            "script", "单手开盖", ["script"], "保温杯", "达人甲", ("chosen", "", ""),
        )
        self.assertEqual(references, [{"id": "eligible", "kind": "script", "sourceId": "eligible",
                                      "title": "单手开盖", "content": "操作演示", "score": 0.4}])
        self.assertLessEqual(len(reads), 2, "Writing references need index readiness and ranking reads")

    async def test_public_search_restricts_both_routes_to_visible_kinds(self):
        await self.add_document("visible", "分镜", "拍摄素材", kind="rule")
        await self.add_document("hidden", "分镜", "团队约定", kind="memory", similarity=1)
        rows = await self.search("分镜", allowed_kinds=["rule"])
        self.assertEqual([row["id"] for row in rows], ["visible"])
        self.assertEqual(rows[0]["hybridScore"], 1.0)

        await self.add_document("other-library", "开场", "示例", kind="hook")
        result = await knowledge.search_knowledge("分镜", kind="rule", allowed_kinds=["rule", "hook"])
        self.assertEqual(result["results"], rows)
        self.assertEqual({kind: count for kind, count in result["counts"].items() if count}, {"rule": 1, "hook": 1})
        self.assertEqual(result["indexed"], 2)

    async def test_writing_search_reports_embedding_failure_for_review_fallback(self):
        await self.add_document("ready", "分镜", "拍摄素材")
        self.embed.return_value = []

        with self.assertRaises(ApiError) as unavailable:
            await writing_references.search_sources("memory", "单手开盖", ["memory"], "保温杯", "达人甲")
        self.assertEqual(unavailable.exception.status, 503)

    async def test_empty_browse_and_queries_without_keywords(self):
        await self.add_document("dense-first", "文案", "展示杯身。", similarity=1.0)
        await self.add_document("dense-second", "商品图", "瓶身细节。", similarity=0.5)

        browse = await self.search("   ", limit=2)
        self.embed.assert_not_awaited()
        self.assertTrue(all("score" not in row and "hybridScore" not in row for row in browse))

        results = await self.search("！?", limit=2)
        self.assertEqual([row["id"] for row in results], ["dense-first", "dense-second"])