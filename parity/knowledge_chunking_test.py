"""Source-aware knowledge chunks and the passages actually passed to writing."""

import json
import os
import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import knowledge, llm, model_settings
from app.core.research import store as research_store
from app.core.scripts import writing_references as writing_references
from app.core.config import settings
from app.core.knowledge_chunks import transcript_blocks


class WritingExcerptTests(unittest.IsolatedAsyncioTestCase):
    def test_oversized_slice_retains_its_source_envelope_without_exact_sub_times(self):
        raw = "检查刻度是否清楚。" * 90
        source = {"transcript": raw, "speech": {"status": "ready", "slices": [
            {"index": 1, "startMs": 10, "endMs": 1000, "text": raw},
        ]}}
        blocks = transcript_blocks(source)
        self.assertGreater(len(blocks), 1)
        self.assertEqual("".join(block.content for block in blocks), raw)
        for block in blocks:
            self.assertNotIn("startMs", block.metadata)
            self.assertEqual(block.metadata["sourceTimeRange"], {"startMs": 10, "endMs": 1000})

    def test_timestamp_association_rejects_a_different_video_asset(self):
        source = {"url": "https://www.douyin.com/video/1234567890", "transcript": "原始口播。",
                  "speech": {"assetId": "dy_9999999999", "status": "ready", "slices": [
                      {"index": 1, "startMs": 10, "endMs": 1000, "text": "原始口播。"},
                  ]}}
        blocks = transcript_blocks(source)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].content, "原始口播。")
        self.assertEqual(blocks[0].metadata, {})

    def test_early_sentence_boundary_is_preferred_to_cutting_a_sentence(self):
        first = "以下是演示办法。\n\n"
        second = "检查相同位置的反光效果" * 54 + "。"
        source = first + second
        self.assertGreater(len(source), 600)
        self.assertLessEqual(len(second), 600)
        self.assertEqual(knowledge._split(source), [first, second])

    async def test_retrieved_block_reaches_prompt_in_full(self):
        content = "同一卖点的前文说明。" * 30 + "最后一帧从侧面拍清刻度。"
        hit = {"id": "hit", "kind": "script", "sourceId": "draft", "title": "卖点一", "content": content}
        with patch.object(knowledge, "search_knowledge", AsyncMock(return_value={"results": [hit]})):
            refs = await writing_references.search_sources("script", "刻度", ["script"], "杯", "达人")
        self.assertEqual(writing_references.prompt_references(refs)[0]["摘录"], content)

    async def test_exact_memory_uses_relevant_chunk_from_current_revision(self):
        late = "完整保留：最后一镜使用顶光，圆点标注在左侧。"
        hit = {"id": "chunk-2", "kind": "memory", "sourceId": "memory:a", "title": "拍摄约定",
               "content": late, "metadata": {"revision": 2}}
        memory = {"id": "a", "scope": "product", "revision": 2, "title": "拍摄约定",
                  "content": "前面的常规画面。" * 60 + "\n\n" + late}
        with patch.object(knowledge, "search_knowledge", AsyncMock(return_value={"results": [hit]})), \
             patch.object(writing_references, "memories_for_script", AsyncMock(return_value=[memory])):
            refs = await writing_references.search_sources("memory", "顶光", ["memory"], "杯", "达人")
        self.assertEqual([(r["id"], r["content"], r["scope"]) for r in refs], [("chunk-2", late, "product")])


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "requires a migrated disposable PostgreSQL database")
class ChunkingDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        self.addAsyncCleanup(engine.dispose)
        self.db = await engine.connect()
        self.addAsyncCleanup(self.db.close)
        transaction = await self.db.begin()
        self.addAsyncCleanup(transaction.rollback)
        factory = async_sessionmaker(self.db, join_transaction_mode="create_savepoint")
        self.enterContext(patch.object(knowledge, "session_factory", factory))
        self.enterContext(patch.object(research_store, "session_factory", factory))
        config = {"provider": "ollama", "baseUrl": "http://chunk-fixture.test", "embedModel": "fixture"}
        self.enterContext(patch.object(model_settings, "_load", AsyncMock(return_value=config)))

        async def embed(values, **_kwargs):
            return [[1] + [0] * 1023 for _ in values]

        self.embed = self.enterContext(patch.object(llm, "embed", AsyncMock(side_effect=embed)))

    async def test_existing_standard_draft_restores_sections_using_original_row_ids(self):
        from app.core.scripts.standard_scripts import five_sections, get_standard_script, production_rows

        template = get_standard_script("blush-countdown")
        sections = five_sections(template)
        rows, _ = production_rows(template)
        chosen = [(number, row) for number, row in rows if sections[number] == "point-1"][:2]
        parts = [{"id": f"standard-line-{number}", "standardScriptId": template["id"], "sourceLine": number,
                  "sourceParagraph": row["paragraph"], "label": f"第{number}行具体拍法",
                  "speech": f"第{number}句口播。", "visual": f"第{number}行画面。"} for number, row in chosen]
        await self.db.execute(text("""
            INSERT INTO scripts (id,title,creator,product,status,version,segments,"references",facts,created_at,updated_at)
            VALUES ('old-standard','旧标准稿','达人甲','保温杯','approved',1,:parts,'[]','[]','2026-12-04','2026-12-04')
        """), {"parts": json.dumps(parts, ensure_ascii=False)})
        blocks = [c for c in await knowledge._collect_chunks() if c.source_id == "old-standard"]
        self.assertEqual([c.metadata["sectionId"] for c in blocks], ["point-1"])
        self.assertEqual(blocks[0].metadata["segmentIds"], [p["id"] for p in parts])
        self.assertIn(parts[-1]["visual"], blocks[0].content)

    async def test_standard_rows_keep_five_sections_frame_links_and_paragraphs(self):
        chunks = [c for c in await knowledge._collect_chunks() if c.metadata.get("source") == "standard_scripts"]
        grouped = {}
        for chunk in chunks:
            grouped.setdefault(chunk.metadata["standardScriptId"], []).append(chunk)
        self.assertEqual(len(grouped), 10)
        from app.core.scripts.standard_scripts import get_standard_script

        for standard_id, blocks in grouped.items():
            source = get_standard_script(standard_id)
            expected = {line["paragraph"] for line in source["lines"] if line["kind"] in {"speech", "direction", "image"}}
            paragraphs = {number for chunk in blocks for number in chunk.metadata["sourceParagraphs"]}
            self.assertEqual(paragraphs, expected)
            self.assertEqual({c.metadata["sectionId"] for c in blocks}, {"opening", "point-1", "point-2", "point-3", "closing"})
            files = {name for c in blocks for name in c.metadata["referenceImages"]}
            self.assertEqual(files, {name for line in source["lines"] for name in line["images"]})
            self.assertTrue(all(len(c.content) <= 600 for c in blocks))

        await knowledge.rebuild_knowledge()
        hidden = await knowledge.search_knowledge("分镜", kind="standard", allowed_kinds=["standard"])
        self.assertFalse(any(row["metadata"].get("source") == "standard_scripts" for row in hidden["results"]))
        allowed = await knowledge.search_knowledge("分镜", kind="standard", allowed_kinds=["standard", "task"])
        self.assertGreater(allowed["counts"]["standard"], hidden["counts"]["standard"])

    async def test_legacy_script_keeps_the_voice_and_camera_in_its_own_section(self):
        parts = [
            {"id": "a", "label": "开头", "speech": "看杯盖。", "visual": "桌面俯拍。"},
            {"id": "b", "label": "塑品卖点1", "speech": "单手打开。", "visual": "跟随拇指。"},
            {"id": "c", "label": "塑品卖点2", "speech": "看看刻度。", "visual": "切杯侧标记。"},
            {"id": "d", "label": "结尾", "speech": "带它出门。", "visual": "门口全景。"},
        ]
        refs = [{"name": "本期对标", "url": "https://example.test/reference", "scope": "分镜"}]
        await self.db.execute(text("""
            INSERT INTO scripts (id,title,creator,product,status,version,segments,"references",facts,created_at,updated_at)
            VALUES ('chunk-script','分镜样稿','达人甲','保温杯','approved',2,:parts,:refs,'[]','2026-12-04','2026-12-04')
        """), {"parts": json.dumps(parts, ensure_ascii=False), "refs": json.dumps(refs, ensure_ascii=False)})
        blocks = [c for c in await knowledge._collect_chunks() if c.source_id == "chunk-script"]
        selected = [c for c in blocks if "单手打开" in c.content]
        self.assertEqual(len(selected), 1)
        self.assertIn("跟随拇指", selected[0].content)
        self.assertNotIn("看看刻度", selected[0].content)
        self.assertEqual(selected[0].metadata["segmentIds"], ["b"])
        self.assertEqual(selected[0].metadata["version"], 2)
        self.assertEqual(selected[0].metadata["references"], refs)

    async def test_only_current_selected_transcripts_are_searchable_with_honest_times(self):
        task = research_store.new_task("https://example.test/item", "保温杯", "保温杯", 10, 10)
        timed = {"id": "chosen", "title": "对标片段", "url": "https://example.test/video", "transcript": "打开杯盖。\n看侧边刻度。",
                 "speech": {"status": "ready", "slices": [
                     {"index":1,"startMs":2000,"endMs":4000,"text":"打开杯盖。"},
                     {"index":2,"startMs":4300,"endMs":6300,"text":"看侧边刻度。"},
                 ]}}
        untimed = {**timed, "id": "edited", "transcript": "人工改过的口播。"}
        hidden = {**timed, "id": "hidden", "transcript": "尚未采用的资料。"}
        task.update(benchmarks=[timed, untimed, hidden], acceptedIds=["chosen", "edited"])
        await self.db.execute(text("""
            INSERT INTO product_research(id,revision,payload,updated_at)
            VALUES (:id,1,CAST(:payload AS jsonb),now())
        """), {"id": task["id"], "payload": research_store.dump(task)})

        first = await knowledge.rebuild_knowledge()
        self.assertGreater(first["embedded"], 0)
        self.assertEqual((await knowledge.rebuild_knowledge())["embedded"], 0, "Unchanged blocks can reuse vectors")
        results = (await knowledge.search_knowledge("杯盖", kind="task", allowed_kinds=["task"]))["results"]
        videos = {r["metadata"]["videoId"]: r for r in results if r["metadata"].get("source") == "research_benchmark"}
        self.assertEqual(set(videos), {"chosen", "edited"})
        self.assertEqual((videos["chosen"]["metadata"]["startMs"], videos["chosen"]["metadata"]["endMs"]), (2000, 6300))
        self.assertEqual(videos["chosen"]["metadata"]["url"], timed["url"])
        self.assertNotIn("startMs", videos["edited"]["metadata"])
        restricted = await knowledge.search_knowledge("杯盖", kind="task", allowed_kinds=["standard"])
        self.assertEqual(restricted["results"], [])

        with patch.object(research_store.knowledge_sync, "touch") as refresh, \
             patch.object(research_store, "public", side_effect=lambda data: data):
            # Saving an unrelated field should not trigger an index rebuild.
            task["sampleSize"] = 12
            await research_store.save(task)
            refresh.assert_not_called()

            task["productName"] = "通勤水杯"
            await research_store.save(task)
            refresh.assert_called_once_with("research_benchmarks")
            refresh.reset_mock()

            timed["transcript"] = "校正后的原文。"
            task["acceptedIds"] = ["chosen"]
            await research_store.save(task)
            refresh.assert_called_once_with("research_benchmarks")
        stale = await knowledge.search_knowledge("杯盖", kind="task", allowed_kinds=["task"])
        self.assertFalse(any(r["metadata"].get("source") == "research_benchmark" for r in stale["results"]))