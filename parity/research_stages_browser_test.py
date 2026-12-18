"""Exercise the research-stage controls in the built UI with offline API responses."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

from dashboard_loading_test import ResearchBrowserCase, research_task


BASE = "**/api/research/fixture"
PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=65001"


def run_record(action, run_id):
    return {"id": run_id, "taskId": "fixture", "action": action, "status": "queued"}


async def complete(route, task, message, **progress):
    data = {"revision": task["revision"], "message": message, **progress}
    await route.fulfill(content_type="text/event-stream",
                        body=f"id: 1\nevent: completed\ndata: {json.dumps(data)}\n\n")


def evidence():
    ranked = [{"id": f"rank-{i}", "url": f"https://www.douyin.com/video/{73000000000000000 + i}",
               "title": f"百应作品 {i}", "platform": "抖音", "gmvRank": i, "gmvCents": 10000,
               "transcript": "轻薄。快干。好收纳。"} for i in range(1, 11)]
    points = [{"label": value, "evidence": [{"field": "transcript", "quote": f"{value}。", "videoId": "rank-1"}]}
              for value in ("轻薄", "快干", "好收纳")]
    return ranked, points


class ResearchStagesBrowserTests(ResearchBrowserCase):
    permissions = ["task.read", "task.write", "task.judge", "script.read", "script.create"]

    async def serve_task(self, task):
        await self.page.route(BASE + "?view=compact", lambda r: r.fulfill(json=task))
        await self.page.route(BASE + "/runs/active", lambda r: r.fulfill(json={"run": None}))

    async def test_speech_slice_opens_retries_plays_and_stops(self):
        ffmpeg = os.getenv("MEDIA_FFMPEG") or shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("requires FFmpeg for the local playback fixture")
        directory = Path(self.enterContext(TemporaryDirectory(prefix="workbench-speech-")))
        clip = directory / "slice.webm"
        frame = directory / "frame.png"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x120:rate=12",
                        "-f", "lavfi", "-i", "sine=frequency=440", "-t", "2", "-c:v", "libvpx",
                        "-deadline", "realtime", "-c:a", "libopus", str(clip)], check=True, timeout=20)
        subprocess.run([ffmpeg, "-v", "error", "-i", str(clip), "-frames:v", "1", str(frame)],
                       check=True, timeout=20)
        ranked, points = evidence()
        candidate = {"id": "clip", "title": "切片测试", "platform": "抖音",
                     "url": "https://www.douyin.com/video/73900000000000001", "transcript": "样本原声",
                     "speech": {"status": "ready", "slices": [{"index": 1, "text": "样本原声",
                         "startMs": 400, "endMs": 1300, "hasFrame": True}]}}
        await self.serve_task(research_task(step="benchmarks", buyin=ranked, points=points, benchmarks=[candidate]))
        await self.page.route(BASE + "/speech/clip/frames/1", lambda route: route.fulfill(path=frame))
        attempts = 0

        async def serve_clip(route):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                await route.fulfill(status=503, body="Fixture unavailable")
            else:
                await route.fulfill(path=clip, content_type="video/webm")

        await self.page.route(BASE + "/speech/clip/video", serve_clip)
        await self.page.goto(self.origin + "/research/fixture?stage=benchmarks")
        await self.page.get_by_text("口播与逐句切片 · 1 句", exact=True).click()
        image = self.page.get_by_alt_text("第 1 句视频截图", exact=True)
        await image.wait_for()
        await self.page.wait_for_function("document.querySelector('.speech-line img')?.naturalWidth === 160")
        await self.page.get_by_role("button", name="播放本句", exact=True).click()
        await self.page.get_by_text("这句暂时无法播放。", exact=True).wait_for()
        await self.page.get_by_role("button", name="重试", exact=True).click()
        await self.page.wait_for_function("""() => {
            const video = document.querySelector('.slice-player');
            return video?.paused && !video.error && video.currentTime >= 1.27 && video.currentTime < 1.7;
        }""")
        await self.page.get_by_role("button", name="收起播放", exact=True).click()
        await self.page.locator(".slice-player").wait_for(state="detached")
        self.assertEqual(attempts, 2)
        self.assertEqual(self.errors, [])

    async def test_authorization_controls_retry_cancel_and_resume_for_the_same_product(self):
        self.roles = ["root"]
        self.permissions = [*self.permissions, "user.manage"]
        task = research_task(step="buyin", productUrl=PRODUCT)
        setup = {"status": "idle", "runId": None, "taskId": task["id"], "desktopAvailable": True,
                 "configured": False, "message": "等待授权"}
        commands = []
        launches = []
        await self.serve_task(task)

        async def command(route):
            name = urlsplit(route.request.url).path.rsplit("/", 1)[-1]
            commands.append((name, route.request.post_data_json))
            if name == "start":
                setup.update(status="waiting", runId="setup", productId="65001", canOpenProduct=True,
                             promotionPageUrl="https://buyin.jinritemai.com/dashboard/promotion?id=65001")
            elif name == "cancel":
                setup.update(status="cancelled")
            elif name == "open-product":
                setup.update(pageIssue="network", canRetryPage=True)
            elif name == "retry":
                setup.update(pageIssue=None)
            elif name == "confirm":
                setup.update(status="ready", reportBound=True, loginVerified=True, savedLoginAvailable=True)
            await route.fulfill(json=setup)

        async def start(route):
            launches.append(route.request.post_data_json)
            await route.fulfill(status=202, json={"run": run_record("continue", "authorized")})

        await self.page.route(BASE + "/buyin-source*", lambda r: r.fulfill(json={
            "ready": setup["status"] == "ready", "mode": "browser", "productId": "65001", "bindingScope": "product",
            "reason": "固定授权来源"}))
        await self.page.route("**/api/buyin/setup?*", lambda r: r.fulfill(json=setup))
        await self.page.route("**/api/buyin/setup/*", command)
        await self.page.route(BASE + "/runs", start)
        await self.page.route(BASE + "/runs/authorized/events", lambda r: complete(r, task, "已从授权恢复后继续。"))
        await self.page.goto(self.origin + "/research/fixture?stage=buyin")

        open_buyin = self.page.get_by_role("button", name="打开百应并保存登录")
        await open_buyin.click()
        await self.page.get_by_role("button", name="取消绑定").click()
        await open_buyin.click()
        await self.page.get_by_role("button", name="在原百应窗口打开本商品").click()
        await self.page.get_by_role("button", name="在原窗口重试百应页面").click()
        await self.page.get_by_role("button", name="核对原窗口中的商品榜单").click()
        await self.page.get_by_text("本商品榜单已核对", exact=True).wait_for()
        await self.page.get_by_role("region", name="实时运行状态").get_by_role("status").get_by_text(
            "已从授权恢复后继续。", exact=True).wait_for()
        self.assertEqual(commands, [(name, {"taskId": task["id"], **({} if name == "start" else {"runId": "setup"})})
                                    for name in ("start", "cancel", "start", "open-product", "retry", "confirm")])
        self.assertEqual(launches, [{"action": "continue", "revision": 1}])
        self.assertEqual(self.errors, [])

    async def test_buyin_metric_switch_collection_file_import_and_analysis(self):
        task = research_task(step="buyin", productUrl=PRODUCT)
        ranked, points = evidence()
        starts = []
        uploads = []
        await self.serve_task(task)

        async def source(route):
            selected = parse_qs(urlsplit(route.request.url).query).get("rankingMetric", [None])[0]
            await route.fulfill(json={"ready": selected != "gmv", "mode": "http", "productId": "65001",
                                      "reason": "本机固定榜单状态", "rankingMetric": selected})

        async def start(route):
            payload = route.request.post_data_json
            starts.append(payload)
            await route.fulfill(status=202, json={"run": run_record(payload["action"], payload["action"])})

        async def upload(route):
            uploads.append(route.request.post_data_buffer)
            task.update(revision=2, buyin=ranked, step="analysis")
            await route.fulfill(json={**task, "continuedRun": run_record("continue", "imported")})

        async def analyzed(route):
            task.update(revision=3, step="benchmarks", points=points, query="轻薄 服饰")
            await complete(route, task, "卖点已经保存。")

        await self.page.route(BASE + "/buyin-source", source)
        await self.page.route(BASE + "/buyin-source?*", source)
        await self.page.route(BASE + "/runs", start)
        await self.page.route(BASE + "/runs/buyin/events", lambda r: complete(r, task, "本榜读取结束。"))
        await self.page.route(BASE + "/import/buyin/file", upload)
        await self.page.route(BASE + "/runs/imported/events", lambda r: complete(r, task, "导入后等待口播分析。"))
        await self.page.route(BASE + "/runs/analyze/events", analyzed)
        await self.page.route(BASE + "/runs/buyin_speech/events", lambda r: complete(r, task, "榜单切片已保存。"))
        await self.page.goto(self.origin + "/research/fixture?stage=buyin")

        ranks = self.page.get_by_role("region", name="百应逐视频排名")
        gmv = ranks.get_by_role("button", name="精确成交 GMV 榜 · 0/10", exact=True)
        await gmv.click()
        await ranks.get_by_text("当前来源待补。", exact=False).wait_for()
        self.assertTrue(await ranks.get_by_role("button", name="读取本榜").is_disabled())
        await ranks.get_by_role("button", name="结算金额榜 · 0/10", exact=True).click()
        await ranks.get_by_role("button", name="读取本榜").click()
        progress = self.page.get_by_role("region", name="实时运行状态").get_by_role("status")
        await progress.get_by_text("本榜读取结束。", exact=True).wait_for()

        await gmv.click()
        await ranks.get_by_role("button", name=re.compile("导入.*成交 GMV")).click()
        await ranks.get_by_label("官方成交报告链接").fill("https://compass.jinritemai.com/talent?productId=65001")
        await ranks.get_by_label("官方导出报告", exact=True).set_input_files(
            {"name": "gmv.csv", "mimeType": "text/csv", "buffer": b"video,gmv\nrank-1,100\n"})
        await ranks.get_by_text("已核对本报告覆盖当前商品全部短视频的成交金额排名").click()
        await ranks.get_by_role("button", name="提交数据").click()
        await self.page.get_by_role("heading", name="视频卖点提炼与原文对照", exact=True).wait_for()
        nav = self.page.get_by_role("navigation", name="研究环节")
        await nav.get_by_role("link", name="巨量百应商品视频 GMV 前十", exact=False).click()
        await self.page.get_by_role("button", name="提取视频原文及逐句切片").click()
        await progress.get_by_text("榜单切片已保存。", exact=True).wait_for()
        await nav.get_by_role("link", name="视频卖点提炼与原文对照", exact=False).click()
        await self.page.get_by_role("button", name="提取口播并分析卖点").click()
        await self.page.get_by_role("heading", name="全网同品类卖点对标", exact=True).wait_for()
        await nav.get_by_role("link", name="视频卖点提炼与原文对照", exact=False).click()
        self.assertTrue(await self.page.get_by_role("link", name="百应作品 1").first.is_visible())
        self.assertEqual(starts, [{"action": "buyin", "rankingMetric": "settlement", "revision": 1},
                                  {"action": "buyin_speech", "revision": 2},
                                  {"action": "analyze", "revision": 2}])
        self.assertEqual(len(uploads), 1)
        self.assertIn(b'name="rankingMetric"\r\n\r\ngmv', uploads[0])
        self.assertIn(b'filename="gmv.csv"', uploads[0])
        self.assertIn(PRODUCT.encode(), uploads[0])
        self.assertEqual(self.errors, [])

    async def test_benchmark_collection_cart_recheck_and_manual_corrections(self):
        video = {"id": "one", "title": "待补证作品", "url": "https://www.douyin.com/video/73900000000000011",
                 "platform": "抖音", "cartSelectionStatus": "missing"}
        other = {**video, "id": "two", "title": "待移出作品", "url": "https://www.douyin.com/video/73900000000000012"}
        task = research_task(step="benchmarks", points=[{"label": "轻薄"}], query="轻薄 服饰",
                             benchmarkCartPending=2, benchmarkLinkedPending=2, batchPresented=True,
                             benchmarks=[video, other])
        starts = []
        edits = []
        await self.serve_task(task)

        async def start(route):
            payload = route.request.post_data_json
            starts.append(payload)
            await route.fulfill(status=202, json={"run": run_record(payload["action"], payload["action"])})

        async def correct(route):
            payload = route.request.post_data_json
            edits.append(payload)
            if payload.get("productLinksOnly"):
                video.update(productCards=payload["rows"][0]["productCards"], cartSelectionStatus="related")
            else:
                video.update(transcript=payload["transcript"], transcriptBy="验收编辑")
            task["revision"] += 1
            await route.fulfill(json=task)

        async def reject(route):
            query = parse_qs(urlsplit(route.request.url).query)
            edits.append(query)
            task.update(revision=4, benchmarks=[video], rejectedBenchmarks=[{
                "videoId": other["id"], "title": other["title"], "url": other["url"],
                "reason": query["reason"][0], "by": "验收编辑", "at": "2026-12-01"}])
            await route.fulfill(json=task)

        actions = {"benchmarks": ("搜索视频", "本次对标已搜索。"),
                   "benchmark_carts": ("补查本期小黄车", "已补查本期商品卡。"),
                   "benchmark_linked": ("补搜带小黄车的对标", "已检查可补位对标。"),
                   "benchmark_speech": ("提取视频原文及逐句切片", "已处理本期视频原文。")}
        await self.page.route(BASE + "/runs", start)
        for action, (_, message) in actions.items():
            async def done(route, *, result=message):
                await complete(route, task, result)
            await self.page.route(BASE + f"/runs/{action}/events", done)
        await self.page.route(BASE + "/import/benchmarks", correct)
        await self.page.route(BASE + "/benchmarks/one/transcript", correct)
        await self.page.route(BASE + "/benchmarks/two?*", reject)
        await self.page.goto(self.origin + "/research/fixture?stage=benchmarks")

        progress = self.page.get_by_role("region", name="实时运行状态").get_by_role("status")
        for button, message in actions.values():
            await self.page.get_by_role("button", name=button, exact=True).click()
            await progress.get_by_text(message, exact=True).wait_for()
        self.assertEqual(starts, [{"action": key, "revision": 1} for key in actions])

        first = self.page.locator(".benchmark-review-item").filter(has_text=video["title"])
        self.assertFalse(await first.get_by_role("checkbox").is_disabled())
        await first.get_by_role("button", name="补录商品链接").click()
        await first.get_by_label("商品详情链接").fill(video["url"])
        await first.get_by_role("button", name="保存商品链接").click()
        await first.get_by_role("alert").get_by_text("这里需要商品详情链接", exact=False).wait_for()
        self.assertEqual(edits, [])
        await first.get_by_label("商品详情链接").fill(PRODUCT)
        await first.get_by_role("button", name="保存商品链接").click()
        await first.get_by_role("button", name="补充口播原文").click()
        await first.get_by_label("视频口播原文", exact=True).fill("原声校对后文本。")
        await first.get_by_role("button", name="保存原文").click()
        await first.get_by_text("已校对口播原文", exact=True).click()
        await first.get_by_text("原声校对后文本。", exact=True).wait_for()

        await self.page.get_by_role("button", name="打回 待移出作品").click()
        self.assertTrue(await self.page.get_by_role("button", name="确认打回").is_disabled())
        await self.page.get_by_label("单条打回原因").fill("与本期卖点无关。")
        await self.page.get_by_role("button", name="确认打回").click()
        await self.page.get_by_text("单条打回记录（1）").click()
        await self.page.get_by_text("与本期卖点无关。", exact=False).wait_for()
        self.assertEqual(edits, [
            {"revision": 1, "productLinksOnly": True, "sourceUrl": video["url"],
             "rows": [{"url": video["url"], "productCards": [{"url": PRODUCT}]}]},
            {"revision": 2, "transcript": "原声校对后文本。"},
            {"revision": ["3"], "reason": ["与本期卖点无关。"]},
        ])
        self.assertEqual(self.errors, [])

    @unittest.skip("旧版标准稿/拍法模板生成已由第 5 步候选生成替代")
    async def test_settlement_task_can_confirm_extracted_boundaries_and_keep_template(self):
        from playwright.async_api import expect

        ranked, points = evidence()
        candidate = {"id": "demo", "url": "https://www.douyin.com/video/73900000000000001",
                     "title": "候选作品", "platform": "抖音", "cartSelectionStatus": "related"}
        task = research_task(step="script", analysisBasis="settlement",
                             buyin=[], analysisVideos=ranked[:1], points=points,
                             reviewed=True, acceptedIds=["demo"], benchmarks=[candidate])
        await self.serve_task(task)
        await self.page.route("**/api/research/standard-scripts", lambda r: r.fulfill(json={"scripts": [
            {"id": "chosen", "title": "展示用法", "document": "拍法", "creator": "验收", "beats": []},
        ]}))

        async def start(route):
            self.assertEqual(route.request.post_data_json, {"action": "benchmark_speech", "revision": 1})
            await route.fulfill(status=202, json={"run": run_record("benchmark_speech", "transcribe")})

        async def complete_speech(route):
            candidate.update(suggestedOpening="这是原片的开头。", suggestedClosing="这是原片的结尾。")
            task.update(revision=2)
            await complete(route, task, "已处理本期视频原文。")

        submitted = []

        async def confirm_quotes(route):
            payload = route.request.post_data_json
            submitted.append(payload)
            candidate.update(openingText=payload["openingText"], closingText=payload["closingText"],
                             standardScriptId=payload["standardScriptId"])
            task.update(revision=3)
            await route.fulfill(json=task)

        await self.page.route(BASE + "/runs", start)
        await self.page.route(BASE + "/runs/transcribe/events", complete_speech)
        await self.page.route(BASE + "/benchmarks/demo/quotes", confirm_quotes)
        await self.page.goto(self.origin + "/research/fixture?stage=script")
        await self.page.get_by_role("button", name="生成脚本", exact=True).click()
        await self.page.get_by_label("拍法模板").select_option("chosen")
        button = self.page.get_by_role("button", name="确认这条对标的首尾", exact=True)
        await expect(button).to_be_disabled()
        await self.page.get_by_role("button", name="提取视频原文及逐句切片").click()
        await expect(button).to_be_enabled()
        await expect(self.page.get_by_label("拍法模板")).to_have_value("chosen")
        await button.click()
        await self.page.get_by_text("首尾已确认", exact=True).wait_for()
        self.assertEqual(submitted, [{"revision": 2, "openingText": "这是原片的开头。",
                                      "closingText": "这是原片的结尾。", "standardScriptId": "chosen"}])

    @unittest.skip("旧版标准稿/拍法模板生成已由第 5 步候选生成替代")
    async def test_review_notes_quotes_template_and_explicit_generation(self):
        ranked, points = evidence()
        candidate = {"id": "demo", "url": "https://www.douyin.com/video/73900000000000001", "title": "候选作品",
                     "platform": "抖音", "cartSelectionStatus": "related", "productCards": [{"url": PRODUCT}],
                     "eligibilityMissing": ["同卖点"], "transcript": "这是开头。轻薄。结束语。"}
        task = research_task(step="benchmarks", productUrl=PRODUCT, buyin=ranked, points=points,
                             query="轻薄 服饰", batchPresented=True, candidateCount=1, benchmarks=[candidate],
                             scriptFormat="standard")
        observed = {}
        await self.serve_task(task)

        async def review(route):
            observed["review"] = route.request.post_data_json
            task.update(revision=2, reviewed=True, acceptedIds=[candidate["id"]], step="script")
            await route.fulfill(json={**task, "continuedRun": run_record("continue", "reviewed")})

        async def quotes(route):
            observed["quotes"] = route.request.post_data_json
            candidate.update({key: value for key, value in observed["quotes"].items() if key != "revision"})
            task["revision"] = 5
            await route.fulfill(json=task)

        async def select_creator(route):
            payload = route.request.post_data_json
            observed.setdefault("creator", []).append(payload)
            task.update(revision=task["revision"] + 1, creatorId=payload["creatorId"], creatorName="测试达人",
                        creatorStyleTags=[{"label": label, "source": "manual"} for label in payload.get("styleTags", [])])
            await route.fulfill(json=task)

        async def start(route):
            observed["generate"] = route.request.post_data_json
            await route.fulfill(status=202, json={"run": run_record("continue", "generated")})

        async def generated(route):
            task.update(revision=6, step="complete", scriptId="draft", scriptResults=[{
                "scriptId": "draft", "title": "有据成稿", "benchmarkId": candidate["id"], "benchmarkTitle": candidate["title"]}])
            await complete(route, task, "本期脚本已入库。", workflowStage="complete", workflowStatus="completed")

        await self.page.route(BASE + "/review", review)
        await self.page.route(BASE + "/runs/reviewed/events", lambda r: complete(r, task, "等待核对首尾。"))
        await self.page.route(BASE + "/creator", select_creator)
        await self.page.route(BASE + "/benchmarks/demo/quotes", quotes)
        await self.page.route(BASE + "/runs", start)
        await self.page.route(BASE + "/runs/generated/events", generated)
        await self.page.route("**/api/research-creators", lambda r: r.fulfill(json={"creators": [
            {"id": "creator", "name": "测试达人", "styleTags": [{"label": "示范清晰", "source": "manual"}]}]}))
        await self.page.route("**/api/research/standard-scripts", lambda r: r.fulfill(json={"scripts": [
            {"id": "standard", "title": "示例拍法", "document": "参考稿", "creator": "达人", "opening": "两段对照",
             "beats": ["说明衣料"], "closing": "展示细节"}]}))
        await self.page.route("**/api/scripts/draft", lambda r: r.fulfill(json={"script": {
            "id": "draft", "title": "有据成稿", "version": 1, "status": "draft", "segments": [
                {"id": "opening", "label": "开头", "speech": "这是开头。", "visual": "拿起商品", "mode": "口播"}],
            "references": [], "facts": [], "tags": []}, "versions": []}))
        await self.page.goto(self.origin + "/research/fixture?stage=benchmarks")

        await self.page.get_by_role("checkbox", name=re.compile("候选作品")).check()
        await self.page.get_by_role("button", name="确认保留 1 条", exact=True).click()
        dialog = self.page.get_by_role("dialog", name="核验已选对标")
        await dialog.get_by_role("button", name="确认保留 1 条并继续").click()
        await dialog.get_by_role("alert").get_by_text("请填写剩余 1 条的核验依据", exact=False).wait_for()
        self.assertNotIn("review", observed)
        await dialog.get_by_label("核验依据").fill("已核验原片讲述轻薄卖点。")
        await dialog.get_by_role("button", name="确认保留 1 条并继续").click()
        await self.page.get_by_role("heading", name="脚本生成", exact=True).wait_for()
        await self.page.get_by_label("脚本达人").select_option("creator")
        style = self.page.get_by_role("checkbox", name="示范清晰", exact=False)
        await style.click()
        await style.and_(self.page.locator(":checked")).wait_for()

        generate = self.page.get_by_role("button", name="生成脚本", exact=True)
        await generate.click()
        await self.page.get_by_label("固定开头原句").fill("这是开头。")
        await self.page.get_by_label("固定结尾原句").fill("结束语。")
        await self.page.get_by_label("拍法模板").select_option("standard")
        await self.page.get_by_role("button", name="确认这条对标的首尾").click()
        await self.page.get_by_text("首尾已确认", exact=True).wait_for()
        self.assertNotIn("generate", observed)
        await generate.click()
        await self.page.get_by_role("heading", name="本期入库脚本").wait_for()
        await self.page.get_by_role("article").get_by_text("这是开头。", exact=True).wait_for()

        self.assertEqual(observed, {
            "review": {"revision": 1, "acceptedIds": ["demo"], "verificationNotes": {"demo": "已核验原片讲述轻薄卖点。"}},
            "creator": [{"revision": 2, "creatorId": "creator"},
                        {"revision": 3, "creatorId": "creator", "styleTags": ["示范清晰"]}],
            "quotes": {"revision": 4, "openingText": "这是开头。", "closingText": "结束语。", "standardScriptId": "standard"},
            "generate": {"revision": 5, "action": "continue"},
        })
        self.assertEqual(self.errors, [])