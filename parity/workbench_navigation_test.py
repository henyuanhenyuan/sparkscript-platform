"""Exercise the shared navigation against the built Studio in Chromium."""

import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from threading import Thread
import unittest


class WorkspaceFiles(SimpleHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith("/assets/"):
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, *_args):
        pass


@unittest.skipUnless(os.getenv("WORKBENCH_BROWSER_TEST") == "1", "requires the built web app and Chromium")
class WorkspaceNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright, expect

        self.expect = expect
        dist = Path(os.getenv("WORKBENCH_BROWSER_DIST", "apps/web/dist")).resolve()
        self.assertTrue((dist / "index.html").is_file(), dist)
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(WorkspaceFiles, directory=str(dist)))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        playwright = await async_playwright().start()
        self.addAsyncCleanup(playwright.stop)
        options = {"channel": "msedge"} if os.name == "nt" else {}
        browser = await playwright.chromium.launch(headless=True, **options)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={"width": 390, "height": 844})
        self.page.set_default_timeout(5000)
        self.session = {"authenticated": True, "name": "验收", "roles": ["boss"], "permissions": ["*"]}
        self.summary = {"days": 30, "totals": {"tasks": 0}, "formats": {}, "stages": {}, "trend": [],
                        "recent": [], "from": "2026-11-05", "to": "2026-12-04"}
        await self.page.route("**/api/session", self._session)
        await self.page.route("**/api/research-dashboard?*", lambda route: route.fulfill(json=self.summary))
        await self.page.route("**/api/research", lambda route: route.fulfill(json={"tasks": []}))
        await self.page.route("**/api/research/standard-scripts", lambda route: route.fulfill(json={"scripts": []}))

    async def _session(self, route):
        if route.request.method == "DELETE":
            self.session = {"authenticated": False, "name": "", "roles": [], "permissions": []}
        await route.fulfill(json=self.session)

    async def _open_drawer(self):
        await self.page.get_by_role("button", name="打开导航").click()
        drawer = self.page.get_by_role("dialog", name="工作台导航")
        await self.expect(drawer.get_by_role("button", name="关闭导航")).to_be_focused()
        return drawer

    async def test_resizing_to_desktop_closes_mobile_drawer_and_unlocks_scroll(self):
        await self.page.goto(self.origin)
        await self._open_drawer()
        self.assertEqual(await self.page.evaluate("document.body.style.overflow"), "hidden")
        await self.page.set_viewport_size({"width": 1280, "height": 880})
        await self.expect(self.page.get_by_role("dialog", name="工作台导航")).to_have_count(0, timeout=1500)
        self.assertEqual(await self.page.evaluate("document.body.style.overflow"), "")
        await self.expect(self.page.get_by_role("link", name="商品研究", exact=True)).to_be_visible()

    async def test_expiry_during_open_drawer_restores_login_scrolling(self):
        received = asyncio.Event()
        release = asyncio.Event()

        async def unauthorized(route):
            received.set()
            await release.wait()
            await route.fulfill(status=401, json={"error": "登录已失效"})

        await self.page.route("**/api/research-dashboard?*", unauthorized)
        await self.page.goto(self.origin)
        try:
            await asyncio.wait_for(received.wait(), 5)
            await self._open_drawer()
        finally:
            release.set()
        await self.expect(self.page.get_by_role("heading", name="登录工作台")).to_be_visible()
        self.assertEqual(await self.page.evaluate("document.body.style.overflow"), "")

    async def test_mobile_keyboard_navigation_history_and_logout(self):
        await self.page.goto(self.origin)
        drawer = await self._open_drawer()
        last = drawer.get_by_role("button", name="退出账号")
        await self.page.keyboard.press("Shift+Tab")
        await self.expect(drawer.get_by_role("link", name="达人研究台")).to_be_focused()
        await self.page.keyboard.press("Shift+Tab")
        await self.expect(last).to_be_focused()
        await self.page.keyboard.press("Tab")
        await self.page.keyboard.press("Escape")
        await self.expect(self.page.get_by_role("button", name="打开导航")).to_be_focused()

        drawer = await self._open_drawer()
        await drawer.get_by_role("link", name="商品研究", exact=True).click()
        await self.expect(self.page).to_have_url(self.origin + "/research")
        await self.expect(drawer).to_have_count(0)
        await self.page.go_back()
        await self.expect(self.page.get_by_role("heading", name="研究总览")).to_be_visible()
        drawer = await self._open_drawer()
        await self.expect(drawer.get_by_role("link", name="研究总览", exact=True)).to_have_attribute("aria-current", "page")
        await drawer.get_by_role("button", name="退出账号").click()
        await self.expect(self.page.get_by_role("heading", name="登录工作台")).to_be_visible()
        self.assertEqual(await self.page.evaluate("document.body.style.overflow"), "")
