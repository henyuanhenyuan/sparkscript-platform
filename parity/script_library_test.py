"""Script-library regressions. SCRIPT_LIBRARY_TEST_DSN may point to a disposable PostgreSQL database."""

import asyncio
import json
import os
import unittest
import uuid
from contextlib import ExitStack
from unittest.mock import AsyncMock, Mock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api import script_library as api
from app.core.scripts import library as script_library
from app.core.auth import CurrentUser
from app.core.scripts.benchmark import LABELS, SEGMENTS
from app.core.errors import ApiError
from research_workflow_test import ORIGIN, migrate_research


class SegmentTests(unittest.TestCase):
    def test_template_preview_uses_confirmed_boundaries_and_preserves_missing_rows(self):
        source = {"index": 1, "text": "现在看近景。", "startMs": 200, "endMs": 1810, "hasFrame": True}
        video = {"id": "dy_example", "title": "样例", "url": "https://example.test/source", "openingText": "看近景。",
                 "closingText": "本段结束。", "speech": {"status": "ready", "slices": [
                     source, {"index": 2, "text": "本段结束。", "startMs": 1900, "endMs": 2800, "hasFrame": False},
                 ]}}
        task = {"id": "fixture", "revision": 4, "acceptedIds": [video["id"]], "benchmarks": [video]}
        preview = script_library.template_preview(task, video["id"], "blush-countdown")
        rows = preview["rows"]
        self.assertEqual(preview["slices"][0], source)
        self.assertEqual(next(row for row in rows if row["boundary"] == "opening")["speech"], "看近景。")
        self.assertEqual(next(row for row in rows if row["boundary"] == "closing")["speechSlice"], 2)
        self.assertTrue(any(row["mode"] == "画面" and not row["visual"] for row in rows))
        self.assertTrue(all(row["purpose"] for row in rows))
        self.assertIn("定节奏", rows[0]["purpose"])
        with self.assertRaisesRegex(ApiError, "采用"):
            script_library.template_preview({**task, "acceptedIds": []}, video["id"], "blush-countdown")

    def test_single_segment_field_keeps_legacy_rows_and_labels(self):
        original = [
            {"id": "edit", "label": "开场", "speech": "先看原片", "visual": "旧画面", "timing": [0, 3]},
            {"id": "empty", "label": " 待补画面 ", "speech": "", "visual": "", "legacy": {"range": [3, 6]}},
        ]
        body = api.ManualEdit.model_validate({
            "expectedVersion": 2, "segments": [{"id": "edit", "visual": "新画面"}, {"id": "empty"}],
        })
        patches = body.model_dump(exclude_unset=True)["segments"]
        self.assertEqual(script_library.merge_segments(patches, original),
                         [{**original[0], "visual": "新画面"}, original[1]])
        with self.assertRaisesRegex(ApiError, "第 1 段.*文案或画面"):
            script_library.merge_segments([{"id": "edit", "speech": "", "visual": ""}, {"id": "empty"}], original)

    def test_blank_content_duplicates_and_partial_updates(self):
        original = [{"id":"a","label":"第一镜","speech":"","visual":"展示杯口","mode":"特写","timing":3}]
        result = script_library.merge_segments([{"id":"a","label":"开场"}], original)
        self.assertEqual(result, [{**original[0],"label":"开场"}])
        for form in [[{"label":"空","speech":" "}], original * 2]:
            with self.assertRaises(ApiError):
                script_library.merge_segments(form)
        for form in [{"expectedVersion":1}, {"expectedVersion":True,"title":"新稿"},
                     {"expectedVersion":1,"product":None}, {"expectedVersion":1,"references":[]}]:
            with self.assertRaises(ValidationError):
                api.ManualEdit.model_validate(form)


class BenchmarkRevisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_benchmark_cannot_drop_spoken_text_and_keep_only_the_visual(self):
        original = [
            {"id": segment_id, "label": label, "mode": "口播", "speech": label, "visual": "展示商品"}
            for segment_id, label in zip(SEGMENTS, LABELS, strict=True)
        ]
        revised = [{**part, "speech": "  "} if part["id"] == "point-2" else part for part in original]
        current = {
            "id": "benchmark_script", "title": "脚本", "product": "水杯", "creator": "达人",
            "version": 1, "segments": original,
        }
        locked = Mock()
        locked.scalar_one_or_none.return_value = json.dumps([
            {"segmentId": "opening", "benchmarkQuote": True},
            {"segmentId": "closing", "benchmarkQuote": True},
        ])
        update = Mock()
        update.mappings.return_value.one.return_value = {
            **current, "status": "needs_work", "version": 2, "segments": json.dumps(revised),
            "references": "[]", "tags": "[]", "facts": "[]", "created_at": "now", "updated_at": "now",
        }
        session = Mock(execute=AsyncMock(side_effect=[locked, update]))

        with patch.object(script_library, "version_snapshot", new_callable=AsyncMock) as snapshot:
            with self.assertRaises(ApiError) as rejected:
                await script_library.revise(
                    session, current, title=current["title"], product=current["product"], creator=current["creator"],
                    segments=revised, author="编辑", summary="调整中段画面。",
                )
        self.assertEqual(rejected.exception.status, 409)
        snapshot.assert_not_awaited()


