"""Continuous research through real HTTP/SSE and a rollback-only PostgreSQL transaction."""

import asyncio
import csv
from importlib import import_module
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import AsyncExitStack
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.api import research, research_dashboard, research_upload, research_runs as run_api
from app.core.research import runs as runs, sources as research_sources, store as store
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.errors import ApiError
from app.core.research.evidence import CHINA, rank_points
from app.core.research.rankings import analysis_videos
from app.core.seed import PERMISSIONS
from research_workflow_test import (ORIGIN, PRODUCT, RANKING, SingleConnectionSessions, add_research_overview,
                                    buyin_batch, buyin_csv, mentions, migrate_research, sse_events, video)

actual_collect, actual_buyin_status = research_sources.collect, research_sources.buyin_status
BENCHMARK_CARD = {"url":"https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65001"}


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB")=="1","set RESEARCH_TEST_DB=1 for PostgreSQL")
class ContinuousResearch(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack=AsyncExitStack()
        self.addAsyncCleanup(self.stack.aclose)
        engine=create_async_engine(settings.database_url,poolclass=NullPool)
        self.stack.push_async_callback(engine.dispose)
        self.conn=await self.stack.enter_async_context(engine.connect())
        transaction=await self.conn.begin()
        self.stack.push_async_callback(transaction.rollback)
        await self.conn.execute(text("CREATE TEMP TABLE users(id text PRIMARY KEY,is_active boolean)"))
        await self.conn.execute(text("SET LOCAL search_path TO pg_temp,public"))
        await self.conn.execute(text("INSERT INTO users VALUES ('operator',true)"))
        for name in ("scripts","script_versions"):
            await self.conn.execute(text(f"CREATE TEMP TABLE {name}(LIKE public.{name} INCLUDING ALL)"))
        for revision in ("0011_research.py","0013_research_events.py","0014_research_dashboard.py","0018_script_benchmarks.py"):
            await self.conn.run_sync(migrate_research,revision)
        await add_research_overview(self.conn)
        await self.conn.execute(text("CREATE TEMP TABLE app_meta(key text PRIMARY KEY,value text NOT NULL)"))
        self.stack.enter_context(patch.object(store,"session_factory",SingleConnectionSessions(self.conn)))
        actor=CurrentUser("operator","operator@example.test","运营",["employee"])
        self.actor = actor
        app=FastAPI()
        app.include_router(research.router,prefix="/api")
        app.include_router(research_upload.router,prefix="/api")
        app.include_router(run_api.router,prefix="/api")
        for guard in (research.reader,research.writer,research.judge,research.author,run_api.reader,research_upload.writer):
            app.dependency_overrides[guard.dependency]=lambda:actor
        @app.exception_handler(ApiError)
        async def error(_,exc):
            return JSONResponse({"error":exc.message},status_code=exc.status)
        self.client=await self.stack.enter_async_context(httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                                         base_url=ORIGIN,headers={"Origin":ORIGIN}))
        self.stack.enter_context(patch.object(runs.rbac,"permissions_for",AsyncMock(return_value=[p[0] for p in PERMISSIONS])))
        self.stack.enter_context(patch.object(run_api.auth,"current_user",AsyncMock(return_value=actor)))
        self.authorized=True
        self.sales_evidence = False
        self.product_url = PRODUCT
        self.calls=[]
        self.paused=asyncio.Event()
        self.release=asyncio.Event()
        self.release.set()
        async def status(task):
            self.assertEqual(task["productUrl"], self.product_url)
            return {"ready":self.authorized,"mode":"http" if self.authorized else "unconfigured","reason":"等待官方授权"}
        self.stack.enter_context(patch.object(research_sources,"buyin_status",status))
        async def collect(task,stage):
            self.calls.append(stage)
            self.assertEqual(task["id"],self.task_id)
            if stage=="discovery":
                payload={"sourceUrl":PRODUCT,"leads":[video(i) for i in range(36)],"rows":[],"searchSucceeded":True}
            elif stage=="buyin":
                self.assertTrue(self.authorized)
                self.paused.set()
                await self.release.wait()
                payload=buyin_batch()
                if self.sales_evidence:
                    payload["productUrl"] = self.product_url
                    end = datetime.now(CHINA).date()
                    start = end - timedelta(days=29)
                    rows = sorted(payload["rows"], key=lambda row: float(row["gmv"]), reverse=True)[:10]
                    payload["rows"] = [dict(row, sourceRank=rank, gmvMetric="成交金额（元）",
                                            periodStart=start.isoformat(), periodEnd=end.isoformat())
                                       for rank, row in enumerate(rows, 1)]
            elif stage=="benchmarks":
                candidates = [video(901) | {"productCards": [BENCHMARK_CARD]}, video(902)]
                if self.sales_evidence:
                    day = datetime.now(CHINA).date().isoformat()
                    candidates = [dict(row, productCards=[BENCHMARK_CARD | {"source":"video_anchor"}], commerce=True,
                                       sameCategory=True, sameSellingPoint=True, liveClip=False, feedAd=False,
                                       publishedAt=day, likes=1000, followerCount=300) for row in candidates]
                payload={"rows":candidates,"query":task["query"],"sourceUrl":PRODUCT}
            else:
                self.fail("unexpected source call "+stage)
            return research_sources.validated_report(payload)
        self.stack.enter_context(patch.object(research_sources,"collect",collect))
        research_speech = import_module("app.core.research.speech")
        async def speech(row):
            if not row.get("url"):
                raise ApiError(422,"作品链接待核实。")
            asset_id=research_speech.video_key(row["url"])
            return {"assetId":asset_id,"status":"ready","slices":[
                dict(index=i,text=phrase,startMs=(i-1)*1000,endMs=i*1000,hasFrame=False)
                for i,phrase in enumerate(("轻薄。","快干。","收纳。"),1)]}
        self.stack.enter_context(patch.object(research_speech,"_extract",side_effect=speech))
        async def analyze(task,user,*,progress=None):
            self.calls.append("analysis")
            videos=analysis_videos(task)
            self.assertEqual(len(videos),10)
            return rank_points(videos, mentions(videos), allow_missing=False)
        research_analysis = import_module("app.core.research.analysis")
        self.stack.enter_context(patch.object(research_analysis, "analyze_evidence", analyze))
        response=await self.client.post("/api/research",json={"productUrl":PRODUCT,"category":"防晒衣","candidateCount":2,"sampleSize":4})
        self.assertEqual(response.status_code,201,response.text)
        self.task_id=response.json()["id"]
        self.assertNotIn("workflowVersion", response.json())
        self.assertEqual(response.json()["inputIntent"], {"action": "research", "inputType": "product_url"})
        self.base="/api/research/"+self.task_id

    async def task(self):
        response=await self.client.get(self.base)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    async def test_name_intake_replays_the_same_submission_and_rejects_a_changed_product(self):
        payload = {"productName": "隔离验收商品", "requestId": "2b84c320-b70f-4945-9076-774dad8cdeaa"}
        first = await self.client.post("/api/research", json=payload)
        retry = await self.client.post("/api/research", json=payload)
        self.assertEqual((first.status_code, retry.status_code), (201, 201))
        self.assertEqual(first.json()["id"], retry.json()["id"])
        self.assertEqual(first.json()["inputIntent"], {"action": "research", "inputType": "product_name"})
        self.assertNotIn("creationInputHash", retry.json())
        changed = await self.client.post("/api/research", json={**payload, "productName": "另一个商品"})
        self.assertEqual(changed.status_code, 409)

    async def test_verified_url_and_name_continue_through_original_evidence_and_script_confirmation(self):
        product_url = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65003"
        title = "样品甲防晒衣"
        cart = {"url": product_url, "title": title, "source": "video_anchor"}
        transcript = "轻薄。快干。收纳。"

        async def source(task, stage):
            self.calls.append(stage)
            if stage == "discovery":
                day = task["windowEnd"]
                rows = [dict(video(70), publishedAt=day, likes=200, format="真人口播",
                             productCards=[cart], transcript=transcript)]
                report = {"sourceUrl": rows[0]["url"], "rows": rows, "searchSucceeded": True}
            elif stage == "buyin":
                self.assertEqual(task.get("resolvedProductUrl") or task["productUrl"], product_url)
                period = {"periodStart": task["windowStart"], "periodEnd": task["windowEnd"]}
                rows = [dict(video(i), sourceRank=rank, gmv=f"{21-rank}.00",
                             gmvMetric="本品成交金额", transcript=transcript, **period)
                        for rank, i in enumerate(range(71, 81), 1)]
                report = {"sourceUrl": RANKING, "productUrl": product_url, "rows": rows}
            else:
                candidate = dict(video(901), productCards=[cart], transcript=transcript,
                                 publishedAt=task["windowEnd"], likes=190, followerCount=20,
                                 liveClip=False, feedAd=False)
                report = {"sourceUrl": candidate["url"], "query": task["query"], "rows": [candidate]}
            return research_sources.validated_report(report)

        async def analyze(task, user, *, progress=None):
            self.calls.append("analysis")
            videos = analysis_videos(task)
            return rank_points(videos, mentions(videos), allow_missing=False)

        with (patch.object(research_sources, "collect", source),
              patch.object(sys.modules["app.core.research.analysis"], "analyze_evidence", analyze)):
            for given in ({"productUrl": product_url}, {"productName": title}):
                self.calls.clear()
                self.product_url = given.get("productUrl", "")
                response = await self.client.post("/api/research", json={**given, "category": "防晒衣", "candidateCount": 1})
                self.assertEqual(response.status_code, 201, response.text)
                self.task_id = response.json()["id"]
                self.base = "/api/research/" + self.task_id
                current, _ = await self.terminal(await self.start(), "waiting", "review")
                self.assertEqual([r["productUrl"] for r in current["discovery"]["sample"]], [product_url])
                self.assertEqual([r["gmvRank"] for r in current["buyin"]], list(range(1, 11)))
                self.assertTrue(all(e["videoUrl"] for point in current["points"] for e in point["evidence"]))
                [candidate] = current["benchmarks"]
                self.assertEqual(candidate["productUrl"], product_url)
                selected = await self.post("/review", {"acceptedIds": [candidate["id"]]})
                preparing, _ = await self.terminal(selected["continuedRun"]["id"], "waiting", "candidates")
                self.assertEqual(preparing["step"], "script")
                self.assertEqual(self.calls, ["discovery", "buyin", "analysis", "benchmarks"])

    async def test_delete_research_hides_the_record_and_keeps_script_evidence(self):
        from app.core.scripts.review_runs import rewrite_evidence

        task = await self.task()
        params = {"revision": task["revision"]}
        self.assertEqual((await self.client.delete(self.base, params=params)).status_code, 403)
        manager = CurrentUser("operator", "operator@example.test", "运营主管", ["root"])
        with patch.object(run_api.auth, "current_user", AsyncMock(return_value=manager)), \
                patch.object(runs.rbac, "permits", return_value=True) as permits:
            self.assertEqual((await self.client.delete(self.base, params={"revision": task["revision"]+1})).status_code, 409)
            permits.assert_called_once_with("root", "task.delete")
            await self.conn.execute(text("""
                INSERT INTO research_runs(id,task_id,user_id,action,revision,status)
                VALUES ('delete_fixture',:task,'operator','discovery',:revision,'running')
            """), {"task": task["id"], **params})
            self.assertEqual((await self.client.delete(self.base, params=params)).status_code, 409)
            await self.conn.execute(text("UPDATE research_runs SET status='completed' WHERE id='delete_fixture'"))

            stamp = store.timestamp()
            await self.conn.execute(text("""
                INSERT INTO scripts(id,title,creator,product,status,version,segments,"references",facts,tags,created_at,updated_at)
                VALUES ('draft','脚本','达人','商品','needs_work',1,'[]','[]','[]','[]',:now,:now)
            """), {"now": stamp})
            snapshot = {"benchmarkId": "dy_99", "openingText": "保留开头原句"}
            await self.conn.execute(text("""
                INSERT INTO research_script_links(script_id,task_id,source_snapshot)
                VALUES ('draft',:task,CAST(:snapshot AS jsonb))
            """), {"task": task["id"], "snapshot": store.dump(snapshot)})
            other = await store.create(store.new_task(PRODUCT, "另一件商品", "", 2, 4))
            with patch.object(research_dashboard, "session_factory", store.session_factory):
                self.assertEqual((await research_dashboard.dashboard())["totals"]["tasks"], 2)
                deleted = await self.client.delete(self.base, params=params)
                self.assertEqual(deleted.status_code, 200, deleted.text)
                summary = await research_dashboard.dashboard()
                self.assertEqual(summary["totals"]["tasks"], 1)
                self.assertEqual([row["id"] for row in summary["recent"]], [other["id"]])

        listing = (await self.client.get("/api/research")).json()["tasks"]
        self.assertEqual([row["id"] for row in listing], [other["id"]])
        for suffix in ("", "/source-report/discovery", "/runs/active", "/runs/delete_fixture/events"):
            with self.subTest(suffix=suffix):
                self.assertEqual((await self.client.get(self.base+suffix)).status_code, 404)
        await self.post("/runs", {"action": "continue", "revision": task["revision"]+1}, 404)
        self.assertEqual((await self.conn.execute(text("SELECT title FROM scripts WHERE id='draft'"))).scalar_one(), "脚本")
        async with store.session_factory() as session:
            self.assertEqual(await rewrite_evidence(session, {"id": "draft"}), snapshot)

    async def test_compact_detail_preserves_progress_and_reads_stage_sources_separately(self):
        record=await store.read(self.task_id)
        record["sourceReports"]={"discovery":{"leads":[video(33)],"warnings":["待核对"]},
                                 "benchmarks":{"searches":[{"query":"防晒衣"}]}}
        await store.save(record)
        full=await self.task()
        response=await self.client.get(self.base,params={"view":"compact"})
        self.assertEqual(response.status_code,200,response.text)
        compact=response.json()
        self.assertEqual((compact["step"],compact["stageAccess"],compact["benchmarkLinkedPending"]),
                         (full["step"],full["stageAccess"],full["benchmarkLinkedPending"]))
        self.assertEqual(compact["sourceReports"]["discovery"],{"leadCount":1,"searchCount":0,"warnings":["待核对"]})
        self.assertEqual(compact["sourceReports"]["benchmarks"],{"leadCount":0,"searchCount":1})
        details=await self.client.get(self.base+"/source-report/discovery")
        self.assertEqual(details.json(),full["sourceReports"]["discovery"])
        missing=await self.client.get(self.base+"/source-report/buyin")
        self.assertEqual(missing.json(),{})

    async def post(self,path,data,status=200):
        response=await self.client.post(self.base+path,json=data)
        self.assertEqual(response.status_code,status,response.text)
        return response.json()

    async def start(self,*,confirm=False):
        task=await self.task()
        result=await self.post("/runs",{"action":"continue","revision":task["revision"]},202)
        return result["run"]["id"]

    async def events(self,run_id,after=None):
        headers={"Last-Event-ID":str(after)} if after is not None else {}
        response=await asyncio.wait_for(self.client.get(self.base+f"/runs/{run_id}/events",headers=headers),10)
        return [(int(event["id"]),event["event"],json.loads(event["data"])) for event in sse_events(response)]

    async def terminal(self,run_id,status,reason=None):
        events=await self.events(run_id)
        self.assertEqual(events[-1][1],"completed",events[-1])
        terminal=events[-1][2]
        self.assertEqual((terminal["taskId"],terminal["runId"],terminal["workflowStatus"]),(self.task_id,run_id,status))
        if reason:
            self.assertEqual(terminal["waitReason"],reason)
        current=await self.task()
        self.assertEqual((current["flow"]["runId"],current["flow"]["status"]),(run_id,status))
        return current,events

    async def test_model_failure_after_speech_preserves_transcripts_and_keeps_run_checkpoint_nonterminal(self):
        from app.core.research.evidence import ingest

        research_analysis = sys.modules["app.core.research.analysis"]

        async def finish_workers():
            async with asyncio.timeout(10):
                await asyncio.gather(*tuple(runs.workers))

        self.addAsyncCleanup(finish_workers)
        record = await store.read(self.task_id)
        report = research_sources.validated_report(buyin_batch())
        for row in report["rows"]:
            row.pop("transcript", None)
            row.pop("speech", None)
        record["category"] = ""
        record["sourceReports"]["discovery"] = {"sourceUrl": PRODUCT, "searchSucceeded": True}
        ingest(record, "buyin", report)
        record["flow"] = {"stage":"analysis", "status":"waiting", "waitReason":"transcripts", "reason":"还有十条原文待提取。"}
        saved = await store.save(record)
        with patch.object(research_analysis, "analyze_evidence", AsyncMock(side_effect=ApiError(502, "模型合并失败。"))):
            run = (await self.post("/runs", {"action":"analyze", "revision":saved["revision"]}, 202))["run"]["id"]
            events = await self.events(run)
        self.assertEqual(events[-1][1], "error")
        self.assertEqual(events[-1][2]["message"], "模型合并失败。")
        current = await self.task()
        self.assertEqual(sum(bool(row.get("transcript")) for row in current["buyin"]), 10)
        self.assertGreater(current["revision"], saved["revision"])
        self.assertTrue(any(data.get("stage") == "speech.saved" for _, _, data in events))
        self.assertEqual(current["flow"]["waitReason"], "analysis")
        retried = (await self.post("/runs", {"action":"analyze", "revision":current["revision"]}, 202))["run"]["id"]
        retry_events = await self.events(retried)
        self.assertEqual(retry_events[-1][1], "completed")
        current = await self.task()
        self.assertGreaterEqual(len(current["points"]), 3)
        self.assertEqual((current["flow"]["stage"], current["flow"]["waitReason"]), ("analysis", "evidence"))
        self.assertFalse(any(data.get("stage") == "speech.start" for _, _, data in retry_events))

    async def test_continuous_analysis_waits_with_saved_transcripts_when_model_fails(self):
        from app.core.research import speech as research_speech
        from app.core.research.evidence import ingest

        record = await store.read(self.task_id)
        record["category"] = ""
        record["sourceReports"]["discovery"] = {"sourceUrl": PRODUCT, "searchSucceeded": True}
        ingest(record, "buyin", research_sources.validated_report(buyin_batch()))
        for row in record["buyin"]:
            row.pop("transcript", None)
        await store.save(record)

        async def prepare(task, *_args, **_kwargs):
            for row in task["buyin"]:
                row["transcript"] = "轻薄。快干。收纳。"

        analyze = sys.modules["app.core.research.analysis"]
        with (patch.object(research_speech, "prepare", AsyncMock(side_effect=prepare)) as extract,
              patch.object(analyze, "analyze_evidence", AsyncMock(side_effect=ApiError(502, "模型合并失败。")))):
            waiting, events = await self.terminal(await self.start(), "waiting", "analysis_retry")
        self.assertEqual(waiting["flow"]["reason"], "模型合并失败。")
        self.assertTrue(all(row.get("transcript") for row in waiting["buyin"]))
        self.assertTrue(any(data.get("stage") == "speech.saved" for _, _, data in events))
        self.assertEqual(extract.await_count, 1)

        with patch.object(research_speech, "prepare", AsyncMock()) as further_extraction:
            recovered, _ = await self.terminal(await self.start(), "waiting", "evidence")
        self.assertTrue(recovered["points"])
        self.assertIn("品类", recovered["flow"]["reason"])
        further_extraction.assert_not_awaited()

    async def test_one_run_crosses_four_stages_then_requires_review_quotes_and_generation_confirmation(self):
        self.release.clear()
        run=await self.start()
        try:
            await asyncio.wait_for(self.paused.wait(),6)
            checkpoint=await self.task()
            self.assertEqual(checkpoint["step"],"buyin")
            self.assertEqual(len(checkpoint["sourceReports"]["discovery"]["leads"]),36)
            self.assertGreater(checkpoint["revision"],1)
            # A second tab with the original revision reattaches to the same running research.
            self.assertEqual((await self.post("/runs",{"action":"continue","revision":1},202))["run"]["id"],run)
        finally:
            self.release.set()
        current,events=await self.terminal(run,"waiting","review")
        stages=[data["workflowStage"] for _,_,data in events if data.get("stage")=="workflow.stage"]
        self.assertEqual(stages,["discovery","buyin","analysis","benchmarks"])
        self.assertEqual(self.calls,stages)
        revisions=[data["revision"] for _,_,data in events if data.get("stage")=="workflow.checkpoint"]
        self.assertGreaterEqual(len(revisions),4)
        self.assertEqual(revisions,sorted(set(revisions)))
        self.assertEqual(await self.events(run,events[2][0]),events[3:])
        self.assertEqual((await self.client.get(self.base+"/runs/active")).json()["recent"]["id"],run)
        self.assertEqual((await self.conn.execute(text("SELECT count(*) FROM research_runs"))).scalar(),1)
        await self.terminal(await self.start(),"waiting","review")
        selected=current["benchmarks"][0]["id"]
        selection=await self.post("/review",{"acceptedIds":[selected],"verificationNotes":{selected:"运营已核对作品、账号及所附商品。"}})
        self.assertEqual(selection["continuedRun"]["taskId"],self.task_id)
        preparing,_=await self.terminal(selection["continuedRun"]["id"],"waiting","candidates")
        self.assertEqual(preparing["step"],"script")
        self.assertEqual(self.calls,stages)

    async def test_missing_authorization_waits_and_manual_buyin_import_resumes_at_analysis(self):
        self.authorized=False
        pending,_=await self.terminal(await self.start(),"waiting","authorization")
        self.assertEqual(self.calls,["discovery"])
        self.assertEqual(pending["step"],"buyin")
        self.assertEqual(pending["buyin"],[])
        imported=await self.post("/import/buyin",{**buyin_batch(),"revision":pending["revision"]})
        self.assertEqual(imported["step"],"analysis")
        current,events=await self.terminal(imported["continuedRun"]["id"],"waiting","review")
        self.assertEqual(current["step"],"benchmarks")
        self.assertEqual(self.calls,["discovery","analysis","benchmarks"])
        self.assertEqual([d["workflowStage"] for _,_,d in events if d.get("stage")=="workflow.stage"],["analysis","benchmarks"])

    async def test_legacy_task_continues_once_authorization_is_confirmed(self):
        report=await self.post("/import/discovery",{"sourceUrl":PRODUCT,"rows":[video(15)]})
        self.assertEqual(report["step"],"buyin")
        self.assertNotIn("flow",report)
        resumed=await runs.resume_after_input(report, SimpleNamespace(id="operator",name="运营"),authorization=True)
        current,_=await self.terminal(resumed["continuedRun"]["id"],"waiting","review")
        self.assertEqual(current["step"],"benchmarks")
        self.assertEqual(self.calls,["buyin","analysis","benchmarks"])

    async def test_complete_file_on_legacy_task_starts_analysis_but_partial_import_does_not(self):
        report=await self.post("/import/discovery",{"sourceUrl":PRODUCT,"rows":[video(15)]})
        batch=buyin_batch()
        partial=await self.post("/import/buyin",{**batch,"revision":report["revision"],"rows":batch["rows"][:9]})
        self.assertEqual(partial["step"],"buyin")
        self.assertNotIn("continuedRun",partial)
        upload=await self.client.post(self.base+"/import/buyin/file",
            files={"file":("榜单.csv",buyin_csv().encode("utf-8-sig"),"text/csv")},
            data={"sourceUrl":RANKING,"confirmedProductUrl":PRODUCT,"revision":str(partial["revision"])})
        self.assertEqual(upload.status_code,200,upload.text)
        await self.terminal(upload.json()["continuedRun"]["id"],"waiting","review")
        self.assertEqual(self.calls,["analysis","benchmarks"])

    async def test_complete_http_collection_resumes_old_task(self):
        report=await self.post("/import/discovery",{"sourceUrl":PRODUCT,"rows":[video(15)]})
        collected=await self.post("/collect/buyin",{"revision":report["revision"]})
        await self.terminal(collected["continuedRun"]["id"],"waiting","review")
        self.assertEqual(self.calls,["buyin","analysis","benchmarks"])

    async def test_official_settlement_csv_continues_and_later_gmv_never_replaces_analysis(self):
        from app.core.research.evidence import CHINA
        from datetime import datetime
        from app.core.research.stages import ResearchProgress
        today=datetime.now(CHINA).date().isoformat()
        ready=await self.post("/import/discovery",{"sourceUrl":PRODUCT,"rows":[video(15)]})
        data=io.StringIO(newline="")
        out=csv.writer(data)
        out.writerow(["作品链接","视频标题","本品结算金额","本品结算金额排名","本品销量","本品成交金额（元）","完整原始描述","统计期间","观察日"])
        bands=["5万+","2万+","1万+","5千+","2.5千+","1千+","500+","300+","200+","0~100"]
        for i,band in enumerate(bands,1):
            v=video(100+i)
            out.writerow([v["url"],v["title"],band,i,"15件" if i==1 else "100+", "123.45" if i==2 else ("1万~2万" if i==3 else ""),
                          v["description"],"近30天",today])
        uploaded=await self.client.post(self.base+"/import/buyin/file",
              files={"file":("本品结算.csv",data.getvalue().encode("utf-8-sig"),"text/csv")},
              data={"sourceUrl":RANKING,"confirmedProductUrl":PRODUCT,"revision":str(ready["revision"])})
        self.assertEqual(uploaded.status_code,200,uploaded.text)
        task=uploaded.json()
        self.assertEqual((task["analysisBasis"],task["buyin"]),("settlement",[]))
        self.assertEqual([r["settlementRank"] for r in task["settlement"]],list(range(1,11)))
        self.assertEqual(task["settlement"][0]["salesVolume"],15)
        self.assertNotIn("salesVolume",task["settlement"][1])
        self.assertNotIn("gmv",task["settlement"][0])
        self.assertNotIn("settlementAmount",task["settlement"][0])
        self.assertEqual((task["settlement"][1]["gmvCents"],task["settlement"][2]["gmvDisplayText"]),(12345,"1万~2万"))
        self.assertEqual((task["settlement"][1]["gmvSourceUrl"],task["settlement"][1]["sourceUnit"],task["settlement"][1]["gmvMetric"]),(RANKING,"元","本品成交金额（元）"))
        self.assertNotIn("periodStart",task["settlement"][0])
        current,_=await self.terminal(task["continuedRun"]["id"],"waiting","review")
        progress = await self.conn.scalar(text("SELECT overview->'progress' FROM product_research WHERE id=:id"),
                                          {"id": self.task_id})
        self.assertEqual(ResearchProgress(**progress).step(),"benchmarks")
        points=current["points"]
        independent=await self.post("/import/buyin",{**buyin_batch(),"revision":current["revision"]})
        self.assertEqual(len(independent["buyin"]),10)
        self.assertEqual((independent["analysisBasis"],independent["points"],independent["benchmarks"]),
                         ("settlement",points,current["benchmarks"]))
        self.assertFalse(set(v["id"] for v in independent["buyin"]) & set(v["id"] for v in independent["settlement"]))
        selected=independent["benchmarks"][0]["id"]
        decision=await self.post("/review",{"acceptedIds":[selected],"verificationNotes":{selected:"已核验当前作品。"}})
        preparing,_=await self.terminal(decision["continuedRun"]["id"],"waiting","candidates")
        self.assertEqual(preparing["step"],"script")
        self.assertEqual(self.calls,["analysis","benchmarks"])

    async def test_nine_then_one_import_continues_once_and_gets_leave_original_evidence_unchanged(self):
        started=await self.post("/import/discovery",{"sourceUrl":PRODUCT,"rows":[video(15)]})
        self.assertNotIn("flow",started)
        self.authorized=False
        before=await self.task()
        for path in ("","/runs/active","/buyin-source"):
            response=await self.client.get(self.base+path)
            self.assertEqual(response.status_code,200,response.text)
        self.assertEqual((await self.task())["revision"],before["revision"])
        self.assertEqual(before["buyin"],[])
        batch=buyin_batch()
        for row in batch["rows"]:
            row.update(periodStart="2026-11-01",periodEnd="2026-11-30")
        nine=await self.post("/import/buyin",{**batch,"rows":batch["rows"][:9],"revision":before["revision"]})
        self.assertEqual(len(nine["buyin"]),9)
        self.assertNotIn("continuedRun",nine)
        self.assertIsNone((await self.client.get(self.base+"/runs/active")).json()["recent"])
        row=batch["rows"][9]
        export=io.StringIO(newline="")
        writer=csv.writer(export)
        writer.writerow(["作品链接","视频标题","GMV","完整原始描述","统计开始日期","统计结束日期"])
        writer.writerow([row["url"],row["title"],row["gmv"],row["description"],row["periodStart"],row["periodEnd"]])
        upload=await self.client.post(self.base+"/import/buyin/file",
            files={"file":("补第十条.csv",export.getvalue().encode("utf-8-sig"),"text/csv")},
            data={"sourceUrl":RANKING,"confirmedProductUrl":PRODUCT,"revision":str(nine["revision"])})
        self.assertEqual(upload.status_code,200,upload.text)
        ten=upload.json()
        self.assertEqual(len(ten["buyin"]),10)
        self.assertEqual(ten["buyin"][0]["description"],row["description"])
        await self.post("/import/buyin",{**batch,"rows":[row],"revision":nine["revision"]},status=409)
        ready,_=await self.terminal(ten["continuedRun"]["id"],"waiting","review")
        self.assertEqual(self.calls,["analysis","benchmarks"])
        self.assertEqual((ready["acceptedIds"],ready["scriptId"]),([],None))
        self.assertEqual((await self.conn.execute(text("SELECT count(*) FROM research_runs"))).scalar(),1)

    async def test_manual_sse_buyin_persists_replayable_successor_without_collecting_twice(self):
        self.authorized=False
        pending,_=await self.terminal(await self.start(),"waiting","authorization")
        self.authorized=True
        with patch.object(runs,"buyin_status",AsyncMock(return_value={"ready":True})):
            single=(await self.post("/runs",{"action":"buyin","revision":pending["revision"]},202))["run"]
            events=await self.events(single["id"])
        event=events[-1][2]
        self.assertEqual((event["action"],event["step"]),("buyin","analysis"))
        await self.terminal(event["continuedRunId"],"waiting","review")
        self.assertEqual(await self.events(single["id"],events[-2][0]),[events[-1]])
        self.assertEqual(self.calls,["discovery","buyin","analysis","benchmarks"])

    async def test_logged_in_account_without_product_report_cannot_start_collection(self):
        report=await self.post("/import/discovery",{"sourceUrl":PRODUCT,"rows":[video(15)]})
        self.authorized=False
        user=SimpleNamespace(id="operator",name="运营")
        with self.assertRaises(research_sources.BuyinSourceUnavailable):
            await runs.resume_after_input(report,user,authorization=True)
        self.assertEqual(self.calls,[])
        self.assertEqual((await self.conn.execute(text("SELECT count(*) FROM research_runs"))).scalar(),0)

    async def test_source_disappears_after_preflight_waits_for_authorization(self):
        await self.post("/import/discovery",{"sourceUrl":PRODUCT,"rows":[video(15)]})
        missing=research_sources.BuyinSourceUnavailable(409,"当前商品榜单授权已改变。")
        with patch.object(research_sources,"collect",AsyncMock(side_effect=missing)):
            pending,_=await self.terminal(await self.start(),"waiting","authorization")
        self.assertEqual((pending["step"],pending["buyin"]),("buyin",[]))

    async def test_snapshot_without_publisher_caption_is_consumed_and_transcribed(self):
        from app.core import buyin_setup_store as setup_store, buyin_snapshots
        sku="284971"
        product="https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id="+sku
        created=await self.client.post("/api/research",json={"productUrl":product,"category":"防晒衣","candidateCount":2})
        self.assertEqual(created.status_code,201,created.text)
        self.task_id=created.json()["id"]
        self.base="/api/research/"+self.task_id
        task=await store.read(self.task_id)
        task["sourceReports"]["discovery"]={"sourceUrl":product,"leads":[video(22)]}
        await store.save(task)
        run_id="d"*32
        source="https://buyin.jinritemai.com/app#/analysis/videos"
        scope={"productId":sku,"periodStart":"2026-11-01","periodEnd":"2026-11-30"}
        rows=[{**video(i),"productUrl":product,"sourceUrl":source,"gmv":str(100-i),"gmvMetric":"成交金额",
               "sourceRank":i,"periodStart":scope["periodStart"],"periodEnd":scope["periodEnd"]}
              for i in range(1,11)]
        rows[0]["description"]=""
        shell=research_sources.collect
        async def collect(task,stage):
            if stage=="buyin":
                return await actual_collect(task,stage)
            return await shell(task,stage)
        with tempfile.TemporaryDirectory() as tmp, patch.object(setup_store,"directory",return_value=Path(tmp)), \
                patch.object(research_sources,"collect",collect),patch.object(research_sources,"buyin_status",actual_buyin_status), \
                patch.object(research_sources,"get_connection",AsyncMock(return_value=None)), \
                patch.object(research_sources.settings,"research_source_url","http://127.0.0.1:8090"), \
                patch.object(research_sources,"browser_status",AsyncMock(return_value={"mode":"unconfigured","ready":False,
                    "reason":"没有此商品的可读取榜单。"})):
            folder=Path(tmp)
            setup_store.save(folder,{"runId":run_id,"taskId":self.task_id,"sku":sku,"status":"checking","heartbeat":setup_store.time.time()})
            self.assertTrue(setup_store.publish(folder,run_id,{"mode":"snapshot","reportUrl":source,"rows":rows,**scope},{}))
            self.assertFalse((folder/"active.json").exists())
            self.assertFalse(list(folder.rglob("storage-state.json")))
            state=(await self.client.get(self.base+"/buyin-source")).json()
            self.assertEqual((state["mode"],state["ready"],state["missingDescriptions"]),("snapshot",True,1))
            for enabled,mode in ((True,"http"),(False,"disabled")):
                with patch.object(research_sources,"get_connection",AsyncMock(return_value={"enabled":enabled})):
                    self.assertEqual((await self.client.get(self.base+"/buyin-source")).json()["mode"],mode)
            self.assertIsNone(buyin_snapshots.pending_snapshot({"id":self.task_id+"other"},sku))
            self.assertIsNone(buyin_snapshots.pending_snapshot({"id":self.task_id},"49597"))
            task=await self.task()
            self.assertEqual(task["buyin"],[])
            self.assertTrue(buyin_snapshots.pending_snapshot(task,sku))
            saved=await self.post("/collect/buyin",{"revision":task["revision"]})
            self.assertEqual(saved["sourceReports"]["buyin"]["lastSnapshotId"],run_id)
            self.assertEqual([row["gmv"] for row in saved["buyin"]],[100-i for i in range(1,11)])
            ready,_=await self.terminal(saved["continuedRun"]["id"],"waiting","review")
            self.assertEqual(ready["buyin"][0]["transcript"],"轻薄。\n快干。\n收纳。")
            self.assertFalse(ready["buyin"][0].get("description"))
            self.assertIsNone(buyin_snapshots.pending_snapshot(await self.task(),sku))
            self.assertEqual((await self.client.get(self.base+"/buyin-source")).json()["mode"],"unconfigured")
            new_id="c"*32
            setup_store.save(folder,{"runId":new_id,"taskId":self.task_id,"sku":sku,"status":"checking","heartbeat":setup_store.time.time()})
            self.assertTrue(setup_store.publish(folder,new_id,{"mode":"snapshot","reportUrl":source,"rows":rows,**scope},{}))
            self.assertEqual(buyin_snapshots.pending_snapshot(await self.task(),sku)["id"],new_id)

    async def test_trusted_official_rows_wait_for_work_links_then_resume_analysis(self):
        from app.core import buyin_setup_store as setup, buyin_snapshots, buyin_official_rows as official
        from datetime import datetime
        sku="581764123"
        product="https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id="+sku
        source="https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=581765900"
        now=datetime.now(official.CHINA)
        binding={"mode":"snapshot","evidenceType":official.KIND,"productId":sku,"periodLabel":"近30天",
                 "observedOn":now.date().isoformat(),"observedAt":now.isoformat(),"rankingMetric":"settlement",
                 "sortField":"本品结算金额","sortDirection":"desc","sortVerified":True,"page":1,"reportUrl":source}
        rows=[{**video(600+i),"author":f"作者{i}","publishedAt":now.date().isoformat(),"url":None if i>4 else video(600+i)["url"],
               "settlementRank":i,"settlementAmountText":"2.5千+","salesVolumeText":"2千+"} for i in range(1,11)]
        binding["rows"]=rows
        created=await self.client.post("/api/research",json={"productUrl":product,"category":"防晒衣","candidateCount":2})
        self.task_id=created.json()["id"]
        self.base="/api/research/"+self.task_id
        task=await store.read(self.task_id)
        task["sourceReports"]["discovery"]={"sourceUrl":product,"leads":[video(22)]}
        await store.save(task)
        shell=research_sources.collect
        async def collect(task,stage):
            return await actual_collect(task,stage) if stage=="buyin" else await shell(task,stage)
        with tempfile.TemporaryDirectory() as tmp,patch.object(setup,"directory",return_value=Path(tmp)), \
                patch.object(research_sources,"collect",collect),patch.object(research_sources,"buyin_status",actual_buyin_status), \
                patch.object(research_sources,"get_connection",AsyncMock(return_value=None)), \
                patch.object(research_sources,"browser_status",AsyncMock(return_value={"mode":"unconfigured","ready":False,
                    "reason":"没有此商品的可读取榜单。"})):
            def stage(run):
                return buyin_snapshots.publish_snapshot(Path(tmp),{"sku":sku,"taskId":self.task_id,"runId":run*32},binding)
            self.assertIsNotNone(stage("a"))
            raw=buyin_snapshots.snapshot_rows(self.task_id,{"id":"a"*32})["rows"]
            await self.post("/import/buyin",{"productUrl":product,"sourceUrl":source,"rankingMetric":"settlement","rows":raw},400)
            for r in raw[:4]:
                self.assertTrue(r["url"])
            await self.post("/import/buyin",{"productUrl":product,"sourceUrl":source,"rows":raw[:4]})
            state=(await self.client.get(self.base+"/buyin-source")).json()
            self.assertEqual(state["missingWorkLinks"],6)
            saved=await self.post("/collect/buyin",{"rankingMetric":"settlement"})
            current,_=await self.terminal(saved["continuedRun"]["id"],"waiting","transcripts")
            self.assertEqual(current["points"],[])
            self.assertFalse(current["buyin"])
            original=current["settlement"]
            self.assertTrue(all(r["officialRowId"]==r["id"] for r in original))
            self.assertEqual([(r["url"],r["linkStatus"]) for r in original[4:]],[(None,"pending")]*6)
            invalid=dict(binding,page=2)
            self.assertIsNone(buyin_snapshots.publish_snapshot(Path(tmp),{"sku":sku,"taskId":self.task_id,"runId":"c"*32},invalid))
            with self.assertRaises(ValueError):
                official.read_capture(dict(binding,rows=[*rows[:9],dict(rows[8],settlementRank=10)]),sku)
            for i in range(4,10):
                rows[i]["url"]=video(601+i)["url"]
            self.assertIsNotNone(stage("b"))
            linked=await self.post("/collect/buyin",{"rankingMetric":"settlement","revision":current["revision"]})
            current,_=await self.terminal(linked["continuedRun"]["id"],"waiting","review")
            self.assertEqual(len(current["points"]),3)
            self.assertEqual(len(current["benchmarks"]),2)
            self.assertEqual([r["id"] for r in current["settlement"]],[r["id"] for r in original])
            selected=current["benchmarks"][0]["id"]
            decision=await self.post("/review",{"acceptedIds":[selected],"verificationNotes":{selected:"已核验当前作品。"}})
            preparing,_=await self.terminal(decision["continuedRun"]["id"],"waiting","candidates")
            self.assertEqual(preparing["step"],"script")
            self.assertEqual(preparing["settlement"][4]["url"],rows[4]["url"])
            self.assertEqual(self.calls.count("analysis"),1)
            rows[4]["url"]=video(999)["url"]
            self.assertIsNone(stage("c"))
            rows[4]["url"]=video(605)["url"]
            rows[4]["author"]="同一观察时间下变更作者"
            self.assertIsNone(stage("c"))
            self.assertEqual((await self.task())["settlement"][4]["url"],video(605)["url"])

    async def test_exhausted_official_source_saves_nine_and_waits_without_analysis(self):
        from app.core import buyin_setup_store as setup, buyin_snapshots, buyin_native
        from buyin_partial_snapshot_test import observation,SKU,PROMOTION,PRODUCT as product
        created=await self.client.post("/api/research",json={"productUrl":product,"category":"美妆","candidateCount":2})
        self.task_id=created.json()["id"]
        self.base="/api/research/"+self.task_id
        task=await store.read(self.task_id)
        task["sourceReports"]["discovery"]={"sourceUrl":product,"searchSucceeded":True}
        await store.save(task)
        async def collect(current,stage):
            self.assertEqual(stage,"buyin")
            return await actual_collect(current,stage)
        with tempfile.TemporaryDirectory() as tmp,patch.object(setup,"directory",return_value=Path(tmp)), \
                patch.object(research_sources.settings,"buyin_browser_mode","existing"), \
                patch.object(research_sources,"collect",collect),patch.object(research_sources,"buyin_status",actual_buyin_status), \
                patch.object(research_sources,"get_connection",AsyncMock(return_value=None)):
            binding=observation()
            for key in ("description","author","publishedAt","sourcePublishedDate"):
                binding["rows"][1][key]=binding["rows"][0][key]
            metadata=buyin_snapshots.publish_snapshot(Path(tmp),{"sku":SKU,"taskId":self.task_id,"runId":"a"*32},
                                                      buyin_native.snapshot(binding,SKU,PROMOTION))
            self.assertIsNotNone(metadata)
            source=(await self.client.get(self.base+"/buyin-source",params={"rankingMetric":"settlement"})).json()
            self.assertEqual((source["ready"],source["availableRows"],source["partial"]),(True,9,True))
            saved=await self.post("/collect/buyin",{"revision":(await self.task())["revision"],"rankingMetric":"settlement"})
            self.assertEqual((saved["step"],len(saved["settlement"]),len(saved["buyin"])),("buyin",9,0))
            self.assertFalse(saved["stageAccess"]["analysis"]["ready"])
            self.assertNotIn("continuedRun",saved)
            self.assertNotIn("analysis",self.calls)
            self.assertEqual(saved["sourceReports"]["buyin"]["rankings"]["settlement"]["lastSnapshotId"],"a"*32)
            self.assertIsNone(buyin_snapshots.pending_snapshot(await self.task(),SKU))
            waiting,_=await self.terminal(await self.start(),"waiting","evidence")
            self.assertIn("9/10",waiting["flow"]["reason"])
            self.assertNotIn("analysis",self.calls)

    async def test_two_private_snapshots_consume_both_boards_without_sharing_ranks(self):
        from app.core import buyin_setup_store as setup_store, buyin_snapshots
        from app.core.research.evidence import CHINA
        from datetime import datetime,timedelta
        sku="584921"
        product="https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id="+sku
        created=await self.client.post("/api/research",json={"productUrl":product,"category":"防晒衣","candidateCount":2})
        self.task_id=created.json()["id"]
        self.base="/api/research/"+self.task_id
        task=await store.read(self.task_id)
        task["sourceReports"]["discovery"]={"sourceUrl":product,"leads":[video(22)]}
        await store.save(task)
        source="https://buyin.jinritemai.com/app#/selection"
        end=datetime.now(CHINA).date()
        windows={"settlement":{"periodLabel":"近30天","observedOn":end.isoformat()},
                 "gmv":{"periodStart":(end-timedelta(days=29)).isoformat(),"periodEnd":end.isoformat()}}
        shell=research_sources.collect
        reads=[]
        async def collect(task,stage):
            if stage=="buyin":
                result=await actual_collect(task,stage)
                reads.append(result["rankingMetric"])
                return result
            return await shell(task,stage)
        with tempfile.TemporaryDirectory() as tmp,patch.object(setup_store,"directory",return_value=Path(tmp)), \
                patch.object(research_sources,"collect",collect),patch.object(research_sources,"buyin_status",actual_buyin_status), \
                patch.object(research_sources,"get_connection",AsyncMock(return_value=None)), \
                patch.object(research_sources,"browser_status",AsyncMock(return_value={"mode":"unconfigured","ready":False,
                    "reason":"没有此商品的可读取榜单。"})):
            folder=Path(tmp)
            for metric,token in (("gmv","c"),("settlement","d")):
                evidence=windows[metric]
                rows=[{**video(i if metric=="gmv" else 100+i),"sourceUrl":source,"productUrl":product,**evidence,
                       **({"gmv":str(20-i),"gmvMetric":"成交金额"} if metric=="gmv" else
                          {"rankingMetric":metric,"settlementRank":i,"settlementAmountText":"5万+","salesVolumeText":"100+"})}
                      for i in range(1,11)]
                setup_store.save(folder,{"runId":token*32,"taskId":self.task_id,"sku":sku,"status":"checking","heartbeat":setup_store.time.time()})
                self.assertTrue(setup_store.publish(folder,token*32,{"mode":"snapshot","rankingMetric":metric,"productId":sku,
                    "reportUrl":source,"rows":rows,**evidence},{}))
            state=(await self.client.get(self.base+"/buyin-source")).json()
            self.assertEqual((state["rankingMetric"],state["periodLabel"]),("settlement","近30天"))
            self.assertNotIn("periodStart",state)
            targeted=(await self.client.get(self.base+"/buyin-source",params={"rankingMetric":"gmv"})).json()
            self.assertEqual(targeted["rankingMetric"],"gmv")
            first=(await self.post("/runs",{"action":"buyin","revision":(await self.task())["revision"],"rankingMetric":"settlement"},202))["run"]
            events=await self.events(first["id"])
            self.assertEqual(events[0][2]["rankingMetric"],"settlement")
            finished,_=await self.terminal(events[-1][2]["continuedRunId"],"waiting","review")
            self.assertEqual(reads,["settlement","gmv"])
            self.assertEqual(finished["analysisBasis"],"settlement")
            self.assertEqual([len(finished[k]) for k in ("settlement","buyin")],[10,10])
            self.assertIsNone(buyin_snapshots.pending_snapshot(finished,sku))
            self.assertEqual(set(finished["sourceReports"]["buyin"]["rankings"]),{"gmv","settlement"})

    async def test_resume_after_interrupted_worker_uses_saved_task_revision(self):
        self.authorized=False
        stale_id="run_orphaned"
        task=await store.read(self.task_id)
        task["flow"]={"status":"running","stage":"discovery","reason":"正在采样","runId":stale_id}
        saved=await store.save(task)
        await self.conn.execute(text("""
            INSERT INTO research_runs(id,task_id,user_id,action,status,revision,heartbeat)
            VALUES (:run,:task,'operator','continue','running',:revision,now()-interval '5 minutes')
        """),{"run":stale_id,"task":self.task_id,"revision":saved["revision"]})
        new=await self.post("/runs",{"action":"continue","revision":saved["revision"]},202)
        current,_=await self.terminal(new["run"]["id"],"waiting","authorization")
        self.assertEqual(current["step"],"buyin")
        self.assertEqual(self.calls,["discovery"])
        self.assertEqual((await self.conn.execute(text("SELECT status FROM research_runs WHERE id=:id"),
                                                  {"id":stale_id})).scalar_one(),"error")