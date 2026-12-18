"""Run browser library checks against local web assets with HTTP fixtures for every API request."""

import os
from pathlib import Path
import sys
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/sources"))
from buyin_browser import launch_options

BASE = os.getenv("LIBRARY_BROWSER_TEST_URL", "").rstrip("/")
UPDATED = "2026-12-04T00:00:00Z"


@unittest.skipUnless(BASE, "set LIBRARY_BROWSER_TEST_URL to a running local web fixture")
class LibraryBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.origin = urlsplit(BASE)
        if cls.origin.scheme != "http" or cls.origin.hostname not in ("localhost", "127.0.0.1") or cls.origin.path:
            raise ValueError("LIBRARY_BROWSER_TEST_URL must be a local HTTP origin")
        playwright = cls.enterClassContext(sync_playwright())
        options = launch_options(playwright.chromium)
        if options is None:
            raise unittest.SkipTest("No installed Chromium for the local browser regression")
        cls.browser = playwright.chromium.launch(headless=True, **options)
        cls.addClassCleanup(cls.browser.close)

    def page(self, path, handle_api, permissions=None, role="root"):
        context = self.browser.new_context(service_workers="block")
        self.addCleanup(context.close)
        unexpected = []
        self.addCleanup(lambda: self.assertEqual(unexpected, []))

        def intercept(route):
            url = urlsplit(route.request.url)
            if (url.scheme, url.netloc) != (self.origin.scheme, self.origin.netloc):
                route.abort()
                return
            if not url.path.startswith("/api/"):
                route.continue_()
                return
            if url.path == "/api/session" and route.request.method == "GET":
                route.fulfill(json={"authenticated": True, "name": "资料管理员", "isAdmin": True,
                                    "roles": [role], "permissions": permissions or ["*"]})
                return
            if not handle_api(route, url):
                unexpected.append((route.request.method, url.path))
                route.fulfill(status=404, json={"error": "unexpected fixture request"})

        context.route("**/*", intercept)
        page = context.new_page()
        page.set_default_timeout(5_000)
        page.goto(BASE + path)
        return page

    def test_enter_in_archived_memory_keeps_keyword_results(self):
        archived = {"id": "archived", "title": "归档规则", "content": "条目内容", "scope": "global",
                    "scopeValue": "", "revision": 2, "status": "archived", "updatedAt": UPDATED}

        def api(route, url):
            if url.path == "/api/memories":
                rows = [archived] if parse_qs(url.query)["status"] == ["archived"] else []
                route.fulfill(json={"memories": rows, "counts": {"global": 0, "product": 0, "creator": 0}})
            elif url.path == "/api/knowledge":
                route.fulfill(json={"results": [{"id": "active-index", "sourceId": "active", "title": "当前索引结果",
                                                "content": "不属于归档列表", "score": 0.9}]})
            else:
                return False
            return True

        page = self.page("/knowledge/memory", api)
        page.get_by_label("归档状态").select_option("archived")
        expect(page.get_by_text("归档规则", exact=True)).to_be_visible()
        search = page.get_by_label("搜索资料")
        search.fill("归档规则")
        search.press("Enter")
        expect(page.get_by_role("button", name="返回关键词结果")).to_have_count(0)
        expect(page.get_by_text("归档规则", exact=True)).to_be_visible()

    def test_memory_settings_rebuild_shows_result_and_obeys_permission(self):
        rebuilds = []

        def api(route, url):
            if url.path == "/api/memories":
                route.fulfill(json={"memories": [], "counts": {"global": 0, "product": 0, "creator": 0}})
            elif (url.path, route.request.method) == ("/api/knowledge/reindex", "POST"):
                rebuilds.append(url.path)
                route.fulfill(json={"documents": 5, "embedded": 3, "removed": 1, "skipped": 2})
            else:
                return False
            return True

        page = self.page("/settings/memory", api)
        expect(page.get_by_role("heading", name="记忆设置")).to_be_visible()
        page.get_by_role("button", name="重建索引").click()
        expect(page.get_by_role("status")).to_have_text("已处理 5 份资料，更新 3 个向量。")
        readonly = self.page("/settings/memory", api, ["memory.read"])
        expect(readonly.get_by_role("heading", name="记忆设置")).to_be_visible()
        expect(readonly.get_by_role("button", name="重建索引")).to_have_count(0)
        expect(readonly.get_by_role("button", name="新增记忆")).to_have_count(0)
        self.assertEqual(len(rebuilds), 1)

    def test_stale_delete_requires_fresh_selection_and_confirmation(self):
        memory = {"id": "edited", "title": "原规则", "content": "条目内容", "scope": "global",
                  "scopeValue": "", "revision": 1, "status": "active", "updatedAt": UPDATED}
        other = {**memory, "id": "other", "title": "其他规则"}
        submissions = []
        conflict = "选中的资料已被修改或删除，请刷新列表后重新选择。"

        def api(route, url):
            if url.path == "/api/memories":
                rows = [entry for entry in (memory, other) if entry]
                route.fulfill(json={"memories": rows, "counts": {"global": len(rows), "product": 0, "creator": 0}})
            elif (url.path, route.request.method) == ("/api/libraries/memory/delete", "POST"):
                submissions.append(route.request.post_data_json["items"])
                if len(submissions) == 1:
                    memory.update(title="已更新规则", revision=2)
                    route.fulfill(status=409, json={"error": conflict})
                else:
                    memory.clear()
                    route.fulfill(json={"deleted": 1})
            else:
                return False
            return True

        page = self.page("/knowledge/memory", api)
        expect(page.get_by_text("其他规则", exact=True)).to_be_visible()
        search = page.get_by_label("搜索资料")
        search.fill("原规则")
        expect(page.get_by_text("其他规则", exact=True)).to_have_count(0)
        page.get_by_role("checkbox", name="全选当前结果").check()
        page.get_by_role("button", name="删除所选").click()
        page.get_by_role("button", name="确认删除").click()
        expect(page.get_by_role("dialog")).to_have_count(0)
        expect(page.get_by_role("alert")).to_have_text(conflict)
        search.fill("")
        expect(page.get_by_role("checkbox", name="选择 已更新规则", exact=True)).not_to_be_checked()
        expect(page.get_by_role("button", name="删除所选")).to_be_disabled()
        page.get_by_role("button", name="删除 已更新规则", exact=True).click()
        expect(page.get_by_role("dialog")).to_contain_text("《已更新规则》")
        page.get_by_role("button", name="确认删除").click()
        expect(page.get_by_role("status").filter(has_text="已删除 1 条资料。")).to_be_visible()
        expect(page.get_by_text("其他规则", exact=True)).to_be_visible()
        self.assertEqual(submissions, [[{"id": "edited", "revision": 1}], [{"id": "edited", "revision": 2}]])

    def test_script_conflict_preserves_editor_input_and_history_is_role_visible(self):
        versions = []
        submissions = []

        def remember(speech):
            version = len(versions) + 1
            versions.append({"id": f"version-{version}", "number": version, "createdAt": UPDATED,
                             "segments": [{"id": "opening", "label": "开头", "mode": "口播", "visual": "", "speech": speech}]})

        remember("原始口播")

        def detail():
            script = {"id": "fixture", "title": "水杯脚本", "product": "水杯", "creator": "示例达人",
                      "status": "needs_work", "version": versions[-1]["number"], "updatedAt": UPDATED,
                      "segments": versions[-1]["segments"], "references": [], "tags": []}
            return {"script": script, "versions": versions, "feedback": [], "reviews": []}

        def api(route, url):
            if (url.path, route.request.method) == ("/api/scripts/fixture", "GET"):
                route.fulfill(json=detail())
            elif (url.path, route.request.method) == ("/api/scripts/fixture/content", "PATCH"):
                form = route.request.post_data_json
                submissions.append(form)
                if len(submissions) == 1:
                    remember("同事保存的口播")
                    route.fulfill(status=409, json={"error": "脚本已产生新版本。"})
                else:
                    remember(form["segments"][0]["speech"])
                    route.fulfill(json={"script": detail()["script"]})
            else:
                return False
            return True

        permissions = ["script.read", "script.create"]
        page = self.page("/knowledge/scripts/fixture/edit", api, permissions)
        expect(page.get_by_role("heading", name="编辑脚本", exact=True)).to_be_visible()
        speech = page.get_by_role("textbox", name="文案")
        speech.fill("我的口播修改")
        page.get_by_role("button", name="保存修改").click()
        expect(page.get_by_text("脚本已产生新版本。", exact=True)).to_be_visible()
        expect(speech).to_have_value("我的口播修改")
        page.get_by_role("button", name="用最新版本替换表单").click()
        expect(speech).to_have_value("同事保存的口播")
        speech.fill("第三版口播")
        page.get_by_role("button", name="保存修改").click()
        expect(page.get_by_role("heading", name="水杯脚本")).to_be_visible()
        self.assertEqual([form["expectedVersion"] for form in submissions], [1, 2])

        history = page.locator("details").filter(has=page.get_by_text("版本对照", exact=True))
        history.get_by_text("版本对照", exact=True).click()
        expect(history.get_by_text("同事保存的口播", exact=True)).to_be_visible()
        expect(history.get_by_text("第三版口播", exact=True)).to_be_visible()
        history.get_by_label("对照版本").select_option("2")
        expect(history.get_by_text("原始口播", exact=True)).to_be_visible()

        employee = self.page("/knowledge/scripts/fixture", api, permissions, role="employee")
        expect(employee.get_by_role("heading", name="水杯脚本")).to_be_visible()
        expect(employee.get_by_text("版本对照", exact=True)).to_have_count(0)
