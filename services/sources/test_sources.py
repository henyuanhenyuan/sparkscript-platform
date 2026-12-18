import unittest
from decimal import Decimal
from threading import Event
from unittest.mock import patch
from yt_dlp import YoutubeDL

from buyin import ReportUnavailable, is_buyin, source_money, source_period, yuan
from benchmark_candidates import rank, video_key
from publisher_links import declared_links
from video_metadata import product_link_in, read_metadata, verified, _read_hit
from web_search import product_terms, search


class SourceEvidenceTests(unittest.TestCase):
    def test_cross_platform_search_and_duplicate_exclusions(self):
        dy="https://www.douyin.com/video/112"
        bili="https://www.bilibili.com/video/BVabc"
        yt="https://www.youtube.com/watch?v=abc123"
        task={"searchName":"木柯诗高光腮红液双头多用液同色系","category":"腮红","query":"显色 腮红",
              "benchmarkSearch":True,"candidateCount":4,"excludedVideoIds":[video_key(bili+"?utm_source=old")]}
        receipts=[]
        def lookup(method,term,backend,limit):
            if "site:bilibili" in term:
                return [(bili,"显色腮红手背试色",""),("https://www.bilibili.com/channel","频道","")]
            if "site:douyin" in term:
                return [(dy,"木柯诗腮红液显色测试",""),("https://www.douyin.com/video/115","晚上买菜","")]
            if "site:youtube" in term:
                return [(yt,"手背试色","腮红显色实拍")]
            raise TimeoutError
        with patch("web_search._lookup",side_effect=lookup):
            results=search(task,on_search=receipts.append)
        self.assertEqual({item["candidates"] for item in receipts if item["status"]=="completed"},{1,2})
        self.assertEqual(len(receipts),8)
        self.assertTrue(all(item["candidates"] is None for item in receipts if item["status"]=="failed"))
        self.assertEqual(len(results["warnings"]),4)
        result=rank({**task,"hits":results["hits"]})
        self.assertEqual(set(result["ignored"]),{bili})
        self.assertEqual({item["url"] for item in result["ranked"]},{dy,yt})
        youtube=next(item for item in result["ranked"] if item["url"]==yt)
        self.assertIn("搜索摘录",youtube["evidence"])
        self.assertNotIn("发布者原文",youtube["evidence"])
        self.assertTrue(all(item["searchQuery"] and item["searchUrl"] for item in results["hits"]))

    def test_confirmed_empty_search_and_total_failure_report_separately(self):
        task={"searchName":"商品名"}
        completed=[]
        with patch("web_search._lookup",return_value=[]):
            self.assertEqual(search(task,on_success=lambda:completed.append(True))["hits"],[])
        self.assertEqual(len(completed),3)
        completed.clear()
        with patch("web_search._lookup",side_effect=TimeoutError):
            response=search(task,on_success=lambda:completed.append(True))
        self.assertEqual(completed,[])
        self.assertEqual(len(response["warnings"]),3)

    def test_real_publisher_cart_stays_attached_to_its_own_video(self):
        task={"productUrl":"https://item.jd.com/111.html"}
        own="https://item.jd.com/222.html"
        description="手背实测\n商品 "+own+"，主页 https://jd.com/\n"+own
        cards=declared_links(description,task)
        self.assertEqual([(card["url"],card["source"],card["matched"]) for card in cards],[(own,"publisher_link",False)])
        self.assertTrue(declared_links(task["productUrl"],task)[0]["matched"])
        hit={"url":"https://www.bilibili.com/video/BVabc","title":"腮红","searchSnippet":task["productUrl"]}
        info={"title":"腮红试色","description":description,"upload_date":"20261130","like_count":0,
              "width":720,"height":1080,"duration":11}
        with patch.object(YoutubeDL,"extract_info",return_value=info):
            row=_read_hit(hit,task)
        self.assertTrue(row["_leadOnly"])
        self.assertEqual(row["productCards"],cards)
        self.assertEqual(row["productUrl"],own)
        self.assertEqual((row["format"],row["publishedAt"],row["likes"]),("竖屏极短视频","2026-11-30",0))
        with patch.object(YoutubeDL,"extract_info",return_value={**info,"description":"发布者无购物链接"}):
            row=_read_hit(hit,{**task,"benchmarkSearch":True})
        self.assertFalse(row["productCards"])
        self.assertNotIn("commerce",row)
    def test_public_search_terms_partial_providers_and_tracked_product_card(self):
        title = "木柯诗高光腮红液双头多用液同色系"
        self.assertEqual(product_terms(title),"木柯诗 腮红液")
        lead = "https://www.douyin.com/video/111"
        found, warnings = [], []
        def lookup(kind, term, engine,limit):
            if "site:douyin.com/video" in term:
                self.assertEqual(engine,"bing")
                return [(lead,"一条待核验视频","")]
            raise TimeoutError
        with patch("web_search._lookup",side_effect=lookup):
            result = search({"searchName":title},on_hit=found.append,on_warning=warnings.append)
        self.assertEqual(found,result["hits"])
        self.assertEqual(found[0]["url"],lead)
        self.assertEqual(len(warnings),2)
        sku = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"
        self.assertTrue(product_link_in("商品 " + sku + "&utm_source=sample",sku))
        self.assertFalse(product_link_in("商品 " + sku + "4&utm_source=sample",sku))
    def test_gmv_requires_exact_money(self):
        self.assertEqual(yuan("￥1.25万元"), Decimal(12500))
        self.assertEqual(source_money("0.002345", "万元"), (Decimal("23.45"), "万元"))
        self.assertEqual(source_money("2345", "分"), (Decimal("23.45"), "分"))
        self.assertEqual(source_money("0"), (Decimal(0), None))
        with self.assertRaises(ReportUnavailable):
            source_money("1万元", "元")
        for unknown in ("1万～2万", "保密", "123 件"):
            with self.assertRaises(ReportUnavailable):
                yuan(unknown)
        self.assertTrue(is_buyin("https://buyin.jinritemai.com/report"))
        self.assertFalse(is_buyin("https://report.example.com"))

    def test_period_requires_explicit_dates_on_the_report(self):
        base = "https://buyin.jinritemai.com/report"
        self.assertEqual(source_period(base + "?productId=1#/?start_date=20261101&endDate=2026-11-30"),
                         {"periodStart": "2026-11-01", "periodEnd": "2026-11-30"})
        self.assertEqual(source_period(base + "?period=last30d&startDate=bad"), {})
        with self.assertRaises(ReportUnavailable):
            source_period(base + "?startDate=2026-11-01#/?startDate=2026-11-02")

    def test_publisher_evidence(self):
        task = {"productUrl": "https://item.jd.com/123.html"}
        hit = {"url": "https://www.bilibili.com/video/BV1", "title": "视频"}
        info = {"description": task["productUrl"] + " #真人口播", "upload_date": "20260611",
                "like_count": 0, "height": 1080, "width": 720, "duration": 30}
        self.assertEqual(verified(info,hit,task)["likes"], 0)
        self.assertIsNone(verified({**info, "description": "近似商品没有链接"},hit,task))
        self.assertIsNone(verified({**info, "description": task["productUrl"] + "5"},hit,task))
        self.assertIsNone(verified({**info, "like_count": None},hit,task))

    def test_a_slow_first_hit_does_not_block_verified_rows(self):
        released = Event()
        hits = [{"url": "slow"}, {"url": "fast"}]
        arrived = []

        def read(hit, _task):
            if hit["url"] == "slow":
                self.assertTrue(released.wait(2))
            return hit

        def completed(row):
            arrived.append(row["url"])
            released.set()

        with patch("video_metadata._read_hit", side_effect=read):
            result = read_metadata({"hits": hits}, on_row=completed)
        self.assertEqual(arrived, ["fast", "slow"])
        self.assertEqual(result["rows"], hits)
