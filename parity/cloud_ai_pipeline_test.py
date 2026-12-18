import json
import unittest
from contextlib import AsyncExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from app.core import assistant, knowledge, llm


class IntentTests(unittest.TestCase):
    def test_routes_common_workbench_requests(self):
        from app.core.assistant_intent import recognize_intent

        for question, expected in (
            ("你好！", "general"),
            ("保温杯任务进度到哪一步了？", "task_lookup"),
            ("查看已有稿件", "script_lookup"),
            ("查一下最近被否决的原因", "review_lookup"),
            ("请帮我给当前任务生成脚本", "write"),
            ("MCP 能调用哪些工具？", "mcp"),
            ("怎样按对标案例写开头？", "knowledge"),
        ):
            with self.subTest(question=question):
                self.assertEqual(recognize_intent(question), expected)
        self.assertEqual(recognize_intent("现在进度如何？", task_id="task-1"), "task_lookup")


class RetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def test_rerank_can_promote_a_candidate_outside_the_old_result_limit(self):
        def row(item_id, title, content, score):
            return dict(id=item_id, kind="rule", source_id=item_id, title=title, content=content,
                        metadata="{}", score=score, hybrid_score=score)

        rows = [
            row("generic", "日常拍摄", "拍摄前检查背景和收音。", 0.81),
            row("relevant", "分镜", "演示单手开盖时给瓶口一个特写。", 0.47),
        ]
        config = {"provider": "openai-compatible", "baseUrl": "http://fixture/v1", "embedModel": "fixture"}
        session = AsyncMock()
        session.execute.return_value.mappings = MagicMock()
        session.execute.return_value.mappings.return_value.all.return_value = rows
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = session
        with (
            patch.object(knowledge, "session_factory", factory),
            patch.object(knowledge, "_index_ready", AsyncMock(return_value=True)),
            patch.object(knowledge, "_embed_many", AsyncMock(return_value=[[1.0]])),
            patch.object(knowledge, "effective_llm_config", AsyncMock(return_value=config)),
            patch.object(knowledge.settings, "rag_top_k", 5),
            patch.object(knowledge.settings, "rag_top_n", 1),
        ):
            result = await knowledge.search_knowledge("单手开盖", limit=9, allowed_kinds=["rule"], include_counts=False)
        statement, params = session.execute.await_args.args
        self.assertIn("LIMIT :top_k", str(statement))
        self.assertEqual(params["top_k"], 5)
        self.assertEqual([item["id"] for item in result["results"]], ["relevant"])
        trace = result["retrieval"]
        self.assertEqual((trace["topK"], trace["topN"], trace["candidateCount"], trace["rerank"]), (5, 1, 2, True))
        self.assertEqual(trace["candidateIds"], ["generic", "relevant"])
        self.assertEqual([entry["id"] for entry in trace["reranked"]], ["relevant", "generic"])
        self.assertEqual(trace["selectedSources"], [{"id": "relevant", "kind": "rule", "sourceId": "relevant"}])

    def test_rerank_keeps_fusion_order_when_no_words_match(self):
        from app.core.knowledge_rerank import rerank_candidates

        rows = [
            {"id": "one", "title": "前景镜头", "content": "检查收音。", "hybridScore": 0.82},
            {"id": "two", "title": "设置灯光", "content": "统一色温。", "hybridScore": 0.63},
        ]
        self.assertEqual([row["id"] for row in rerank_candidates("单手开盖", rows)], ["one", "two"])


class AssistantToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.patches = await self.enterAsyncContext(AsyncExitStack())
        self.permissions = self.mock(assistant.rbac, "permissions_for",
                                     return_value=["assistant.read", "knowledge.read", "task.read", "task.write"])
        self.mock(assistant.rbac, "allowed", return_value=True)
        self.context = self.mock(assistant, "_workbench_context", return_value={
            "scripts": [], "tasks": [], "feedbackCounts": {},
        })
        self.search = self.mock(assistant, "search_knowledge", return_value={"results": [], "counts": {}})
        self.mock(assistant, "recent_rejections", return_value=[])
        self.mock(assistant, "skills_prompt", return_value="")
        self.mock(assistant, "mcp_prompt", return_value="")
        self.pending = self.mock(assistant, "_create_pending_action",
                                 return_value={"id": "verify-action", "label": "生成产品任务脚本"})
        self.write = self.mock(assistant, "_execute_write")
        factory = MagicMock()
        factory.return_value.__aenter__.return_value = AsyncMock()
        self.patches.enter_context(patch.object(assistant, "session_factory", factory))
        self.mock(llm, "effective_llm_config", return_value={
            "provider": "openai-compatible", "baseUrl": "http://fixture/v1", "chatModel": "fixture",
        })
        self.user = SimpleNamespace(id="verify-user")

    def mock(self, module, name, **kwargs):
        return self.patches.enter_context(patch.object(module, name, AsyncMock(**kwargs)))

    def model(self, handler):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        self.addAsyncCleanup(client.aclose)
        self.patches.enter_context(patch.object(llm, "_http", return_value=client))

    @staticmethod
    def response(content="", calls=None):
        message = {"role": "assistant", "content": content}
        if calls is not None:
            message["tool_calls"] = calls
        return httpx.Response(200, json={"choices": [{"message": message}]})

    @staticmethod
    def call(tool, arguments, call_id="call-verify"):
        return {"id": call_id, "type": "function",
                "function": {"name": tool, "arguments": json.dumps(arguments)}}

    async def test_native_function_receives_a_tool_role_result(self):
        def handler(request):
            payload = json.loads(request.content)
            if "tools" in payload:
                declared = [item["function"]["name"] for item in payload["tools"]]
                self.assertIn("get_task", declared)
                self.assertNotIn("get_script", declared)
                self.assertNotIn("call_mcp_tool", declared)
                return self.response(calls=[self.call("get_task", {"taskId": "verify-task"})])
            result = payload["messages"][-1]
            self.assertEqual(result["role"], "tool")
            self.assertEqual(result["tool_call_id"], "call-verify")
            self.assertIn("verify-task", result["content"])
            return self.response("已查到任务。")

        self.model(handler)
        read = self.mock(assistant, "_execute_read", return_value={"task": {"id": "verify-task"}})
        result = await assistant.ask(self.user, "查询任务进度")
        self.assertEqual(result["context"]["intent"], "task_lookup")
        self.assertEqual(result["context"]["tool"]["protocol"], "native")
        self.assertEqual(result["answer"], "已查到任务。")
        self.search.assert_not_awaited()
        read.assert_awaited_once_with(self.user, "get_task", {"taskId": "verify-task"})

    async def test_structured_text_fallback_can_only_request_confirmation(self):
        def handler(request):
            payload = json.loads(request.content)
            if "tools" in payload:
                return httpx.Response(400, json={"error": "tools unsupported"})
            return self.response('{"tool":"generate_task_scripts","arguments":{"taskId":"verify-task"}}')

        self.model(handler)
        result = await assistant.ask(self.user, "请帮我给当前任务生成脚本")
        self.assertEqual(result["context"]["tool"]["protocol"], "structured-text")
        self.assertEqual(result["pendingAction"]["id"], "verify-action")
        self.pending.assert_awaited_once()
        self.write.assert_not_awaited()

    async def test_multiple_function_calls_are_not_executed(self):
        self.model(lambda _: self.response(calls=[
            self.call("get_task", {"taskId": "first"}),
            self.call("generate_task_scripts", {"taskId": "second"}, "call-second"),
        ]))
        read = self.mock(assistant, "_execute_read")
        result = await assistant.ask(self.user, "查询任务并生成脚本")
        self.assertIn("一次", result["answer"])
        read.assert_not_awaited()
        self.pending.assert_not_awaited()
        self.write.assert_not_awaited()

    async def test_greeting_does_not_read_workbench_or_rag(self):
        def handler(request):
            self.assertNotIn("tools", json.loads(request.content))
            return self.response("你好！")

        self.model(handler)
        result = await assistant.ask(self.user, "你好！")
        self.assertEqual(result["context"]["intent"], "general")
        self.context.assert_not_awaited()
        self.search.assert_not_awaited()
