"""MCP deadlines include opening the transport and all handshake/tool operations."""
import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import httpx2

from app.core import mcp_client


class McpDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, operation, *, connect_delay=0, operation_delay=0, timeout=0.02):
        @asynccontextmanager
        async def transport(*args, **kwargs):
            await asyncio.sleep(connect_delay)
            yield object(), object()

        class Session:
            def __init__(self, *args):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def initialize(self):
                await asyncio.sleep(operation_delay)

            async def list_tools(self):
                await asyncio.sleep(operation_delay)
                return SimpleNamespace(tools=[SimpleNamespace(name="search", description="Find records", inputSchema={})])

            async def call_tool(self, *args):
                await asyncio.sleep(operation_delay)
                return SimpleNamespace(isError=False, content=[SimpleNamespace(type="text", text="found")])

        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
        with patch.object(mcp_client, "create_mcp_http_client", return_value=client), \
             patch.object(mcp_client, "streamable_http_client", transport), \
             patch.object(mcp_client, "ClientSession", Session):
            try:
                if operation == "list":
                    return await mcp_client.list_tools("http://mcp.test/mcp", timeout=timeout)
                return await mcp_client.call_tool("http://mcp.test/mcp", "", "search", {}, timeout=timeout)
            finally:
                self.assertTrue(client.is_closed, "MCP clients must close after success and timeout")

    async def test_deadline_applies_while_opening_the_transport(self):
        for operation in ("list", "call"):
            with self.subTest(operation=operation), self.assertRaises(TimeoutError):
                await self.invoke(operation, connect_delay=0.08)

    async def test_handshake_and_tool_share_one_deadline(self):
        for operation in ("list", "call"):
            with self.subTest(operation=operation), self.assertRaises(TimeoutError):
                await self.invoke(operation, operation_delay=0.06, timeout=0.1)

    async def test_successful_results_keep_the_public_format(self):
        self.assertEqual(await self.invoke("list", timeout=1),
                         [{"name": "search", "description": "Find records", "inputSchema": {}}])
        self.assertEqual(await self.invoke("call", timeout=1),
                         {"isError": False, "content": [{"type": "text", "text": "found"}]})


class McpSdkDeadlineTests(unittest.IsolatedAsyncioTestCase):
    async def invoke_sdk(self, operation, *, initialize_delay=0, operation_delay=0, delete_delay=0,
                         times_out=False):
        observed = []

        async def respond(request):
            if request.method == "DELETE":
                observed.append("DELETE")
                await asyncio.sleep(delete_delay)
                observed.append("DELETE complete")
                return httpx2.Response(204)
            if request.method == "GET":
                return httpx2.Response(405)
            payload = json.loads(request.content)
            observed.append(payload["method"])
            if payload["method"] == "initialize":
                await asyncio.sleep(initialize_delay)
                return httpx2.Response(200, headers={"Mcp-Session-Id": "deadline-test"}, json={
                    "jsonrpc": "2.0", "id": payload["id"], "result": {
                        "protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                        "serverInfo": {"name": "deadline-test", "version": "1"},
                    },
                })
            if "id" not in payload:
                return httpx2.Response(202)
            await asyncio.sleep(operation_delay)
            result = {"tools": [{"name": "search", "description": "Find records", "inputSchema": {"type": "object"}}]}
            if payload["method"] == "tools/call":
                result = {"content": [{"type": "text", "text": "found"}], "isError": False}
            return httpx2.Response(200, json={"jsonrpc": "2.0", "id": payload["id"], "result": result})

        client = httpx2.AsyncClient(transport=httpx2.MockTransport(respond))
        previous_tasks = set(asyncio.all_tasks())
        with patch.object(mcp_client, "create_mcp_http_client", return_value=client):
            async def run():
                if operation == "list":
                    return await mcp_client.list_tools("http://mcp.test/mcp", timeout=0.05)
                return await mcp_client.call_tool("http://mcp.test/mcp", "", "search", {}, timeout=0.05)

            if times_out:
                with self.assertRaises(TimeoutError):
                    await run()
                self.assertNotIn("DELETE complete", observed, "Expired operations must cancel slow SDK cleanup")
                result = None
            else:
                result = await run()
                self.assertIn("DELETE complete", observed)
        self.assertTrue(client.is_closed)
        self.assertEqual(set(asyncio.all_tasks()) - previous_tasks, set(), "SDK request tasks must not leak")
        return result

    async def test_timeout_cancels_slow_sdk_cleanup(self):
        for operation in ("list", "call"):
            with self.subTest(operation=operation):
                await self.invoke_sdk(operation, operation_delay=2, delete_delay=0.2, times_out=True)

    async def test_sdk_cleanup_has_a_deadline_after_a_successful_operation(self):
        for operation in ("list", "call"):
            with self.subTest(operation=operation):
                await self.invoke_sdk(operation, delete_delay=0.2, times_out=True)

    async def test_initialization_timeout_closes_real_sdk_tasks(self):
        for operation in ("list", "call"):
            with self.subTest(operation=operation):
                await self.invoke_sdk(operation, initialize_delay=0.2, times_out=True)

    async def test_real_sdk_results_keep_the_public_format(self):
        self.assertEqual(await self.invoke_sdk("list"),
                         [{"name": "search", "description": "Find records", "inputSchema": {"type": "object"}}])
        self.assertEqual(await self.invoke_sdk("call"),
                         {"isError": False, "content": [{"type": "text", "text": "found"}]})
