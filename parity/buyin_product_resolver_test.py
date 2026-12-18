"""Promotion IDs must come from the submitted video's matching commerce anchor."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
from app.core import buyin_product_resolver as resolver

SKU, VIDEO, PROMOTION = "84711", "7653736433160980623", "95712"
CONNECTION = {"enabled": True, "baseUrl": "https://provider.test", "apiKey": "fixture-key"}


def detail(cards):
    return {"aweme_id": VIDEO, "anchor_info": {"extra": json.dumps(cards)}}


class AnchorIdentity(unittest.TestCase):
    def test_requires_product_and_promotion_on_the_same_attached_card(self):
        cards = [{"product_id": SKU, "promotion_id": PROMOTION},
                 {"product_id": "999", "promotion_id": "99999"}]
        self.assertEqual(resolver.promotion_from_video(detail(cards), VIDEO, SKU), PROMOTION)
        for cards in ([{"product_id": "999", "promotion_id": PROMOTION}],
                      [{"product_id": SKU}, {"promotion_id": PROMOTION}],
                      [{"product_id": SKU, "promotion_id": "https://example.test"}],
                      [{"product_id": SKU, "promotion_id": PROMOTION},
                       {"product_id": SKU, "promotion_id": "11111"}]):
            with self.subTest(cards=cards):
                self.assertIsNone(resolver.promotion_from_video(detail(cards), VIDEO, SKU))
        self.assertIsNone(resolver.promotion_from_video(detail([{"product_id": SKU, "promotion_id": PROMOTION}]), "123", SKU))

    def test_common_anchor_must_belong_to_this_video(self):
        extra = json.dumps([{"product_id": SKU, "promotion_id": PROMOTION}])
        value = {"aweme_id": VIDEO, "common_anchor": {"aweme_id": VIDEO, "basic_info": {"extra": extra}}}
        self.assertEqual(resolver.promotion_from_video(value, VIDEO, SKU), PROMOTION)
        value["common_anchor"]["aweme_id"] = "222"
        self.assertIsNone(resolver.promotion_from_video(value, VIDEO, SKU))


class SourceLookup(unittest.IsolatedAsyncioTestCase):
    async def lookup(self, product_url, handler, connection=CONNECTION):
        original = httpx.AsyncClient
        with patch.object(resolver.httpx, "AsyncClient", side_effect=lambda **kw: original(transport=httpx.MockTransport(handler), **kw)):
            return await resolver.resolve(product_url, SKU, connection)

    async def test_follows_only_official_share_redirects_and_checks_detail_identity(self):
        calls = []
        def handle(request):
            calls.append(request)
            if request.url.host == "v.douyin.com":
                self.assertNotIn("authorization", request.headers)
                return httpx.Response(302, headers={"Location": "https://www.douyin.com/video/" + VIDEO})
            self.assertEqual(request.url.path, "/api/v1/douyin/app/v3/fetch_one_video_v2")
            self.assertEqual(request.url.params["aweme_id"], VIDEO)
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-key")
            return httpx.Response(200, json={"data": {"aweme_detail": detail([{"product_id": SKU, "promotion_id": PROMOTION}])}})
        self.assertEqual(await self.lookup("https://v.douyin.com/fixture/", handle), PROMOTION)
        self.assertEqual(len(calls), 2)

    async def test_external_redirect_and_disabled_source_do_not_disclose_credentials(self):
        calls = []
        def handle(request):
            calls.append(request)
            return httpx.Response(302, headers={"Location": "https://example.test/video/" + VIDEO})
        self.assertIsNone(await self.lookup("https://v.douyin.com/fixture/", handle))
        self.assertEqual(len(calls), 1)
        self.assertIsNone(await self.lookup("https://v.douyin.com/fixture/", handle, {**CONNECTION, "enabled": False}))
        self.assertEqual(len(calls), 1)

    async def test_invalid_detail_and_nonvideo_product_urls_have_no_promotion(self):
        def handle(request):
            return httpx.Response(200, json={"data": {"aweme_detail": {**detail([]), "aweme_id": "111"}}})
        self.assertIsNone(await self.lookup("https://www.douyin.com/video/" + VIDEO, handle))
        self.assertIsNone(await self.lookup("https://haohuo.jinritemai.com/product/" + SKU, handle))


if __name__ == "__main__":
    unittest.main()
