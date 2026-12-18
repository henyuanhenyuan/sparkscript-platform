"""Run with PYTHONPATH=services/api. RESEARCH_TEST_DB=1 enables the rollback-only Postgres test."""

import asyncio
import csv
import importlib.util
import io
import json
import os
import unittest
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api import research, research_dashboard, research_runs as run_api, research_upload, scripts
from app.core.research import runs as runs, sources as research_sources, store as store, stream as research_stream
from app.core.auth import CurrentUser
from app.core.config import settings
from app.core.errors import ApiError
from app.core.research.evidence import FORMATS, ingest, rank_points, reconcile_checked_samples, require_stage, window
from app.core.research.imports import parse_buyin_file
from app.core.seed import PERMISSIONS

PRODUCT = "https://example.test/products/1"
RANKING = "https://buyin.jinritemai.com/report/1"
ORIGIN = "http://research.test"


def video(index):
    return {"title": f"证据 {index}", "url": f"https://www.douyin.com/video/{index}",
            "platform": "抖音", "description": f"  完整原文{index}。\n轻薄。快干。收纳。  "}


def discovery_batch(task):
    return {"sourceUrl": "https://example.test/report", "productUrl": PRODUCT,
            "rows": [dict(video(i), commerce=True, format=FORMATS[i % 4], productCards=[{"url": PRODUCT}],
                          publishedAt=task["windowEnd"], likes=likes)
                     for i, likes in enumerate((4999, 5000, 6000, 2), 1)]}


def buyin_batch():
    return {"sourceUrl": RANKING, "productUrl": PRODUCT,
            "rows": [dict(video(i), gmv=str(100 + i / 100),transcript="聊聊使用感。轻薄。快干。收纳。")
                     for i in range(1, 12)]}


def buyin_csv():
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(["作品链接", "视频标题", "成交金额（分）", "完整原始描述", "口播原文"])
    for record in buyin_batch()["rows"]:
        writer.writerow([record["url"], record["title"], round(float(record["gmv"]) * 100), record["description"],record["transcript"]])
    return stream.getvalue()


def mentions(videos):
    return [{"videoId": v["id"], "label": label, "quote": label + "。", "field": "transcript",
             "emphasis": "primary" if label == "轻薄" else "secondary"}
            for v in videos for label in ["轻薄", "快干", "收纳"]]


