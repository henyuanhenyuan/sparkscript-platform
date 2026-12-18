"""Product-name intake works without inventing a product URL or losing later identity checks."""
import unittest
from unittest.mock import AsyncMock, patch
from urllib.parse import quote

import httpx
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.api import research
from app.core.research import operations as research_operations, runs as research_runs, sources as research_sources, store as store
from app.core.auth import CurrentUser
from app.core.errors import ApiError


PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65001"


class ProductNameResearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.actor = CurrentUser("test", "test@example.test", "测试编辑", ["employee"])
        app = FastAPI()
        app.include_router(research.router, prefix="/api")
        for guard in (research.reader, research.writer):
            app.dependency_overrides[guard.dependency] = lambda: self.actor

        @app.exception_handler(ApiError)
        async def error_handler(_, exc):
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                       base_url="http://research.test", headers={"Origin": "http://research.test"})
        self.addAsyncCleanup(self.client.aclose)

    async def test_name_alone_creates_research_and_preserves_the_search_term(self):
        for url in ({}, {"productUrl": ""}, {"productUrl": None}):
            with self.subTest(url=url), patch.object(store, "create", AsyncMock(side_effect=store.public)):
                response = await self.client.post("/api/research", json={"productName": "  轻雾腮红液  ", **url})
                self.assertEqual(response.status_code, 201, response.text)
                self.assertEqual(response.json()["productName"], "轻雾腮红液")
                self.assertEqual(response.json()["productUrl"], "")

    async def test_blank_identity_and_invalid_links_are_rejected_before_saving(self):
        invalid = ({}, {"productName": "   "}, {"productUrl": "   ", "productName": " "},
                   {"productName": "腮红液", "productUrl": "不是链接"}, {"productName": "商品" * 81})
        with patch.object(store, "create", AsyncMock()) as create:
            for payload in invalid:
                with self.subTest(payload=payload):
                    response = await self.client.post("/api/research", json=payload)
                    self.assertEqual(response.status_code, 400, response.text)
            create.assert_not_awaited()

    async def test_link_only_intake_still_creates_research(self):
        with patch.object(store, "create", AsyncMock(side_effect=store.public)):
            response = await self.client.post("/api/research", json={"productUrl": PRODUCT})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["productUrl"], PRODUCT)

    async def test_keyword_results_keep_real_search_receipts_without_claiming_a_product_identity(self):
        task = store.new_task("", "轻雾腮红液", "", 10, 20)
        search_url = "https://www.douyin.com/search/" + quote(task["productName"]) + "?type=video"
        video_url = "https://www.douyin.com/video/123"
        report = research_sources.validated_report({
            "sourceUrl": search_url, "searchSucceeded": True, "rows": [],
            "leads": [{"url": video_url, "title": "腮红试色", "platform": "抖音",
                       "searchQuery": task["productName"], "searchUrl": search_url}],
            "searches": [{"query": task["productName"], "searchQuery": task["productName"],
                          "searchUrl": search_url, "observedOn": task["windowEnd"],
                          "candidates": 1, "candidateUrls": [video_url]}],
        })
        with patch.object(store, "read", AsyncMock(return_value=task)), \
             patch.object(store, "persist", AsyncMock(return_value=task)), \
             patch.object(research_sources, "collect", AsyncMock(return_value=report)):
            result = await research_operations.execute(task["id"], "discovery", 1, self.actor)
        saved = result["sourceReports"]["discovery"]
        self.assertEqual(saved["sourceUrl"], search_url)
        self.assertEqual(saved["searches"][0]["candidateIds"], ["dy_123"])
        self.assertEqual(saved["leads"][0]["url"], video_url)
        self.assertEqual(saved["leads"][0]["productRelation"], "unknown")
        self.assertTrue(saved["searchSucceeded"])
        self.assertEqual(result["productUrl"], "")
        self.assertNotIn("resolvedProductUrl", result)

    async def test_name_research_can_bind_a_product_link_and_recheck_saved_leads(self):
        task = store.new_task("", "轻雾腮红液", "腮红", 10, 20)
        task["sourceReports"]["discovery"] = {"leads": [{
            "url": "https://www.douyin.com/video/123", "title": "同款试色", "platform": "抖音",
            "publishedAt": task["windowEnd"], "likes": 100, "format": "真人口播",
            "productCards": [{"url": PRODUCT, "title": "轻雾腮红液", "source": "video_anchor"}],
        }]}
        with patch.object(store, "read", AsyncMock(return_value=task)), \
             patch.object(store, "save", AsyncMock(side_effect=store.public)), \
             patch.object(research_runs, "resume_after_input", AsyncMock(side_effect=lambda updated, *_: updated)):
            response = await self.client.patch("/api/research/" + task["id"],
                                              json={"revision": 1, "productUrl": PRODUCT})
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["productUrl"], PRODUCT)
        self.assertEqual(result["discovery"]["sample"][0]["matchType"], "same_product")
        self.assertEqual(result["sourceReports"]["discovery"]["leads"], [])

    async def test_an_existing_product_link_cannot_be_replaced_through_name_intake(self):
        task = store.new_task(PRODUCT, "轻雾腮红液", "腮红", 10, 20)
        with patch.object(store, "read", AsyncMock(return_value=task)), patch.object(store, "save", AsyncMock()) as save:
            response = await self.client.patch("/api/research/" + task["id"],
                json={"revision": 1, "productUrl": PRODUCT.replace("65001", "65002")})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(task["productUrl"], PRODUCT)
        save.assert_not_awaited()