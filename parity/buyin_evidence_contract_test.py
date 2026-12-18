import sys
import unittest
import tempfile
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"services/api"))
sys.path.insert(0, str(ROOT/"services/sources"))
from buyin import ReportUnavailable, later_page, read_report, report_scope_preserved
from app.core.errors import ApiError
from app.core.research.evidence import CHINA, buyin_report_scope, current_step, ingest, rank_points
from app.core.research.store import new_task
from app.core.research import analysis as analysis
from app.core.research.grounding import Grounding
from app.api import research, research_upload
from app.core.research import sources as research_sources

PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"
REPORT = "https://buyin.jinritemai.com/dashboard"

def current():
    t=new_task(PRODUCT,"杯子","杯子",3,2)
    t["sourceReports"]["discovery"]={"sourceUrl":"https://example.test/search","searchSucceeded":True}
    return t

def data():
    return [{"url":f"https://www.douyin.com/video/{100+i}", "title":str(i), "platform":"抖音",
             "description":"  原始完整描述\r\n"+str(i)+"！　", "gmv":str(100+i)+".01"} for i in range(12)]

class BuyinTests(unittest.TestCase):
    def test_missing_authorization_message_lists_actual_file_import_entry(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {"RPA_BUYIN_URL":"", "RPA_BUYIN_STATE":"", "BUYIN_AUTH_DIR":folder}):
            with self.assertRaises(ReportUnavailable) as cm:
                read_report({"productUrl":PRODUCT})
        self.assertIn("授权浏览器状态文件",str(cm.exception))
        self.assertIn("商品 GMV 榜单地址",str(cm.exception))
        self.assertIn("导入来源数据",str(cm.exception))

    def test_full_sku_selector_survives_ordinary_or_fragment_navigation(self):
        self.assertTrue(later_page(REPORT+"?pageNo=2"))
        self.assertTrue(later_page(REPORT+"#/list?offset=10"))
        self.assertFalse(later_page(REPORT+"?page=1"))
        for tpl in [REPORT+"?product_id={productId}",REPORT+"#/videos?itemId={productId}"]:
            requested=tpl.replace("{productId}","123")
            self.assertTrue(report_scope_preserved(tpl,requested,requested+"&sort=desc"))
            self.assertFalse(report_scope_preserved(tpl,requested,requested.replace("123","1234")))
        tpl=REPORT+"?productUrl={productUrl}"
        url=tpl.replace("{productUrl}",quote(PRODUCT,safe=""))
        self.assertTrue(report_scope_preserved(tpl,url,url))
        self.assertFalse(report_scope_preserved(tpl,url,url+"4"))
        self.assertFalse(report_scope_preserved(tpl,url,REPORT+"?other="+quote(PRODUCT,safe="")))

    def test_declared_target_or_product_column_or_scoped_report_required(self):
        rows=data()
        for source in [REPORT+"?product_id=1234",REPORT+"?productUrl="+quote(PRODUCT+"4",safe="")]:
            self.assertFalse(buyin_report_scope(current(),source))
            with self.assertRaises(ApiError):ingest(current(),"buyin",{"sourceUrl":source,"productUrl":PRODUCT,"rows":rows})
        with self.assertRaises(ApiError):ingest(current(),"buyin",{"sourceUrl":REPORT,"rows":rows})
        for batch in [{"sourceUrl":REPORT+"?product_id=123","rows":rows},
                      {"sourceUrl":REPORT,"rows":[{**r,"productUrl":PRODUCT} for r in rows]},
                      {"sourceUrl":REPORT,"productUrl":PRODUCT,"rows":rows}]:
            t=current(); ingest(t,"buyin",batch)
            self.assertEqual([r["gmvCents"] for r in t["buyin"]],list(range(11101,10101,-100)))
            self.assertEqual(t["buyin"][0]["description"],rows[-1]["description"])

    def test_conflicting_duplicate_and_nonvideo_never_enter_the_ranking(self):
        rows=data()
        for bad in [rows+[dict(rows[0],gmv="999")],[dict(rows[0],url="https://www.douyin.com/")]]:
            with self.assertRaises(ApiError):ingest(current(),"buyin",{"sourceUrl":REPORT,"productUrl":PRODUCT,"rows":bad})

    def test_sentence_counts_and_coverage_are_separate(self):
        src="  收纳方便。收纳方便。轻一点，带提手。"
        videos=[{"id":i,"description":"发布文案另存。","transcript":src} for i in range(10)]
        mentions=[{"videoId":i,"label":"便收纳","field":"transcript","quote":"收纳方便","emphasis":"primary" if i < 7 else "secondary"}
                  for i in range(10)]
        base=mentions[0]
        mentions += [dict(base,quoteStart=src.rindex("收纳方便"),emphasis="secondary"),dict(base,quoteStart=2)]
        p=rank_points(videos,mentions)[0]
        self.assertEqual((p["videoCount"],p["firstMentionCount"],p["primaryMentions"],p["secondaryMentions"]),(10,10,7,3))
        self.assertEqual((p["primaryEvidenceCount"],p["secondaryEvidenceCount"]),(7,4))
        for e in p["evidence"]: self.assertTrue(src.startswith(e["quote"],e["quoteStart"]))


class ModelRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_buyin_connector_receives_original_and_compatible_resolved_sku(self):
        import json
        observed=[]
        def accept(request):
            observed.append(json.loads(request.content))
            return httpx.Response(200,json={"rows":[]})
        client=httpx.AsyncClient
        connection={"enabled":True, "baseUrl":"https://internal.example.test/buyin", "apiKey":""}
        t={**current(),"productUrl":"https://v.douyin.com/short/","resolvedProductUrl":PRODUCT}
        with patch.object(research_sources,"get_connection",AsyncMock(return_value=connection)), \
                patch.object(research_sources.httpx,"AsyncClient",side_effect=lambda **kw:client(transport=httpx.MockTransport(accept),**kw)):
            await research_sources.collect(t,"buyin")
            self.assertEqual((observed[0]["productUrl"],observed[0]["resolvedUrl"]),(t["productUrl"],PRODUCT))
            await research_sources.collect({**t,"productUrl":PRODUCT+"4"},"buyin")
            self.assertNotIn("resolvedUrl",observed[1])

    async def test_multipart_requires_deliberate_product_scope(self):
        app=FastAPI()
        app.include_router(research_upload.router,prefix="/api")
        for dep in (research.reader,research.writer):
            app.dependency_overrides[dep.dependency]=lambda:SimpleNamespace(name="验收员工")
        @app.exception_handler(ApiError)
        async def problem(_,exc):
            return JSONResponse({"error":exc.message},status_code=exc.status)
        csv="视频链接,视频标题,成交金额,口播原文\nhttps://www.douyin.com/video/10,标题,12.34,原文。"
        url="/api/research/test/import/buyin/file"
        form={"sourceUrl":REPORT,"revision":"1"}
        files={"file":("report.csv",csv.encode("utf-8-sig"),"text/csv")}
        async with httpx.AsyncClient(base_url="http://test",transport=httpx.ASGITransport(app=app),headers={"Origin":"http://test"}) as c:
            with patch.object(research_upload.store,"read",AsyncMock(return_value=current())),patch.object(research_upload.store,"save",AsyncMock(side_effect=lambda t:t)):
                self.assertEqual((await c.post(url,data=form,files=files)).status_code,400)
                scoped={**form,"confirmedProductUrl":PRODUCT}
                self.assertEqual((await c.post(url,data={**scoped,"confirmedProductUrl":PRODUCT+"4"},files=files)).status_code,400)
                ok=await c.post(url,data={**scoped,"rankingMetric":"gmv"},files=files)
                self.assertEqual(ok.status_code,200,ok.text)
                self.assertEqual(ok.json()["lastImport"]["confirmedProductUrl"],PRODUCT)
                self.assertEqual(ok.json()["buyin"][0]["transcript"],"原文。")
                mismatch=await c.post(url,data={**scoped,"rankingMetric":"settlement"},files=files)
                self.assertEqual(mismatch.status_code,400)
                self.assertIn("排序指标",mismatch.json()["error"])

    async def test_authorized_compass_export_keeps_exact_product_gmv_and_ranks(self):
        app = FastAPI()
        app.include_router(research_upload.router, prefix="/api")
        for guard in (research.reader, research.writer):
            app.dependency_overrides[guard.dependency] = lambda: SimpleNamespace(name="验收员工")

        @app.exception_handler(ApiError)
        async def problem(_, error):
            return JSONResponse({"error": error.message}, status_code=error.status)

        end = datetime.now(CHINA).date() - timedelta(days=1)
        start = end - timedelta(days=29)
        header = "短视频链接,短视频标题,短视频成交金额（元）,短视频成交金额排名,统计起始日期,统计截止日期"
        records = [f"https://www.douyin.com/video/{100+i},作品{i},{200-i}.01,{i},{start},{end}" for i in range(1, 11)]
        report = "https://compass.jinritemai.com/talent?productId=123"
        form = {"sourceUrl": report, "revision": "1", "rankingMetric": "gmv", "confirmedProductUrl": PRODUCT}

        async with httpx.AsyncClient(base_url="http://test", transport=httpx.ASGITransport(app=app),
                                     headers={"Origin": "http://test"}) as client:
            async def upload(data, lines=records):
                csv = "\n".join([header, *lines]).encode("utf-8-sig")
                with patch.object(research_upload.store, "read", AsyncMock(return_value=current())), \
                        patch.object(research_upload.store, "save", AsyncMock(side_effect=lambda task: task)):
                    return await client.post("/api/research/test/import/buyin/file", data=data,
                                             files={"file": ("report.csv", csv, "text/csv")})

            response = await upload(form)
            self.assertEqual(response.status_code, 200, response.text)
            task = response.json()
            self.assertEqual(current_step(task), "analysis")
            self.assertEqual(task["lastImport"]["sourceUrl"], report)
            self.assertEqual([row["gmvRank"] for row in task["buyin"]], list(range(1, 11)))
            self.assertEqual(task["buyin"][0]["gmvCents"], 19901)
            self.assertEqual((await upload({**form, "sourceUrl": report.replace("123", "124")})).status_code, 400)
            self.assertEqual((await upload({**form, "sourceUrl": report.replace(".com/", ".com.test/")})).status_code, 400)
            self.assertEqual((await upload({key: value for key, value in form.items() if key != "confirmedProductUrl"})).status_code, 400)
            wrong_period = [record.replace(str(start), str(start + timedelta(days=1))) for record in records]
            self.assertEqual((await upload(form, wrong_period)).status_code, 400)

    async def test_paraphrase_uses_selected_original_sentence_and_global_offset(self):
        class LocalModel:
            def with_structured_output(self,schema,**kwargs):
                class Invocation:
                    async def ainvoke(self,messages):
                        if schema is analysis.Mentions:
                            return schema(mentions=[dict(label="易清洗",quote="模型改写的文本",field="transcript",emphasis="primary")])
                        if schema is Grounding:
                            return schema(results=[dict(index=1,decision="supported",phrase="手伸进去好清洗")])
                        return schema(mentions=[dict(label="易清洗",sentence=2,emphasis="primary")])
                return Invocation()
        t="  开场。杯口很宽，手伸进去好清洗！"
        result=await analysis._extract(LocalModel(),[{"id":"one","transcript":t}])
        self.assertEqual((result[0]["quote"],result[0]["quoteStart"]),("杯口很宽，手伸进去好清洗！",t.index("杯口")))

if __name__=="__main__": unittest.main()