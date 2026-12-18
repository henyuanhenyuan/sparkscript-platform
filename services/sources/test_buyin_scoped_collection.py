"""Exercise the normal Playwright collector with synthetic reports, never hitting the platform."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from buyin import read_report, ReportUnavailable
from buyin_browser import browser_available

OFFICIAL = "https://buyin.jinritemai.com/mpa/data/video-ranking"
PRODUCT = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=123"


def rows(first, stop, product):
    return "".join(f"<tr><td>{i}</td><td>{product}</td><td><a href='https://www.douyin.com/video/{100+i}'>作品 {i}</a></td>"
                   f"<td>{1100-i}</td><td>原文 {i}</td></tr>" for i in range(first, stop))


@unittest.skipUnless(browser_available(), "requires a local browser for the scoped collection fixture")
class FixedReportTests(unittest.TestCase):
    def test_verified_descending_gmv_snapshot_preserves_front_to_back_source_ranks(self):
        from playwright.sync_api import sync_playwright
        from buyin import snapshot_report
        from buyin_browser import launch_options

        start, end = "2026-11-06", "2026-12-05"
        url = OFFICIAL + f"?productId=123&startDate={start}&endDate={end}"
        content = ("<table><thead><tr><th>作品</th><th aria-sort='descending'>成交金额（元）</th></tr></thead><tbody>"
                   + "".join(f"<tr><td><a href='https://www.douyin.com/video/{i}'>视频 {i}</a></td>"
                             f"<td>{1000-i}</td></tr>" for i in range(1, 11)) + "</tbody></table>")
        with sync_playwright() as runtime:
            with runtime.chromium.launch(**launch_options(runtime.chromium)) as browser:
                page = browser.new_page()
                page.route(url, lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=content))
                page.goto(url)
                result = snapshot_report(page, {"productId": "123"})
        self.assertEqual([row["sourceRank"] for row in result["rows"]], list(range(1, 11)))
        self.assertTrue(all(row["gmvSortEvidence"] == "descending_column" for row in result["rows"]))
    def run_collection(self, first, second=None):
        from playwright.sync_api import Browser
        html = ("<table><thead><tr><th>GMV排名</th><th>商品ID</th><th>作品</th><th>成交金额（元）</th>"
                "<th>视频完整描述</th></tr></thead><tbody>" + first + "</tbody></table>")
        if second:
            html += "<button onclick='nextPage()'>下一页</button><script>function nextPage(){document.querySelector('tbody').innerHTML=" + json.dumps(second) + ";}</script>"
        new_context = Browser.new_context
        def intercept(browser, *args, **kwargs):
            context = new_context(browser, *args, **kwargs)
            def respond(route):
                if route.request.url == OFFICIAL:
                    route.fulfill(content_type="text/html; charset=utf-8", body=html)
                else:
                    route.abort()
            context.route("**/*", respond)
            return context
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{
            "BUYIN_AUTH_DIR": tmp, "RPA_BUYIN_URL": "", "RPA_BUYIN_STATE": ""}), patch.object(Browser, "new_context", intercept):
            root = Path(tmp)
            profile = root/"profiles"/"demo"
            profile.mkdir(parents=True)
            (root/"active.json").write_text('{"profile":"demo"}')
            (profile/"report-binding.json").write_text(json.dumps({"mode":"product","productId":"123","reportUrl":OFFICIAL}))
            (profile/"storage-state.json").write_text('{"cookies":[],"origins":[]}')
            return read_report({"productUrl":"https://v.douyin.com/fixture/", "resolvedUrl":PRODUCT})

    def test_reopened_fixed_url_returns_only_verified_product_rows(self):
        result = self.run_collection(rows(1, 6, "123"), rows(6, 11, "123"))
        self.assertEqual(result["sourceUrl"], OFFICIAL)
        self.assertEqual([r["sourceRank"] for r in result["rows"]], list(range(1, 11)))
        self.assertTrue(all(r["sourceUrl"] == OFFICIAL for r in result["rows"]))
        self.assertEqual(result["rows"][-1]["description"], "原文 10")

    def test_wrong_initial_product_or_changed_product_on_pagination_rejects_whole_report(self):
        for first, second in [(rows(1,11,"456"), None), (rows(1,6,"123"), rows(6,11,"456"))]:
            with self.subTest(changed_on_next_page=second is not None), self.assertRaises(ReportUnavailable):
                self.run_collection(first, second)