class EvidenceTests(unittest.TestCase):
    def test_cart_supplement_skips_completed_queries_and_can_retry_failed_ones(self):
        from app.core.benchmark_linked import search_hints

        cart = {"url": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123",
                "productId": "123", "source": "video_anchor"}
        terms = ["腮红服帖", "腮红细腻", "腮红清透", "腮红自然"]
        samples = [dict(video(i), title=term, description=f"{term} #{term}", productCards=[cart])
                   for i, term in enumerate(terms, 1)]
        task = {"category": "腮红", "points": [], "benchmarks": samples, "sourceReports": {"benchmarks": {
            "linkedReplacement": {"replaced": 0}, "searches": [
                {"query": "腮红服帖", "status": "completed", "candidates": 0},
                {"query": "腮红", "searchQuery": " 腮红 细腻 ", "status": "completed", "candidates": 2},
                {"query": "腮红", "searchQuery": "腮红清透", "status": "failed", "candidates": None},
            ],
        }}}

        hints = search_hints(task, samples)

        self.assertCountEqual(hints, ["腮红清透", "腮红自然"])

    def test_publisher_cart_replacement_requires_a_link_from_that_work(self):
        from app.core.benchmark_linked import verified_cards
        link="https://item.jd.com/123456.html"
        note={"url":"https://www.bilibili.com/video/BV1eigm6JEg5/","publishedAt":"2026-12-02",
              "description":"视频中使用的商品 "+link,"similarityEvidence":"同品类上脸试色。",
              "productCards":[{"url":link,"source":"publisher_link"}]}
        self.assertEqual(verified_cards(note),note["productCards"])
        self.assertFalse(verified_cards(dict(note,description=link+"x")))
        self.assertFalse(verified_cards(dict(note,productCards=[{"url":link,"source":"authorized_report"}])))
        self.assertFalse(verified_cards(dict(note,url="https://www.douyin.com/video/123456")))

    def test_cart_search_hints_require_verified_recent_unseen_works_and_preserve_public_phrases(self):
        from app.core.benchmark_linked import criteria
        from app.core.research.evidence import CHINA
        from datetime import datetime,timedelta
        day=datetime.now(CHINA).date()
        cart={"url":"https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123",
              "productId":"123","source":"video_anchor"}
        def source(i,title):
            return {**video(i),"title":title,"productCards":[cart],"description":"","publishedAt":day.isoformat()}
        originals=[source(i,"【双十一活动】这款腮红轻薄"+str(i)+"好推开 #新品") for i in range(1,9)]
        duplicates=[source(9,originals[0]["title"]),source(10,"旧日腮红"),source(11,"没有核实商品卡"),
                    source(12,"已移除的腮红"),source(13,"已经用过的腮红")]
        duplicates[1]["publishedAt"]=(day-timedelta(days=30)).isoformat()
        duplicates[2]["productCards"]=[{**cart,"source":"authorized_report"}]
        task={"category":"腮红","points":[{"label":"轻薄"}],"removedIds":["dy_12"],
              "benchmarks":[{"id":"dy_13"}],"discoveryPool":originals+duplicates}
        hints=criteria(task,[])["cartSearchTerms"]
        self.assertEqual(len(hints),6)
        self.assertEqual(len(set(hints)),6)
        self.assertTrue(all(len(h)<=32 and any(h in v["title"] for v in originals) for h in hints))
        self.assertTrue(all("#" not in h and "双十" not in h and "活动" not in h for h in hints))

    def test_candidate_adoption_without_script_results_counts_as_generated(self):
        from app.core.research.evidence import select_benchmarks
        from app.core.research.stages import ResearchProgress

        task = {"acceptedIds": [], "benchmarks": [{"id": "b1"}], "points": [{"label": "卖点"}],
                "category": "眉笔", "reviewed": True, "scriptId": None}
        select_benchmarks(task, ["b1"])
        self.assertNotIn("scriptResults", task)
        task["scriptId"] = "script_candidate"
        self.assertTrue(ResearchProgress.from_task(task).generated)
        self.assertEqual(ResearchProgress.from_task(task).step(), "complete")
        task["scriptResults"] = [{"benchmarkId": "b1", "scriptId": "script_candidate"}]
        self.assertTrue(ResearchProgress.from_task(task).generated)

    def test_settlement_and_gmv_partial_rows_do_not_mix_or_assign_midpoints(self):
        from datetime import datetime,timedelta
        from app.core.research.evidence import CHINA
        from app.core.research.rankings import analysis_basis,money_bounds
        from app.core.research.stages import ResearchProgress
        last=datetime.now(CHINA).date()
        first=last-timedelta(days=29)
        ingest(self.task,"discovery",discovery_batch(self.task))
        items=[{**video(100+i),"rankingMetric":"settlement","settlementRank":i,"settlementAmountText":"5千+",
                "periodStart":first.isoformat(),"periodEnd":last.isoformat()} for i in range(1,11)]
        board={"sourceUrl":RANKING,"productUrl":PRODUCT,"rankingMetric":"settlement","rows":items[:6]}
        ingest(self.task,"buyin",board)
        gmv=buyin_batch()
        ingest(self.task,"buyin",{**gmv,"rows":gmv["rows"][:6]})
        self.assertEqual(ResearchProgress.from_task(self.task).step(),"buyin")
        self.assertEqual([len(self.task[k]) for k in ("buyin","settlement")],[6,6])
        self.assertNotIn("settlementAmount",self.task["settlement"][0])
        self.assertNotIn("gmvCents",self.task["settlement"][0])
        with self.assertRaises(ApiError):
            ingest(self.task,"buyin",{**board,"rows":[dict(items[6],settlementRank=1)]})
        with self.assertRaises(ApiError):
            ingest(self.task,"buyin",{**board,"rows":[dict(items[6],periodEnd=(last-timedelta(days=1)).isoformat())]})
        with self.assertRaises(ApiError):
            ingest(self.task,"buyin",{**board,"rankingMetric":"gmv"})
        with self.assertRaises(ApiError):
            ingest(self.task,"buyin",{**board,"rows":[dict(items[6],productUrl="https://example.test/products/2")]})
        ingest(self.task,"buyin",{**board,"rows":items[6:]})
        self.assertEqual(analysis_basis(self.task),"settlement")
        self.assertEqual(ResearchProgress.from_task(self.task).step(),"analysis")
        self.assertEqual(str(money_bounds("2.5千+")[0]),"2500.0")
        self.assertTrue(money_bounds("235.45元")[2])
        self.assertFalse(money_bounds("5000~1万")[2])

    def test_secondary_exact_gmv_needs_a_product_metric_unit_and_traceable_raw_amount(self):
        from app.core.research.gmv import metric_header
        from app.core.research.rankings import settlement_row
        from datetime import date
        day=date.today()
        base={"settlementRank":1,"settlementAmountText":"5千+","description":"视频原文",
              "periodLabel":"近30天","observedOn":day.isoformat(),"sourceUrl":RANKING,
              "gmv":"143.2","sourceAmount":"143.20","gmvSourceUrl":RANKING}
        for name in ("本品成交金额（元）","本品支付金额（元）"):
            row=settlement_row(dict(base,gmvMetric=name),day)
            self.assertEqual((row["gmvCents"],row["sourceUnit"],row["gmvSourceUrl"]),(14320,"元",RANKING))
        self.assertIsNone(metric_header("店铺成交金额（元）"))
        for fields in ({"gmvMetric":"本品成交金额"},{"gmvMetric":"本品结算金额（元）"},
                       {"gmvMetric":"本品支付金额（元）","sourceUnit":"分"},
                       {"gmvMetric":"本品支付金额（元）","sourceAmount":"143.21"}):
            with self.assertRaises(ValueError):
                settlement_row(dict(base,**fields),day)

    def test_relative_settlement_window_requires_same_observation_and_coherent_ranks(self):
        from datetime import datetime,timedelta
        from app.core.research.evidence import CHINA
        observed=datetime.now(CHINA).date()-timedelta(days=4)
        ingest(self.task,"discovery",discovery_batch(self.task))
        items=[{**video(i),"settlementRank":i,"settlementAmountText":"1000","periodLabel":"近30天",
                "observedOn":observed.isoformat()} for i in range(1,11)]
        board={"sourceUrl":RANKING,"productUrl":PRODUCT,"rows":items}
        with self.assertRaises(ApiError):
            ingest(self.task,"buyin",board)
        with self.assertRaises(ApiError):
            ingest(self.task,"buyin",{**board,"rows":items[:6]},observed_on=observed)
        with self.assertRaises(ApiError):
            ingest(self.task,"buyin",{**board,"rows":[*items[:9],dict(items[9],settlementAmountText="2000")]},observed_on=observed)
        ingest(self.task,"buyin",board,observed_on=observed)
        self.assertEqual(self.task["settlement"][0]["settlementAmount"],"1000.00")
        self.assertNotIn("periodStart",self.task["settlement"][0])
    def test_verified_existing_cards_missing_format_can_reenter_detail_budget(self):
        same={"matched":True,"url":PRODUCT}
        similar={"relation":"similar","url":"https://example.test/products/2"}
        rows=[dict(video(7),productCards=[similar]),dict(video(8),productCards=[same],formatAttemptAt="2026-10-01"),
              dict(video(9),productCards=[same]),dict(video(9),productCards=[same]),dict(video(10),productCards=[same],format="真人口播"),
              dict(video(11),productCards=[similar],publishedAt="2020-01-01"),dict(video(12),productCards=[same],isPhotoPost=True)]
        self.assertEqual(research_sources.format_candidate_ids(self.task,rows),["9","7","8"])
        payload={"sourceUrl":PRODUCT,"rows":[],"leads":[{
            **video(9),"videoWidth":720,"videoHeight":1280,"durationMs":23000}],"formatAttemptedIds":["9"]}
        lead=research_sources.validated_report(payload)["leads"][0]
        self.assertEqual((lead["durationMs"],lead["videoHeight"],lead["format"],lead["likes"]),(23000,1280,None,None))

    def test_zero_hit_success_and_all_provider_failure_have_different_transitions(self):
        from app.core.research.operations import execute
        async def runs():
            task=self.task
            async def collect(success):
                report=research_sources.validated_report({"sourceUrl":PRODUCT,"rows":[],"leads":[],
                    "warnings":[] if success else ["所有来源连接失败"],"searchSucceeded":success})
                with patch.object(research_sources,"collect",AsyncMock(return_value=report)), \
                     patch.object(store,"read",AsyncMock(return_value=task)), patch.object(store,"persist",AsyncMock(return_value=task)):
                    return await execute(task["id"],"discovery",task["revision"],SimpleNamespace(name="测试"))
            self.assertEqual((await collect(False))["step"],"discovery")
            self.assertEqual((await collect(True))["step"],"buyin")
            self.assertEqual((await collect(False))["step"],"buyin")
            self.assertEqual(task["discovery"]["total"],0)
        asyncio.run(runs())

    def test_stage_access_follows_persisted_reports_not_sample_quota(self):
        task=self.task
        get=lambda:store.public(task)["stageAccess"]
        self.assertEqual([key for key,v in get().items() if v["ready"]],["discovery"])
        task["sourceReports"]["discovery"]={"sourceUrl":PRODUCT,"collectedAt":"2026-12-02","warnings":["来源均未响应"],"leads":[]}
        self.assertFalse(get()["buyin"]["ready"])
        task["sourceReports"]["discovery"]["warnings"]=[]
        self.assertTrue(get()["buyin"]["ready"])
        task["sourceReports"]["discovery"]["searchSucceeded"]=False
        self.assertFalse(get()["buyin"]["ready"])
        task["sourceReports"]["discovery"]["searchSucceeded"]=True
        self.assertTrue(get()["buyin"]["ready"])
        task["sourceReports"]["discovery"]={"leads":[video(i) for i in range(36)]}
        self.assertEqual(store.public(task)["step"],"buyin")
        self.assertEqual(get()["analysis"]["nextRequired"],"buyin")
        require_stage(task,"buyin")
        ingest(task,"buyin",buyin_batch())
        self.assertEqual(store.public(task)["step"],"analysis")
        task["points"]=[{"label":"轻薄"}]
        task["category"]=""
        self.assertEqual(get()["benchmarks"]["nextRequired"],"analysis")
        task["category"]="防晒衣"
        require_stage(task,"benchmarks")
        self.assertEqual(get()["script"]["nextRequired"],"benchmarks")
        self.assertEqual(len(task["buyin"]),10)
        ingest(task,"discovery",discovery_batch(task))
        reconcile_checked_samples(task,[dict(v,cardChecked=True,productCards=[]) for v in task["discoveryPool"]])
        self.assertFalse(task["discovery"]["ready"])
        self.assertEqual((len(task["buyin"]),task["points"][0]["label"]),(10,"轻薄"))
        task.update(reviewed=True,acceptedIds=["dy_1"])
        self.assertTrue(get()["script"]["ready"])
        self.assertEqual(get()["script"]["nextRequired"],None)

    def test_optional_long_redirect_does_not_discard_evidence(self):
        candidate = {"url":"https://www.douyin.com/video/123","title":"候选","platform":"抖音"}
        result = research_sources.validated_report({"rows":[],"leads":[candidate],"productUrl":PRODUCT,
            "resolvedProductUrl":"https://haohuo.jinritemai.com/?tracking=" + "x"*5707})
        self.assertEqual(result["leads"][0]["title"],"候选")
        self.assertIsNone(result["resolvedProductUrl"])
        self.assertIn("resolvedProductUrl",result["warnings"][-1])
        with self.assertRaisesRegex(ApiError,"leads.0.url"):
            research_sources.validated_report({"rows":[],"leads":[{**candidate,"url":"bad"}]})

    def setUp(self):
        self.task = store.new_task(PRODUCT, "样品", "防晒衣", 2, 4)

    def test_three_calendar_months_and_high_ratio_within_each_format(self):
        self.assertEqual(window(date(2024, 5, 31)), ("2024-02-29", "2024-05-31"))
        batch = discovery_batch(self.task)
        batch["rows"] += [dict(batch["rows"][0], url=batch["rows"][0]["url"] + "?utm_source=x"),
                          dict(batch["rows"][0], url="https://x.test/old", publishedAt="2010-01-01")]
        ingest(self.task, "discovery", batch)
        report = self.task["discovery"]
        self.assertEqual((report["total"], report["highLikes"], report["sampleHighLikes"]), (4, 2, 2))
        self.assertEqual(report["highRatio"], 0.5)
        self.assertEqual(report["recommendedFormats"], [FORMATS[2], FORMATS[3]])
        self.assertEqual(report["formatStats"][FORMATS[2]], {"total": 1, "high": 1, "ratio": 1})
        self.assertEqual(report["counts"], dict.fromkeys(FORMATS, 1))
        self.assertEqual(self.task["lastImport"]["excluded"], 1)
        self.assertTrue(report["ready"])
        self.assertTrue(report["balancedReady"])

    def test_real_distribution_and_balanced_sample_can_differ(self):
        from app.core.research.evidence import refresh_discovery
        batch = discovery_batch(self.task)
        for record in batch["rows"]:
            record["likes"] = 5000
        ingest(self.task, "discovery", batch)
        self.task["discovery"].pop("balancedReady")
        refresh_discovery(self.task)
        result = self.task["discovery"]
        self.assertEqual(result["highRatio"], 1)
        self.assertEqual((len(result["sample"]), result["missingOrdinary"], result["missingHigh"]), (2, 2, 0))
        self.assertFalse(result["balancedReady"])
        with self.assertRaises(ValueError):
            research.Create(productUrl=PRODUCT, sampleSize=3)

    def test_new_benchmark_data_excludes_other_platforms(self):
        self.task.update(points=[{"label": "轻薄"}], query="轻薄 防晒衣")
        publisher = "https://www.youtube.com/watch?v=demoVideo123"
        receipt = {"sourceUrl": "https://duckduckgo.com/?q=demo", "query": self.task["query"],
                   "productUrl": PRODUCT, "rows": [dict(video(1), url=publisher, platform="YouTube",
                   searchQuery="轻薄 防晒衣", similarityEvidence="视频原文展示防晒衣的轻薄卖点。",
                   productCards=[{"url": "https://item.jd.com/12345.html", "source":"publisher_link"}])]}
        ingest(self.task, "benchmarks", receipt)
        self.assertEqual(self.task["benchmarks"],[])
        with self.assertRaises(ApiError):
            ingest(self.task, "benchmarks", receipt | {"productUrl":"https://example.test/products/2"})

    def test_format_review_promotes_only_existing_commerce_evidence(self):
        task = self.task
        lead = dict(video(1), likes=5000, publishedAt=task["windowEnd"], cardChecked=True,
                    productCards=[{"url":PRODUCT,"source":"video_anchor"}])
        task["sourceReports"]["discovery"] = {"leads":[lead]}
        data = research.DiscoveryFormat(revision=1, videoUrl=lead["url"], format=FORMATS[0])
        async def verify():
            with patch.object(research, "check_origin"), patch.object(store, "read", AsyncMock(return_value=task)), \
                    patch.object(store, "save", AsyncMock(side_effect=store.public)):
                result = await research.confirm_discovery_format(task["id"],data,None,SimpleNamespace(name="测试审核员"))
                self.assertEqual(result["discovery"]["sampleHighLikes"],1)
                self.assertEqual(result["sourceReports"]["discovery"]["leads"],[])
                self.assertEqual(result["discovery"]["sample"][0]["formatReview"]["sourceUrl"], lead["url"])
                for record in [lead | {"productCards":[]},lead | {"publishedAt":"2010-01-01"}]:
                    task["sourceReports"]["discovery"]["leads"]=[record]
                    with self.assertRaises(ApiError):
                        await research.confirm_discovery_format(task["id"],data,None,SimpleNamespace(name="测试审核员"))
        asyncio.run(verify())

    def test_missing_discovery_and_forged_source_block_progress(self):
        batch = discovery_batch(self.task)
        batch["rows"] = batch["rows"][:1]
        with self.assertRaises(ApiError):
            ingest(self.task, "buyin", buyin_batch())
        ingest(self.task, "discovery", batch)
        self.assertEqual(self.task["discovery"]["recommendedFormats"], [])
        self.assertIsNone(self.task["discovery"]["formatStats"][FORMATS[2]]["ratio"])
        ingest(self.task, "buyin", buyin_batch())
        ingest(self.task, "discovery", discovery_batch(self.task))
        for changes in [{"sourceUrl": "https://buyin.jinritemai.com.invalid/"},
                        {"productUrl": "https://example.test/other"}]:
            with self.assertRaises(ApiError):
                ingest(self.task, "buyin", buyin_batch() | changes)

    def test_gmv_preserves_originals_and_rejects_invented_quotes(self):
        ingest(self.task, "discovery", discovery_batch(self.task))
        ingest(self.task, "buyin", buyin_batch())
        videos = self.task["buyin"]
        self.assertEqual(len(videos), 10)
        self.assertEqual(videos[0]["description"], video(11)["description"])
        self.assertEqual(videos[-1]["gmv"], 100.02)
        rows = mentions(videos)
        ranked = rank_points(videos, rows + rows[:1])
        self.assertEqual((ranked[0]["label"], ranked[0]["score"], ranked[0]["mentions"]), ("轻薄", 20, 10))
        for invalid in [rows[3:], rows + [rows[0] | {"quote": "原文不存在"}]]:
            with self.assertRaises(ApiError):
                rank_points(videos, invalid)

    def test_gmv_file_formats_units_and_original_text(self):
        from openpyxl import Workbook
        for encoding in ("utf-8-sig", "gb18030"):
            rows = parse_buyin_file("导出.csv", buyin_csv().encode(encoding))
            self.assertEqual(rows[0]["gmv"], "100.01")
            self.assertEqual(rows[-1]["description"], video(11)["description"])
        book = Workbook()
        book.active.append(["说明页"])
        sheet = book.create_sheet("商品排行")
        sheet.append(["作品链接", "作品标题", "GMV（万元）", "视频描述"])
        sheet.append(["打开作品", "标题", 0.002345, "  保留空格\n和换行  "])
        sheet["A2"].hyperlink = video(1)["url"]
        data = io.BytesIO()
        book.save(data)
        book.close()
        rows = parse_buyin_file("百应.xlsx", data.getvalue())
        self.assertEqual(rows[0]["gmv"], "23.45")
        self.assertEqual((rows[0]["gmvMetric"], rows[0]["sourceUnit"], rows[0]["sourceAmount"]),
                         ("GMV（万元）", "万元", "0.002345"))
        self.assertEqual(rows[0]["url"], video(1)["url"])
        self.assertEqual(rows[0]["description"], "  保留空格\n和换行  ")

    def test_file_amount_uses_separate_explicit_metric_unit_and_period(self):
        header = "作品链接,作品标题,金额,原指标名,原金额单位,完整描述,统计起始日期,截止日期,GMV排名\n"
        record = f"{video(1)['url']},测试,0.002345,成交金额,万元, 完整原文 ,2026/11/01,2026-11-30,1\n"
        row = parse_buyin_file("百应.csv", (header + record).encode())[0]
        self.assertEqual((row["gmv"], row["periodStart"], row["periodEnd"], row["sourceRank"]),
                         ("23.45", "2026-11-01", "2026-11-30", 1))
        self.assertEqual(row["description"], " 完整原文 ")
        for wrong in (record.replace("万元", "约万元"), record.replace("成交金额", "结算金额")):
            with self.assertRaisesRegex(ApiError, "第 2 行"):
                parse_buyin_file("百应.csv", (header + wrong).encode())

    def test_partial_rankings_preserve_exact_scope_deduplicate_and_accept_a_full_replacement(self):
        ingest(self.task,"discovery",discovery_batch(self.task))
        batch=buyin_batch()
        for row in batch["rows"]:
            row.update(gmvMetric="成交金额",periodStart="2026-11-01",periodEnd="2026-11-30")
        first={**batch,"rows":batch["rows"][:9]}
        ingest(self.task,"buyin",first)
        ingest(self.task,"buyin",first)
        self.assertEqual(len(self.task["buyin"]),9)
        tenth=batch["rows"][9]
        for changed in ({"sourceUrl":RANKING+"?reportId=different"},{"rows":[dict(tenth,periodEnd="2026-11-29")]},
                        {"rows":[dict(tenth,gmvMetric="支付金额")]},{"productUrl":"https://example.test/products/2"},
                        {"rows":[dict(first["rows"][0],gmv="888.00")]},{"rows":[]}):
            with self.subTest(changed=changed),self.assertRaises(ApiError):
                ingest(self.task,"buyin",{**batch,"rows":[tenth],**changed})
            self.assertEqual(len(self.task["buyin"]),9)
        ingest(self.task,"buyin",{**batch,"rows":[tenth]})
        self.assertEqual(len(self.task["buyin"]),10)
        complete={**batch,"rows":[dict(row,periodEnd="2026-12-01") for row in batch["rows"]]}
        ingest(self.task,"buyin",complete)
        self.assertTrue(all(row["periodEnd"]=="2026-12-01" for row in self.task["buyin"]))
        self.assertEqual(self.task["buyin"][0]["id"],"dy_11")

    def test_explicit_report_id_can_reconcile_partial_rows_without_inventing_dates(self):
        ingest(self.task,"discovery",discovery_batch(self.task))
        batch={**buyin_batch(),"sourceUrl":RANKING+"?report_id=official-snapshot&page=1"}
        ingest(self.task,"buyin",{**batch,"rows":batch["rows"][:9]})
        ingest(self.task,"buyin",{**batch,"sourceUrl":RANKING+"?page=2&report_id=official-snapshot",
                                  "rows":[batch["rows"][9]]})
        self.assertEqual(len(self.task["buyin"]),10)
        self.assertNotIn("periodStart",self.task["buyin"][0])

    def test_undated_dynamic_page_accepts_replay_but_requires_evidence_for_additional_rows(self):
        ingest(self.task,"discovery",discovery_batch(self.task))
        batch=buyin_batch()
        part={**batch,"rows":batch["rows"][:9]}
        ingest(self.task,"buyin",part)
        ingest(self.task,"buyin",part)
        with self.assertRaisesRegex(ApiError,"同一份榜单"):
            ingest(self.task,"buyin",{**batch,"rows":[batch["rows"][9]]})
        self.assertEqual(len(self.task["buyin"]),9)

    def test_gmv_provenance_checks_period_and_preserves_analysis_when_adding_only_provenance(self):
        ingest(self.task, "discovery", discovery_batch(self.task))
        batch = buyin_batch()
        ingest(self.task, "buyin", batch)
        self.assertNotIn("periodStart", self.task["buyin"][0])
        self.assertNotIn("sourceUnit", self.task["buyin"][0])
        self.task["points"] = [{"label": "轻薄"}]
        for i, row in enumerate(batch["rows"]):
            row.update(periodStart="2026-11-01", periodEnd="2026-11-30", sourceAmount=row["gmv"],
                       sourceUnit="元", gmvMetric="成交金额（元）", sourceRank=11-i)
        ingest(self.task, "buyin", batch)
        self.assertEqual(self.task["points"], [{"label": "轻薄"}])
        self.assertEqual((self.task["buyin"][0]["gmvRank"], self.task["buyin"][0]["sourceRank"]), (1, 1))
        for change in ({"periodEnd": "2026-11-29"}, {"sourceAmount": "0.01"}, {"gmvMetric": "结算金额"},
                       {"sourceRank": 2}):
            rows = [*batch["rows"][:-1], batch["rows"][-1] | change]
            with self.assertRaises(ApiError):
                ingest(self.task, "buyin", batch | {"rows": rows})
        with self.assertRaisesRegex(ApiError, "十名以后"):
            ingest(self.task, "buyin", batch | {"rows": [dict(batch["rows"][0], sourceRank=11)]})

    def test_file_rejects_ambiguous_gmv_but_accepts_rankings_before_transcription(self):
        header = "视频链接,视频标题,成交金额（万元）,视频描述\n"
        for amount, description, expected in [("1-2万", "描述", "准确数值"), ("1元", "描述", "单位冲突")]:
            raw = header + f"{video(1)['url']},标题,{amount},{description}\n"
            with self.assertRaisesRegex(ApiError, "第 2 行.*" + expected):
                parse_buyin_file("金额.csv", raw.encode())
        rows = parse_buyin_file("金额.csv", f"作品链接,视频标题,GMV（元）\n{video(1)['url']},标题,135\n".encode())
        self.assertEqual(rows[0]["gmv"], "135.00")
        self.assertNotIn("description", rows[0])
        with self.assertRaises(ApiError):
            parse_buyin_file("数据.xlsx", b"plain text")


