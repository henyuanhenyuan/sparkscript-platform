"""Product linkage is independently checked before a search lead becomes a sample."""
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services/api"))
from app.core.research import similarity as sim
from app.core.errors import ApiError

PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"
OTHER = "https://item.jd.com/99881.html"
TASK = {"productUrl":PRODUCT,"productName":"松野316不锈钢保温杯带提手便携水杯","category":"保温杯",
        "windowStart":"2026-09-02","windowEnd":"2026-12-02"}

def video(i=1, **kwargs):
    return {"url":f"https://www.douyin.com/video/{i}","title":"原视频标题","publishedAt":"2026-10-01",
            "platform":"douyin","likes":0,"format":"真人口播",**kwargs}

def card(url=OTHER,title="云谷316不锈钢保温杯500ml",source="video_anchor"):
    return {"title":title,"url":url,"source":source}

class ProductSampleTests(unittest.IsolatedAsyncioTestCase):
    async def test_category_correction_reuses_saved_cart_and_rechecks_previous_similar_sample(self):
        from app.core.research.store import new_task
        task = new_task(PRODUCT, TASK["productName"], TASK["category"], 2, 2)
        record = video(21, publishedAt=task["windowEnd"], productCards=[card()])
        task["sourceReports"]["discovery"] = {"leads": [record], "sourceUrl": PRODUCT}
        with patch.object(sim, "_evaluate", AsyncMock(return_value={card()["title"]:True})):
            await sim.refresh_product_matches(task)
        self.assertEqual(task["discovery"]["total"], 1)
        self.assertEqual(task["discoveryPool"][0]["matchedProductUrl"], OTHER)
        task["category"] = "杯刷"
        with patch.object(sim, "_evaluate", AsyncMock(return_value={})):
            await sim.refresh_product_matches(task)
        self.assertEqual(task["discovery"]["total"], 0)
        remaining = task["sourceReports"]["discovery"]["leads"]
        self.assertEqual(remaining[0]["productRelation"], "unknown")
        self.assertNotIn("matchedProductUrl", remaining[0])

    async def test_platform_sku_not_query_tracking_or_other_platform_numeric_id(self):
        for a,b in (
            ("https://item.jd.com/333.html","https://item.m.jd.com/product/333.html?utm_source=hi"),
            ("https://item.taobao.com/item.htm?id=333","https://detail.tmall.com/item.htm?sku=9&id=333"),
            ("https://mobile.yangkeduo.com/goods.html?goods_id=333","https://mobile.pinduoduo.com/goods.html?goods_id=333&x=1"),
            ("https://amazon.com/dp/B001234567","https://www.amazon.com/shoes/gp/product/B001234567/ref=qa"),
        ):
            with self.subTest(a=a):
                self.assertEqual(sim.product_key(a),sim.product_key(b))
                with patch.object(sim,"effective_llm_config",AsyncMock()) as cfg:
                    rows,_=await sim.annotate_discovery({**TASK,"productUrl":a},[video(productCards=[card(b,"")])],[])
                    self.assertEqual(rows[0]["productUrl"],b)
                    cfg.assert_not_called()
        self.assertNotEqual(sim.product_key("https://item.jd.com/333.html"),sim.product_key("https://item.taobao.com/item.htm?id=333"))
        self.assertNotEqual(sim.product_key("https://amazon.com/dp/B001234567"),sim.product_key("https://amazon.de/dp/B001234567"))
    async def test_exact_cart_needs_no_model_and_retains_every_promotion(self):
        items=[card(PRODUCT,"水杯"),card(title="第二件"),dict(card(title="第二件"),promotionId="8")]
        with patch.object(sim,"effective_llm_config",AsyncMock()) as cfg:
            eligible,rest=await sim.annotate_discovery(TASK,[],[video(productCards=items)])
        self.assertFalse(rest)
        self.assertEqual(eligible[0]["matchType"],"same_product")
        self.assertEqual(eligible[0]["matchedProductUrl"],PRODUCT)
        self.assertEqual(eligible[0]["likes"],0)
        self.assertEqual([c["matched"] for c in eligible[0]["productCards"]],[True,False,False])
        cfg.assert_not_called()

    async def test_different_publisher_link_can_be_promoted_without_trusting_video_title(self):
        row=video(title="其他不相关视频名",productCards=[card(source="publisher_link")])
        async def embed(names,cfg):return [[1.0,0.0] for _ in names]
        with patch.object(sim,"effective_llm_config",AsyncMock(return_value={"embedModel":"bge-m3"})),patch.object(sim,"_embed_many",side_effect=embed):
            eligible,leads=await sim.annotate_discovery(TASK,[],[row])
        self.assertFalse(leads)
        actual=eligible[0]
        self.assertEqual((actual["matchType"],actual["matchedProductTitle"],actual["matchedProductUrl"]),
                         ("similar_product",row["productCards"][0]["title"],OTHER))
        self.assertFalse(actual["productCards"][0]["matched"])
        self.assertEqual(actual["productCards"][0]["relation"],"similar")
        self.assertNotEqual(actual["matchedProductUrl"],TASK["productUrl"])
        self.assertIn(TASK["productName"],actual["matchReason"])
        from app.core.research.store import new_task
        from app.core.research.evidence import ingest
        current = new_task(PRODUCT,TASK["productName"],TASK["category"],2,2)
        current.update(windowStart=TASK["windowStart"],windowEnd=TASK["windowEnd"])
        ingest(current,"discovery",{"sourceUrl":row["url"],"productUrl":PRODUCT,"rows":eligible})
        saved = current["discoveryPool"][0]
        self.assertEqual((saved["matchType"],saved["productUrl"],saved["productCards"][0]["relation"]),
                         ("similar_product",OTHER,"similar"))

    async def test_no_invented_card_from_video_copy_or_report_url(self):
        rows=[video(i,title=TASK["productName"],description=TASK["productName"]+" "+PRODUCT,
                    commerce=True,productUrl=PRODUCT,productCards=[],cardChecked=True,
                    matchType="similar_product",matchedProductUrl=PRODUCT) for i in (1,2)]
        rows[1].update(url="https://www.bilibili.com/video/BVtest", platform="哔哩哔哩")
        eligible,remaining=await sim.annotate_discovery(TASK,rows,[])
        self.assertEqual(len(eligible),1)
        self.assertEqual(eligible[0]["productMatchSource"],"publisher_link")
        self.assertEqual(eligible[0]["productCards"],[])
        self.assertNotIn("matchedProductUrl",remaining[0])
        self.assertNotIn("matchType",remaining[0])

    async def test_incomplete_and_unavailable_stay_leads_with_real_urls(self):
        records=[video(1,productCards=[card(PRODUCT)],likes=None),video(2,productCards=[card()],publishedAt="2020-01-01"),
                 video(3,productCards=[card()]),video(4,productCards=[card(source="search_hint")])]
        with patch.object(sim,"effective_llm_config",AsyncMock(side_effect=ApiError(503,"offline"))):
            eligible,leads=await sim.annotate_discovery(TASK,records,[])
        self.assertFalse(eligible)
        self.assertEqual(len(leads),4)
        self.assertEqual(leads[0]["matchType"],"same_product")
        self.assertIn("点赞",leads[0]["matchReason"])
        self.assertTrue(all(r["productCards"] for r in leads))
        self.assertTrue(all("matchType" not in r for r in leads[1:]))

    async def test_disjoint_metadata_merged_no_repeated_embeddings_and_accessory_excluded(self):
        c=card()
        records=[video(1,productCards=[c]),video(2,productCards=[c]),video(3,productCards=[card(title="保温杯替换杯盖")])]
        lead=records.pop(0); lead.pop("likes")
        metadata=video(1)
        async def embed(names,cfg):return [[1.,0.] for _ in names]
        with patch.object(sim,"effective_llm_config",AsyncMock(return_value={"embedModel":"bge-m3"})),patch.object(sim,"_embed_many",side_effect=embed) as calls:
            eligible,remaining=await sim.annotate_discovery(TASK,[metadata,*records],[lead])
        self.assertEqual(len(eligible),2)
        self.assertEqual(remaining[0]["url"],records[-1]["url"])
        self.assertEqual(sum(call.args[0].count(c["title"]) for call in calls.await_args_list),1)

    @unittest.skipUnless(os.getenv("PRODUCT_EMBED_LIVE")=="1","optional local BGE-M3 verification")
    async def test_local_bge_different_brand_accessory_and_unrelated(self):
        from app.core.llm import close_client
        self.addAsyncCleanup(close_client)
        cfg={"provider":"ollama","baseUrl":"http://127.0.0.1:11434","embedModel":"bge-m3"}
        names=["云谷316不锈钢保温杯500ml","贝莱双层真空保温水杯带盖便携","保温杯专用硅胶防滑杯套","不锈钢保温杯替换盖",
               "清洗保温杯的杯刷","保温袋午餐包","运动鞋透气网面"]
        with patch.object(sim,"effective_llm_config",AsyncMock(return_value=cfg)):
            eligible,remaining=await sim.annotate_discovery(TASK,[],[video(i,productCards=[card(title=n)]) for i,n in enumerate(names)])
        self.assertEqual([r["matchedProductTitle"] for r in eligible],names[:2])
        self.assertEqual(len(remaining),5)

if __name__=="__main__":
    unittest.main()