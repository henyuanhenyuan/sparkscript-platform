from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import httpx

from app.core import speech_media
from app.core.errors import ApiError


class ResearchSpeechSourceTest(IsolatedAsyncioTestCase):
    async def test_reads_video_from_the_deployment_source_without_a_saved_override(self):
        def reply(request):
            self.assertEqual(request.url.host, "deployment.example")
            self.assertEqual(request.url.params["aweme_id"], "123")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture")
            return httpx.Response(200, json={"data": {"aweme_detail": {
                "aweme_id": "123", "video": {"play_addr": {"url_list": ["https://www.douyin.com/play/123"]}},
            }}})

        transport = httpx.MockTransport(reply)
        client = httpx.AsyncClient(transport=transport)
        self.addAsyncCleanup(client.aclose)
        defaults = SimpleNamespace(tikhub_api_key="fixture", tikhub_base_url="https://deployment.example")
        with patch.object(speech_media, "settings", defaults, create=True), \
             patch.object(speech_media, "get_connection", AsyncMock(return_value=None)), \
             patch.object(speech_media, "local_media_urls") as local, \
             patch.object(speech_media.httpx, "AsyncClient", return_value=client):
            urls = await speech_media.video_urls("dy_123")
        self.assertEqual(urls, ["https://www.douyin.com/play/123"])
        local.assert_not_called()

    async def test_explicitly_disabled_source_does_not_fall_back_to_deployment_credentials(self):
        defaults = SimpleNamespace(tikhub_api_key="fixture", tikhub_base_url="https://deployment.example")
        with patch.object(speech_media, "settings", defaults, create=True), \
             patch.object(speech_media, "get_connection", AsyncMock(return_value={"enabled": False})), \
             patch.object(speech_media, "local_media_urls") as local, \
             patch.object(speech_media.httpx, "AsyncClient") as client:
            with self.assertRaisesRegex(ApiError, "启用抖音数据源"):
                await speech_media.video_urls("dy_123")
        client.assert_not_called()
        local.assert_not_called()

    async def test_paid_source_falls_back_to_the_anonymous_local_browser(self):
        local_url = "https://v26-web.douyinvod.com/abc/video/tos/cn/x/?mime_type=video_mp4"
        transport = httpx.MockTransport(
            lambda request: httpx.Response(402, json={"detail": {"message": "Insufficient balance"}}))
        client = httpx.AsyncClient(transport=transport)
        self.addAsyncCleanup(client.aclose)
        defaults = SimpleNamespace(tikhub_api_key="fixture", tikhub_base_url="https://deployment.example")
        with patch.object(speech_media, "settings", defaults, create=True), \
             patch.object(speech_media, "get_connection", AsyncMock(return_value=None)), \
             patch.object(speech_media, "local_media_urls", return_value=[local_url]) as local, \
             patch.object(speech_media.httpx, "AsyncClient", return_value=client):
            urls = await speech_media.video_urls("dy_123")
        self.assertEqual(urls, [local_url])
        local.assert_called_once_with("dy_123")

    async def test_paid_source_balance_is_reported_when_the_local_browser_also_fails(self):
        transport = httpx.MockTransport(
            lambda request: httpx.Response(402, json={"detail": {"message": "Insufficient balance"}}))
        client = httpx.AsyncClient(transport=transport)
        self.addAsyncCleanup(client.aclose)
        defaults = SimpleNamespace(tikhub_api_key="fixture", tikhub_base_url="https://deployment.example")
        with patch.object(speech_media, "settings", defaults, create=True), \
             patch.object(speech_media, "get_connection", AsyncMock(return_value=None)), \
             patch.object(speech_media, "local_media_urls", return_value=[]), \
             patch.object(speech_media.httpx, "AsyncClient", return_value=client):
            with self.assertRaisesRegex(ApiError, "余额不足"):
                await speech_media.video_urls("dy_123")