@unittest.skipUnless(os.getenv("SCRIPT_LIBRARY_TEST_DSN"), "requires a disposable PostgreSQL database")
class LibraryTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_version_history_locking_provenance_and_retries(self):
        dsn = os.environ["SCRIPT_LIBRARY_TEST_DSN"]
        self.assertNotIn(make_url(dsn).database, ("postgres","research_test","daren","template0","template1"))
        schema = "library_" + uuid.uuid4().hex
        control = create_async_engine(dsn, poolclass=NullPool)
        db = create_async_engine(dsn, poolclass=NullPool,connect_args={"server_settings":{"search_path":schema}})
        factory = async_sessionmaker(db, expire_on_commit=False)
        app = FastAPI()
        app.include_router(api.router, prefix="/api")
        actor = CurrentUser("one", "e@example.test", "编辑甲", ["employee"])
        app.dependency_overrides[api.write] = lambda: actor

        @app.exception_handler(ApiError)
        async def api_error(_, exc):
            return JSONResponse(status_code=exc.status, content={"error":exc.message, **exc.details})

        async with control.begin() as c:
            await c.execute(text(f'CREATE SCHEMA "{schema}"'))
        try:
            async with db.begin() as c:
                for file in ["0001_baseline.py","0008_script_tags_feedback_reference.py","0016_script_documents.py"]:
                    await c.run_sync(migrate_research,file)
            with ExitStack() as patches:
                patches.enter_context(patch.object(api, "session_factory", factory))
                sync = patches.enter_context(patch.object(api, "touch"))
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url=ORIGIN,
                                             headers={"Origin":ORIGIN}) as client:
                    url = "/api/scripts/library"
                    form = {"title":"原稿", "product":"水杯", "requestId":str(uuid.uuid4()),
                            "segments":[{"label":"开头","speech":"原来这么轻"},{"id":"b","label":"画面","visual":"称重"}]}
                    first, second = await asyncio.gather(client.post(url,json=form),client.post(url,json=form))
                    self.assertEqual([first.status_code,second.status_code], [201,201])
                    original = first.json()["script"]
                    self.assertEqual(second.json()["script"]["id"],original["id"])
                    self.assertEqual((await client.post(url,json=form|{"title":"不同稿"})).status_code,409)
                    path = "/api/scripts/" + original["id"] + "/content"
                    key = {"id":original["id"]}
                    original["segments"][0]["duration"] = 6
                    refs = [{"url":"https://source.example/1","name":"原始来源","scope":"视频"}]
                    async with db.begin() as c:
                        await c.execute(text('''UPDATE scripts SET status='approved',"references"=:ref,segments=:parts
                                                WHERE id=:id'''), key|{"ref":json.dumps(refs),"parts":json.dumps(original["segments"])})
                        await c.execute(text("INSERT INTO app_meta VALUES (:key,'research-1')"),
                                        {"key":"script-task:" + key["id"]})
                        await c.execute(text("INSERT INTO app_meta VALUES (:key,:value)"),
                                        {"key":"sentence_locks:" + key["id"], "value":json.dumps([{"segmentId":"b"}])})
                    invalid = await client.patch(path,json={"expectedVersion":1,"segments":[form["segments"][0]]})
                    self.assertEqual(invalid.status_code,409)
                    same = await client.patch(path,json={"expectedVersion":1,"title":"原稿"})
                    self.assertEqual(same.json()["script"]["status"],"approved")
                    form_edit = {"expectedVersion":1,"title":"改稿","segments":[
                        {"id":"b","label":"画面","visual":"称重"},
                        {"id":original["segments"][0]["id"],"label":"开头","speech":"新的开场"}]}
                    results = await asyncio.gather(client.patch(path,json=form_edit),client.patch(path,json=form_edit))
                    self.assertEqual(sorted(r.status_code for r in results),[200,409])
                    newer = next(r.json()["script"] for r in results if r.status_code==200)
                    self.assertEqual((newer["version"],newer["status"],newer["references"]),(2,"needs_work",refs))
                    self.assertEqual(newer["segments"][1]["duration"],6)
                    async with db.begin() as c:
                        versions = (await c.execute(text('''SELECT number,metadata_snapshot,segments FROM script_versions
                            WHERE script_id=:id ORDER BY number'''), key)).mappings().all()
                        self.assertEqual([(r["number"],r["metadata_snapshot"]["title"]) for r in versions],[(1,"原稿"),(2,"改稿")])
                        self.assertEqual(json.loads(versions[0]["segments"])[0]["speech"],"原来这么轻")
                        self.assertEqual((await c.execute(text("SELECT library_origin FROM scripts WHERE id=:id"),key)).scalar(),"manual")
                        self.assertEqual((await c.execute(text("SELECT value FROM app_meta WHERE key=:k"),
                                                          {"k":"script-task:"+key["id"]})).scalar(),"research-1")
                    self.assertTrue(sync.called)
        finally:
            await db.dispose()
            async with control.begin() as c:
                await c.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await control.dispose()