def migrate_research(connection, filename):
    path = Path(__file__).resolve().parents[1] / "services/api/alembic/versions" / filename
    spec = importlib.util.spec_from_file_location("research_revision", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with Operations.context(MigrationContext.configure(connection)):
        module.upgrade()


async def add_research_overview(connection):
    await connection.execute(text("""
        ALTER TABLE pg_temp.product_research ADD COLUMN overview jsonb
        GENERATED ALWAYS AS (public.research_overview_v1(payload)) STORED
    """))


class SingleConnectionSessions:
    """Isolate parallel worker/SSE tests in one rollback-only PostgreSQL connection."""
    def __init__(self, connection):
        self.factory = async_sessionmaker(connection, expire_on_commit=False, join_transaction_mode="create_savepoint")
        self.lock = asyncio.Lock()

    @asynccontextmanager
    async def begin(self):
        async with self.lock, self.factory.begin() as session:
            yield session

    @asynccontextmanager
    async def __call__(self):
        async with self.lock, self.factory() as session:
            yield session


def sse_events(response):
    assert response.headers["content-type"].startswith("text/event-stream")
    blocks = response.text.replace("\r\n", "\n").split("\n\n")
    return [dict(line.split(": ", 1) for line in block.splitlines()) for block in blocks if "event: " in block]


@unittest.skipUnless(os.getenv("RESEARCH_TEST_DB") == "1", "set RESEARCH_TEST_DB=1 for Postgres")
class PostgresWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_counts_current_and_legacy_discovery_samples(self):
        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("CREATE TEMP TABLE product_research (LIKE public.product_research INCLUDING ALL)"))
                await conn.execute(text("CREATE TEMP TABLE research_script_links (task_id text, script_id text)"))
                await conn.execute(text("CREATE TEMP TABLE scripts (id text, created_at text)"))
                legacy = store.new_task(PRODUCT, "旧样本", "", 3, 3)
                legacy["discoveryPool"] = [{"likes": likes} for likes in (0, 4999, 5000, 6000, 7000)]
                legacy["discovery"].pop("balancedReady")
                legacy["discovery"].update(total=5, counts={FORMATS[0]: 5})
                current = store.new_task(PRODUCT, "新样本", "", 3, 4)
                current["discoveryPool"] = [{"likes": 7000}]
                current["discovery"].update(total=1, highLikes=1, counts={FORMATS[0]: 1},
                                            sample=current["discoveryPool"], balancedReady=False)
                removed = {**current, "id": "removed", "deletedAt": current["createdAt"]}
                expired = {**current, "id": "expired"}
                await conn.execute(text("""INSERT INTO product_research (id, revision, payload, created_at, updated_at)
                    VALUES (:id, 1, CAST(:payload AS jsonb), now() - make_interval(days => :age), now())"""),
                    [{"id": task["id"], "payload": store.dump(task), "age": age}
                     for task, age in ((legacy, 0), (current, 0), (removed, 0), (expired, 7))])
                await conn.execute(text("INSERT INTO scripts VALUES ('linked', now()::text)"))
                await conn.execute(text("INSERT INTO research_script_links VALUES (:task, 'linked')"),
                                   {"task": legacy["id"]})
                with patch.object(research_dashboard, "session_factory", SingleConnectionSessions(conn)):
                    report = await research_dashboard.dashboard(research_dashboard.Days.week)
                self.assertEqual(report["totals"], {"tasks": 2, "videos": 6, "highLikes": 4,
                    "sampled": 4, "accepted": 0, "reviewed": 0, "scripts": 1})
                self.assertEqual(report["formats"][FORMATS[0]], 6)
                self.assertEqual([task["id"] for task in report["recent"]], sorted([legacy["id"], current["id"]]))
                self.assertEqual(report["trend"][-1], {"date": report["to"], "tasks": 2, "scripts": 1})
        finally:
            await engine.dispose()

    async def test_persisted_legacy_progress_matches_detail_listing_and_dashboard(self):
        engine=create_async_engine(settings.database_url,poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                transaction=await conn.begin()
                try:
                    await conn.execute(text("CREATE TEMP TABLE product_research (LIKE public.product_research INCLUDING ALL)"))
                    await conn.execute(text("CREATE TEMP TABLE research_script_links(task_id text,script_id text)"))
                    await conn.execute(text("CREATE TEMP TABLE scripts(id text,created_at text)"))
                    factory=SingleConnectionSessions(conn)
                    task=store.new_task(PRODUCT,"存量任务","",3,4)
                    task["sourceReports"]["discovery"]={"leads":[video(i) for i in range(36)]}
                    await conn.execute(text("""INSERT INTO product_research (id, revision, payload, updated_at)
                        VALUES (:id, 1, CAST(:data AS jsonb), now())"""), {"id": task["id"], "data": store.dump(task)})
                    with patch.object(store,"session_factory",factory), patch.object(research_dashboard,"session_factory",factory):
                        async def check(expected):
                            detail=store.public(await store.read(task["id"]))
                            listing=(await store.listing())[0]
                            bi=await research_dashboard.dashboard()
                            self.assertEqual((detail["step"],listing["step"],bi["recent"][0]["step"]),(expected,)*3)
                            self.assertEqual(detail["stageAccess"],listing["stageAccess"])
                            self.assertEqual(bi["stages"],{expected:1})
                            return detail
                        detail=await check("buyin")
                        self.assertTrue(detail["stageAccess"]["buyin"]["ready"])
                        self.assertEqual(detail["revision"],1)
                        self.assertEqual((await conn.execute(text("SELECT payload->>'step' FROM product_research"))).scalar(),"discovery")
                        ingest(task,"buyin",buyin_batch())
                        await store.save(task)
                        await check("analysis")
                        task.update(category="防晒衣",points=[{"label":"轻薄"}])
                        await store.save(task)
                        await check("benchmarks")
                        task.update(acceptedIds=["dy_1"],reviewed=True,scriptResults=[])
                        await store.save(task)
                        await check("script")
                        task["scriptResults"] = [{"benchmarkId": "dy_1", "scriptId": None}]
                        await store.save(task)
                        await check("script")
                        task["scriptResults"]=[{"benchmarkId":"dy_1","scriptId":"script_1"}]
                        await store.save(task)
                        await check("complete")
                finally:
                    await transaction.rollback()
        finally:
            await engine.dispose()

    async def test_http_workflow_stale_writes_scoped_delete_and_atomic_script(self):
        actor = CurrentUser("test", "test@example.test", "测试编辑", ["employee"])
        app = FastAPI()
        app.include_router(research.router, prefix="/api")
        app.include_router(run_api.router, prefix="/api")
        app.include_router(research_upload.router, prefix="/api")
        app.include_router(scripts.router, prefix="/api")
        for guard in [research.reader, research.writer, research.judge, research.author, run_api.reader]:
            app.dependency_overrides[guard.dependency] = lambda: actor
        app.dependency_overrides[scripts.require_read] = lambda: actor

        @app.exception_handler(ApiError)
        async def error_handler(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        engine = create_async_engine(settings.database_url, poolclass=NullPool)
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                await conn.execute(text("CREATE TEMP TABLE research_test_anchor (id integer)"))
                await conn.execute(text("SET LOCAL search_path TO pg_temp, public"))
                await conn.execute(text("CREATE TEMP TABLE users (id text PRIMARY KEY,is_active boolean)"))
                await conn.execute(text("INSERT INTO users VALUES ('test',true)"))
                await conn.run_sync(migrate_research, "0011_research.py")
                await conn.run_sync(migrate_research, "0013_research_events.py")
                for name in ["scripts", "script_versions"]:
                    await conn.execute(text(f"CREATE TEMP TABLE {name} (LIKE public.{name} INCLUDING ALL)"))
                await conn.run_sync(migrate_research, "0014_research_dashboard.py")
                await conn.run_sync(migrate_research, "0018_script_benchmarks.py")
                await add_research_overview(conn)
                await conn.execute(text("CREATE TEMP TABLE app_meta (key text PRIMARY KEY, value text NOT NULL)"))
                temporary = (await conn.execute(text(
                    "SELECT count(*) FROM pg_class WHERE oid IN ('scripts'::regclass, 'product_research'::regclass, "
                    "'script_versions'::regclass) AND relnamespace=pg_my_temp_schema()"))).scalar()
                self.assertEqual(temporary, 3)
                factory = SingleConnectionSessions(conn)
                async def analyze(task, _):
                    return rank_points(task["buyin"], mentions(task["buyin"]))
                with patch.object(store, "session_factory", factory), \
                        patch("app.core.research.analysis.analyze_evidence", analyze), \
                        patch.object(runs.rbac, "permissions_for", AsyncMock(return_value=[])), \
                        patch.object(runs,"buyin_status",AsyncMock(return_value={"mode":"http","ready":True})), patch("app.core.knowledge_sync.touch"):
                    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                                 base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
                        response = await client.post("/api/research", json={"productUrl": PRODUCT, "category": "防晒衣",
                                                     "sampleSize": 4, "candidateCount": 2})
                        self.assertEqual(response.status_code, 201, response.text)
                        task = response.json()
                        self.assertNotIn("workflowVersion", task)
                        base = "/api/research/" + task["id"]

                        async def post(path, body=None, status=200):
                            result = await client.post(base + path, json=body or {})
                            self.assertEqual(result.status_code, status, result.text)
                            return result.json()

                        await post("/generate", status=404)
                        async def exercise_stream():
                            waiting, release = asyncio.Event(), asyncio.Event()
                            async def collect(task, stage):
                                self.assertEqual(stage, "discovery")
                                waiting.set()
                                await release.wait()
                                return research_sources.ProviderReport.model_validate(discovery_batch(task)).model_dump(mode="json")
                            request = {"action": "discovery", "revision": task["revision"]}
                            with patch.object(runs.rbac, "permissions_for", AsyncMock(return_value=[p[0] for p in PERMISSIONS])), patch.object(research_sources, "collect", collect), patch.object(run_api.auth, "current_user", AsyncMock(return_value=actor)):
                                run = (await post("/runs", request, 202))["run"]
                                await asyncio.wait_for(waiting.wait(), 3)
                                self.assertEqual((await post("/runs", request, 202))["run"]["id"], run["id"])
                                self.assertEqual((await client.get(base + "/runs/active")).json()["run"]["id"], run["id"])
                                path = base + "/runs/" + run["id"] + "/events"
                                # Read only the first event, disconnect; the worker remains running.
                                iterator = research_stream.events(task["id"], run["id"], 0)
                                first = await anext(iterator)
                                await iterator.aclose()
                                self.assertEqual(first["event"], "start")
                                release.set()
                                # Multiple watchers can resume from the same cursor independently.
                                watchers = await asyncio.gather(*(client.get(path, headers={"Last-Event-ID": first["id"]}) for _ in range(3)))
                                resumed = sse_events(watchers[0])
                                for watcher in watchers[1:]:
                                    self.assertEqual(sse_events(watcher), resumed)
                                self.assertTrue(all(int(e["id"]) > int(first["id"]) for e in resumed))
                                self.assertEqual([e["event"] for e in resumed], ["progress"] * 3 + ["completed"])
                                self.assertEqual(json.loads(resumed[-1]["data"])["step"], "buyin")
                                recent = (await client.get(base + "/runs/active")).json()
                                self.assertIsNone(recent["run"])
                                self.assertEqual(recent["recent"]["status"], "completed")
                                with patch.object(runs, "buyin_status", AsyncMock(return_value={
                                    "ready":False, "mode":"unconfigured", "reason":"请先完成官方授权。"})):
                                    denied = await post("/runs", {"action":"buyin","revision":2}, status=409)
                                    self.assertIn("官方授权",denied["error"])
                                    latest = (await client.get(base + "/runs/active")).json()["recent"]
                                    self.assertEqual(latest["id"],run["id"])
                                with patch.object(run_api.auth, "current_user", AsyncMock(return_value=None)):
                                    revoked = sse_events(await client.get(path))
                                    self.assertEqual(len(revoked), 1)
                                    self.assertEqual(json.loads(revoked[0]["data"])["code"], 403)
                                self.assertEqual(sse_events(await client.get(path))[-1]["event"], "completed")
                                with patch.object(research_sources, "collect", AsyncMock(side_effect=ApiError(503, "需要百应授权"))):
                                    failed = (await post("/runs", {"action": "buyin", "revision": 2}, 202))["run"]
                                    stream = sse_events(await client.get(base + "/runs/" + failed["id"] + "/events"))
                                    self.assertEqual(stream[-1]["event"], "error")
                                    self.assertEqual(json.loads(stream[-1]["data"])["message"], "需要百应授权")
                                for interruption in ("stale_revision", "disabled_user"):
                                    entered, resume = asyncio.Event(), asyncio.Event()
                                    async def pending_buyin(task, _):
                                        entered.set()
                                        await resume.wait()
                                        return research_sources.ProviderReport.model_validate(buyin_batch()).model_dump(mode="json")
                                    current = (await client.get(base)).json()
                                    with patch.object(research_sources, "collect", pending_buyin):
                                        live = (await post("/runs", {"action": "buyin", "revision": current["revision"]}, 202))["run"]
                                        await asyncio.wait_for(entered.wait(), 3)
                                        if interruption == "stale_revision":
                                            correction = await client.patch(base, json={"productName": "已校正", "revision": current["revision"]})
                                            self.assertEqual(correction.status_code, 200)
                                        else:
                                            await conn.execute(text("UPDATE users SET is_active=false WHERE id='test'"))
                                        resume.set()
                                        stream = sse_events(await client.get(base + "/runs/" + live["id"] + "/events"))
                                        self.assertEqual(stream[-1]["event"], "error")
                                        self.assertEqual(json.loads(stream[-1]["data"])["code"], 409 if interruption == "stale_revision" else 403)
                                        self.assertFalse((await client.get(base)).json()["buyin"])
                                        await conn.execute(text("UPDATE users SET is_active=true WHERE id='test'"))
                            with patch.object(runs.rbac, "permissions_for", AsyncMock(return_value=[])):
                                self.assertEqual((await client.get(path)).status_code, 403)
                        await exercise_stream()
                        await post("/import/buyin", buyin_batch() | {"revision": 1}, status=409)
                        uploaded = await client.post(base + "/import/buyin/file",
                                       files={"file": ("百应.csv", buyin_csv().encode("utf-8-sig"), "text/csv")},
                                       data={"sourceUrl": RANKING, "confirmedProductUrl": PRODUCT,
                                             "revision": str((await client.get(base)).json()["revision"])})
                        self.assertEqual(uploaded.status_code, 200, uploaded.text)
                        self.assertEqual(uploaded.json()["buyin"][0]["gmv"], 100.11)
                        task = await post("/analyze")
                        self.assertEqual(task["query"], "轻薄 防晒衣")
                        linked = video(91) | {"productCards": [{"url": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=9100"}]}
                        candidates = {"rows": [linked, video(92)], "sourceUrl": "https://www.douyin.com/search",
                                      "query": task["query"]}
                        await post("/import/benchmarks", candidates | {"query": "过期"}, status=400)
                        task = await post("/import/benchmarks", candidates)
                        accepted, removed = [v["id"] for v in task["benchmarks"]]
                        self.assertEqual((await client.delete(base + "/benchmarks/" + removed,params={"reason":"不适合本期拍摄"})).status_code, 200)
                        await post("/review", {"acceptedIds": [removed]}, status=400)
                        await post("/review", {"acceptedIds": [accepted]}, status=409)
                        await post("/review", {"acceptedIds": [accepted], "verificationNotes": {accepted: "已打开作品及账号逐项核对。"}})
                        task = (await client.get(base)).json()
                        self.assertEqual(task["step"], "script")
                        await post("/runs", {"action": "generate", "revision": task["revision"],
                                             "benchmarkIds": [accepted]}, status=422)
                        for table in ["scripts", "script_versions", "research_script_links"]:
                            self.assertEqual((await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar(), 0)
            finally:
                await transaction.rollback()
                await engine.dispose()


if __name__ == "__main__":
    unittest.main()