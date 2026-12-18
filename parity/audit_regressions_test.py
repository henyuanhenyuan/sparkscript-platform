"""Regression tests for bugs, security issues, and concurrency fixes found in the full audit."""
import asyncio
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/api"))
sys.path.insert(0, str(ROOT / "services/sources"))

from app.core import buyin_lease, integrations, mcp_client
from app.core.errors import ApiError
from app.core.research.evidence import expand_benchmark_queries, refresh_query
from app.core.research.script_candidates import _candidate_title, _points_with_quotes
from app.core.research.similarity import _cos
from app.core.scripts.rewrite import _normalize as normalize_rewrite


class AuditRegressions(unittest.IsolatedAsyncioTestCase):
    async def test_buyin_lease_cancellation_does_not_deadlock_subsequent_waiters(self):
        holder_acquired = asyncio.Event()
        release_holder = asyncio.Event()

        async def holder():
            async with buyin_lease.lease():
                holder_acquired.set()
                await release_holder.wait()

        async def cancelled_waiter():
            async with buyin_lease.lease():
                pass

        t1 = asyncio.create_task(holder())
        await holder_acquired.wait()
        t2 = asyncio.create_task(cancelled_waiter())
        await asyncio.sleep(0.05)
        t2.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await t2
        release_holder.set()
        await t1

        # Subsequent acquisition must succeed promptly instead of hanging forever.
        await asyncio.wait_for(self._acquire_once(), timeout=2.0)

    async def _acquire_once(self):
        async with buyin_lease.lease():
            return True

    def test_mcp_safe_url_blocks_alibaba_metadata_cgnat_ip(self):
        with patch.object(mcp_client.settings, "mcp_allow_private", False):
            with self.assertRaises(ApiError):
                mcp_client.safe_url("http://100.100.100.200/latest/meta-data/")
            with self.assertRaises(ApiError):
                mcp_client.safe_url("http://169.254.169.254/latest/meta-data/")

    def test_integrations_validate_url_blocks_dns_resolving_to_metadata(self):
        fake_addr = [(2, 1, 6, "", ("169.254.169.254", 80))]
        with patch("socket.getaddrinfo", return_value=fake_addr):
            with self.assertRaises(ApiError):
                integrations.validate_url("http://rebind.example.test/v1")

    def test_candidate_title_reads_materials_product_key(self):
        title = _candidate_title({"product": "木柯诗水光蛋", "creator": "小美", "category": "彩妆"}, 1)
        self.assertTrue(title.startswith("木柯诗水光蛋 · 小美"))

    def test_points_with_quotes_handles_none_points(self):
        with self.assertRaises(ApiError):
            _points_with_quotes({"points": None})

    def test_expanded_benchmark_queries_survive_refresh_query(self):
        task = {
            "category": "彩妆",
            "productName": "木柯诗水光蛋",
            "points": [{"label": "水光肌"}],
            "searchQueries": ["水光肌 彩妆"],
            "benchmarkTriedQueries": ["水光肌 彩妆"],
        }
        added = expand_benchmark_queries(task)
        self.assertIn("木柯诗水光蛋", added)
        refresh_query(task)
        self.assertIn("木柯诗水光蛋", task["searchQueries"])

    def test_similarity_cos_handles_zero_norm(self):
        self.assertEqual(_cos([0.0, 0.0], [1.0, 2.0]), 0.0)

    def test_rewrite_normalize_preserves_metadata_and_rejects_dropped_locked_segment(self):
        original = [
            {"id": "s1", "label": "开头", "mode": "口播", "speech": "原开头", "visual": "特写", "sourceFrameUrl": "/api/research/t1/speech/v1/frames/1"},
            {"id": "s2", "label": "主体", "mode": "口播", "speech": "原主体", "visual": "展示"},
        ]
        locks = [{"segmentId": "s1"}]
        # Dropping locked segment s1 must fail
        with self.assertRaises(ApiError):
            normalize_rewrite({"segments": [{"id": "s2", "speech": "新主体", "visual": "新展示"}]}, original, locks)
        # Keeping both must preserve s1 text and sourceFrameUrl metadata
        normalized = normalize_rewrite(
            {
                "segments": [
                    {"id": "s1", "speech": "被擅改开头", "visual": "被擅改画面"},
                    {"id": "s2", "speech": "新主体", "visual": "新展示"},
                ]
            },
            original,
            locks,
        )
        self.assertEqual(normalized[0]["speech"], "原开头")
        self.assertEqual(normalized[0]["visual"], "特写")
        self.assertEqual(normalized[0]["sourceFrameUrl"], "/api/research/t1/speech/v1/frames/1")

    async def test_buyin_setup_confirm_awaits_async_find_promotion(self):
        from app.api import buyin_setup as routes

        find_mock = AsyncMock(return_value="3768104000000000001")
        req = SimpleNamespace(url=SimpleNamespace(scheme="http", netloc="localhost:8000"), headers={"origin": "http://localhost:8000"})
        user = SimpleNamespace(id="u1", session_id="s1")
        run_id = "a" * 32
        body = routes.Existing(taskId="t1", runId=run_id)
        with patch.object(routes, "check_origin", lambda _: None), \
                patch.object(routes, "require_remote_https", lambda _: None), \
                patch.object(routes.buyin_setup, "task_sku", AsyncMock(return_value="3768104")), \
                patch.object(routes.buyin_product_entry, "find_promotion", find_mock), \
                patch.object(routes.buyin_setup, "operation", return_value={"status": "ready", "taskId": "t1", "runId": run_id}) as op_mock:
            result = await routes.confirm(body, req, user)
        self.assertEqual(result["status"], "ready")
        find_mock.assert_awaited_once_with("t1", "3768104", resolve=True)
        # Ensure promotion_id passed into operation is the resolved string, NOT a coroutine object
        self.assertEqual(op_mock.call_args.kwargs["promotion_id"], "3768104000000000001")

    def test_selected_candidate_benchmarks_preserves_accepted_ids_order(self):
        from app.core.research.script_candidates import selected_candidate_benchmarks

        ids = ["b-alpha", "b-beta", "b-gamma", "b-delta", "b-epsilon"]
        task = {
            "acceptedIds": ids,
            "benchmarks": [
                {"id": bid, "title": f"视频 {bid}", "url": f"https://www.douyin.com/video/{7000 + i}", "openingText": "开", "closingText": "结"}
                for i, bid in enumerate(reversed(ids))
            ],
        }
        chosen = selected_candidate_benchmarks(task)
        self.assertEqual([row["id"] for row in chosen], ids)

    async def test_speech_media_handles_null_data_and_missing_api_key_fallback(self):
        import httpx
        from app.core import speech_media

        local_url = "https://v26-web.douyinvod.com/abc/video/tos/cn/x/?mime_type=video_mp4"
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json={"data": None}))
        client = httpx.AsyncClient(transport=transport)
        self.addAsyncCleanup(client.aclose)
        defaults = SimpleNamespace(tikhub_api_key="k", tikhub_base_url="https://tikhub.test")
        with patch.object(speech_media, "settings", defaults), \
                patch.object(speech_media, "get_connection", AsyncMock(return_value=None)), \
                patch.object(speech_media, "local_media_urls", return_value=[local_url]) as local, \
                patch.object(speech_media.httpx, "AsyncClient", return_value=client):
            urls = await speech_media.video_urls("dy_12345")
        self.assertEqual(urls, [local_url])
        local.assert_called_once_with("dy_12345")

        empty_defaults = SimpleNamespace(tikhub_api_key="", tikhub_base_url="https://tikhub.test")
        with patch.object(speech_media, "settings", empty_defaults), \
                patch.object(speech_media, "get_connection", AsyncMock(return_value=None)), \
                patch.object(speech_media, "local_media_urls", return_value=[local_url]) as local2:
            urls2 = await speech_media.video_urls("dy_12345")
        self.assertEqual(urls2, [local_url])
        local2.assert_called_once_with("dy_12345")

    def test_batch_accepts_blank_product_url(self):
        from app.api.research import Batch

        batch = Batch.model_validate({
            "sourceUrl": "https://www.douyin.com/search/test",
            "productUrl": "   ",
            "rows": [{"url": "https://www.douyin.com/video/123", "title": "t", "platform": "抖音"}],
        })
        self.assertIsNone(batch.productUrl)

    async def test_update_video_transcript_syncs_all_video_lists(self):
        from app.api import research as research_api

        task = {
            "id": "t1",
            "revision": 2,
            "settlement": [{"id": "v1", "transcript": "旧"}],
            "buyin": [{"id": "v1", "transcript": "旧"}],
            "settlementAnalysis": {"videos": [{"id": "v1", "transcript": "旧"}]},
            "points": [{"label": "旧卖点"}],
            "benchmarkSearchQueries": ["旧词"],
        }
        user = SimpleNamespace(id="u1", name="测试员")
        req = SimpleNamespace(url=SimpleNamespace(scheme="http", netloc="localhost:8000"), headers={"origin": "http://localhost:8000"})
        saved_holder = {}

        async def fake_save(payload):
            saved_holder["task"] = payload
            return payload

        with patch.object(research_api, "check_origin", lambda _: None), \
                patch.object(research_api, "body", AsyncMock(return_value=research_api.TranscriptUpdate(revision=2, transcript="新的口播原文"))), \
                patch.object(research_api.store, "read", AsyncMock(return_value=task)), \
                patch.object(research_api.store, "save", side_effect=fake_save):
            await research_api.update_video_transcript("t1", "v1", req, user)
        saved = saved_holder["task"]
        self.assertEqual(saved["settlement"][0]["transcript"], "新的口播原文")
        self.assertEqual(saved["buyin"][0]["transcript"], "新的口播原文")
        self.assertEqual(saved["settlementAnalysis"]["videos"][0]["transcript"], "新的口播原文")
        self.assertEqual(saved["points"], [])
        self.assertNotIn("benchmarkSearchQueries", saved)

    async def test_buyin_setup_resume_retries_after_409(self):
        from app.core import buyin_setup_resume

        user = SimpleNamespace(id="u1", session_id="s1")
        calls = {"start": 0, "retry": 0}

        async def fake_start(*args, **kwargs):
            calls["start"] += 1
            if calls["start"] == 1:
                raise ApiError(409, "任务已更新")
            return {"id": "run_ok"}

        def fake_retry(*args, **kwargs):
            calls["retry"] += 1

        with patch.object(buyin_setup_resume.buyin_setup_store, "observe_confirmation", return_value="ready"), \
                patch.object(buyin_setup_resume.buyin_setup_store, "retry_confirmation", side_effect=fake_retry), \
                patch.object(buyin_setup_resume.research_store, "read", AsyncMock(return_value={"id": "t1", "revision": 3})), \
                patch.object(buyin_setup_resume.buyin_remote, "requested_ranking", return_value="gmv"), \
                patch.object(buyin_setup_resume.research_runs, "has_permissions", AsyncMock(return_value=True)), \
                patch.object(buyin_setup_resume.research_runs, "start", side_effect=fake_start), \
                patch.object(buyin_setup_resume.asyncio, "sleep", AsyncMock()):
            await buyin_setup_resume._watch(Path("."), "a" * 32, "t1", user)
        self.assertEqual(calls["retry"], 1)
        self.assertEqual(calls["start"], 2)

    def test_stages_handles_none_script_results(self):
        from app.core.research.stages import ResearchProgress

        progress = ResearchProgress.from_task({
            "discovery": {"total": 20, "enough": True},
            "buyin": [{"id": f"v{i}", "transcript": "口播"} for i in range(10)],
            "points": [{"label": "p1"}, {"label": "p2"}, {"label": "p3"}],
            "query": "关键词",
            "benchmarks": [{"id": "b1", "openingText": "开", "closingText": "结"}],
            "acceptedIds": ["b1"],
            "reviewed": True,
            "scriptId": None,
            "scriptResults": None,
        })
        self.assertTrue(progress.reviewed)
        self.assertFalse(progress.generated)

    def test_money_bounds_propagates_upper_unit_and_handles_unscaled_lower(self):
        from decimal import Decimal
        from app.core.research.rankings import money_bounds

        self.assertEqual(money_bounds("1-2.5w"), (Decimal("10000"), Decimal("25000.0"), False))
        self.assertEqual(money_bounds("0.125-0.25万"), (Decimal("1250.000"), Decimal("2500.00"), False))
        self.assertEqual(money_bounds("7500-1w"), (Decimal("7500"), Decimal("10000"), False))

    def test_gmv_amount_and_report_date_handle_excel_scientific_and_unpadded_formats(self):
        from app.core.research.gmv import amount, report_date

        self.assertEqual(amount(5e-05, "亿元"), ("5000.00", "亿元"))
        self.assertEqual(report_date("2026/4/5"), "2026-04-05")
        self.assertEqual(report_date("2026.04.05"), "2026-04-05")
        self.assertEqual(report_date("2026-04-05 00:00:00"), "2026-04-05")

    def test_csv_import_handles_float_ranks_blank_optional_cols_and_whitespace_rows(self):
        from app.core.research.imports import read_table

        rows = read_table([
            ["视频链接", "视频标题", "成交金额(元)", "成交金额排名", "统计开始日期", "统计截止日期", "统计期间", "官方快照ID"],
            ["   ", "  ", None, None, None, None, None, None],
            ["https://www.douyin.com/video/7701268314216044401", 618, 123.45, 1.0, "2026/3/1", "2026/3/30", "", ""],
        ])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "618")
        self.assertEqual(rows[0]["sourceRank"], 1)
        self.assertNotIn("periodLabel", rows[0])
        self.assertNotIn("sourceSnapshotId", rows[0])

    def test_extract_json_and_strip_think_handle_qwen_reasoning_blocks(self):
        from app.core.ai_drafts import _extract_json
        from app.core.assistant import _parse_tool_call

        raw = '<think>比如先考虑 {"bad": true}\n```json\n{"wrong": 1}\n```\n</think>\n```json\n{"segments": [{"label": "开头"}]}\n```'
        self.assertEqual(_extract_json(raw), {"segments": [{"label": "开头"}]})
        tool_raw = '<think>决定查脚本</think>\n{"tool": "list_scripts", "arguments": {}}'
        self.assertEqual(_parse_tool_call(tool_raw)["tool"], "list_scripts")

    def test_openai_and_ollama_root_url_normalization(self):
        from app.core.model_settings import _ollama_root, _openai_root

        self.assertEqual(_openai_root("https://api.openai.com/v1/"), "https://api.openai.com/v1")
        self.assertEqual(_openai_root("https://ark.cn-beijing.volces.com/api/v3"), "https://ark.cn-beijing.volces.com/api/v3")
        self.assertEqual(_openai_root("https://generativelanguage.googleapis.com/v1beta/openai"), "https://generativelanguage.googleapis.com/v1beta/openai")
        self.assertEqual(_openai_root("http://127.0.0.1:11434"), "http://127.0.0.1:11434/v1")
        self.assertEqual(_ollama_root("http://127.0.0.1:11434/v1/"), "http://127.0.0.1:11434")

    def test_script_candidates_micro_instruction_includes_kb_refs_and_closing_lines(self):
        from app.core.research.script_candidates import _micro_instruction, _reference_for_segment

        materials = {
            "points": [{"label": "自然提亮", "quotes": ["涂完立刻亮"]}],
            "_writingPromptReferences": [{"类型": "记忆", "标题": "避坑规范", "内容": "不要夸大功效"}],
            "_referenceLines": [
                {"section": "脚本", "speech": "开头第一句", "direction": "近景"},
                {"section": "脚本", "speech": "中间卖点句", "direction": "特写"},
                {"section": "脚本", "speech": "结尾收口句", "direction": "展示"},
            ],
        }
        closing_spec = {"role": "closing", "pointIndex": None, "position": 4}
        closing_refs = _reference_for_segment(materials, closing_spec)
        self.assertEqual(closing_refs[-1]["speech"], "结尾收口句")
        prompt = _micro_instruction(materials, closing_spec, "收口")
        self.assertIn("不要夸大功效", prompt)

    def test_benchmark_candidates_video_key_matches_iesdouyin_and_modal_id(self):
        import benchmark_candidates

        self.assertEqual(
            benchmark_candidates.video_key("https://www.iesdouyin.com/share/video/7701268314216044401/"),
            "dy_7701268314216044401",
        )
        self.assertEqual(
            benchmark_candidates.video_key("https://www.douyin.com/discover?modal_id=7701268314216044401"),
            "dy_7701268314216044401",
        )

    def test_collection_patch_allows_partial_archive_update(self):
        from app.api.collections import CollectionPatch

        patch_obj = CollectionPatch.model_validate({"status": "archived", "expectedRevision": 2})
        self.assertEqual(patch_obj.status, "archived")
        self.assertIsNone(patch_obj.kind)


if __name__ == "__main__":
    unittest.main()
