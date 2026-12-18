import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI

from app.api import research
from app.core.research import sources as sources
from app.core.auth import CurrentUser
from app.core.errors import ApiError


class BuyinStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_window_defaults_to_the_settlement_board(self):
        task = {"productUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"}
        from app.core import buyin_setup_store
        with patch.object(sources.settings, "buyin_browser_mode", "existing"), \
                patch.object(sources, "get_connection", AsyncMock(return_value=None)), \
                patch.object(buyin_setup_store, "get", return_value={}):
            status = await sources.buyin_status(task)
        self.assertEqual((status["rankingMetric"], status["ready"]), ("settlement", False))
        self.assertIn("结算金额榜", status["reason"])
        self.assertNotIn("成交金额（GMV）", status["reason"])

    async def test_saved_login_is_reused_for_another_task_without_rescanning(self):
        from app.core import buyin_setup_store
        task = {"id": "task-b",
                "productUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=999999"}
        with patch.object(sources.settings, "buyin_browser_mode", "existing"), \
                patch.object(sources, "get_connection", AsyncMock(return_value=None)), \
                patch.object(buyin_setup_store, "directory", return_value=Path(".")), \
                patch.object(buyin_setup_store, "get", return_value={
                    "bridgeMode": "native", "taskId": "task-a", "sku": "123", "status": "ready"}), \
                patch.object(buyin_setup_store, "login_file", return_value=Path("session.json")):
            status = await sources.buyin_status(task, actor="operator")
        self.assertTrue(status["authenticated"])
        self.assertTrue(status["savedLoginAvailable"])
        self.assertIn("无需重新扫码", status["reason"])

    async def test_independent_connector_and_disabled_connector_do_not_probe_another_service(self):
        connection={"enabled":True,"baseUrl":"https://private.example/api","apiKey":"test-only"}
        with patch.object(sources,"get_connection",AsyncMock(return_value=connection)), patch.object(sources,"browser_status",AsyncMock()) as probe:
            status=await sources.buyin_status()
            self.assertEqual((status["mode"],status["ready"]),("http",True))
            self.assertEqual(set(status),{"mode","ready","reason"})
            connection["enabled"]=False
            self.assertEqual((await sources.buyin_status())["mode"],"disabled")
            probe.assert_not_awaited()

    async def test_only_trusted_bridge_is_asked_and_errors_never_expose_payloads(self):
        flags=dict.fromkeys(("ready","hasBrowser","hasSession","hasTemplate"),True)
        calls=[]
        def reply(request):
            calls.append(request)
            return httpx.Response(200,json={**flags,"location":"/do/not/return","secret":"do-not-return"})
        client=httpx.AsyncClient
        service="http://127.0.0.1:8090"
        with patch.object(sources.settings,"research_bridge_token","test-only"), patch.object(sources.settings,"research_source_url",service), \
                patch.object(sources,"get_connection", AsyncMock(return_value=None)), \
                patch.object(httpx,"AsyncClient",side_effect=lambda **kw:client(transport=httpx.MockTransport(reply),**kw)):
            self.assertEqual((await sources.browser_status("https://unregistered.test"))["mode"],"unavailable")
            self.assertFalse(calls)
            status=await sources.buyin_status()
            self.assertEqual(status["mode"],"browser")
            self.assertNotIn("do-not-return",str(status))
            self.assertEqual(calls[-1].url.path,"/capabilities/buyin")
            self.assertEqual(calls[-1].headers["authorization"],"Bearer test-only")
            flags.update(ready=False,hasSession=False)
            self.assertEqual((await sources.buyin_status())["mode"],"unconfigured")
            task=research.store.new_task("https://example.test/product","","",2,4)
            with self.assertRaises(ApiError):
                await sources.collect(task,"buyin")
            self.assertTrue(all(call.method=="GET" for call in calls))

    async def test_http_status_requires_task_read_and_returns_only_capability(self):
        app=FastAPI()
        app.include_router(research.router,prefix="/api")
        from fastapi.responses import JSONResponse
        @app.exception_handler(ApiError)
        async def problem(_,error):
            return JSONResponse({"error":error.message},status_code=error.status)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://research.test") as client:
            path="/api/research/task_a/buyin-source"
            with patch.object(research.auth,"current_user",AsyncMock(return_value=None)):
                self.assertEqual((await client.get(path)).status_code,401)
            app.dependency_overrides[research.reader.dependency]=lambda:CurrentUser("1","employee@example.test","职员",["employee"])
            state={"mode":"unconfigured","ready":False,"reason":"请先完成官方授权。"}
            product = {"productUrl": "https://v.douyin.com/abc/", "resolvedProductUrl": "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"}
            with patch.object(research.store,"task_product",AsyncMock(return_value=product)) as verify, patch.object(sources,"buyin_status",AsyncMock(return_value=state)) as checked:
                response=await client.get(path)
                self.assertEqual(response.json(),{**state,"productId":"123"})
                verify.assert_awaited_once_with("task_a")
                checked.assert_awaited_once_with(product)
            with patch.object(research.store,"task_product",AsyncMock(side_effect=ApiError(404,"找不到研究任务"))), patch.object(sources,"buyin_status",AsyncMock()) as probe:
                self.assertEqual((await client.get(path)).status_code,404)
                probe.assert_not_awaited()

    async def test_fixed_report_readiness_is_scoped_and_login_alone_does_not_enable_collection(self):
        product = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"
        fixed = True
        def reply(request):
            matched = fixed and request.url.params.get("productId") == "123"
            return httpx.Response(200,json={"ready": matched, "hasSession":True, "hasBrowser":True, "hasTemplate":False,
                                           "hasProductBinding":fixed,"productMatches":matched})
        client = httpx.AsyncClient
        with patch.object(httpx,"AsyncClient",side_effect=lambda **kw:client(transport=httpx.MockTransport(reply),**kw)):
            async def status(url):
                return await sources.browser_status("http://127.0.0.1:8090",{"productUrl":url})
            self.assertTrue((await status(product))["ready"])
            other = await status(product+"4")
            self.assertEqual((other["ready"],other["authenticated"],other["bindingScope"]),(False,True,"otherProduct"))
            fixed = False
            login = await status(product)
            self.assertEqual((login["ready"],login["authenticated"],login["bindingScope"]),(False,True,"none"))
            self.assertNotIn("扫码",login["reason"])
        def template(_):
            return httpx.Response(200,json={"ready":True,"hasSession":True,"hasBrowser":True,"hasTemplate":True,
                                            "needsProductId":True,"hasProductBinding":False,"productMatches":False})
        with patch.object(httpx,"AsyncClient",side_effect=lambda **kw:client(transport=httpx.MockTransport(template),**kw)):
            self.assertFalse((await status("https://v.douyin.com/short/"))["ready"])
            self.assertTrue((await status(product))["ready"])