"""Authorized-origin authentication storage survives an isolated context restart."""
import sys
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "services/api"), str(ROOT / "services/sources")]
from playwright.sync_api import BrowserContext, sync_playwright
from app.core import buyin_setup_store as store
from buyin_browser import launch_options
from buyin_setup_browser import buyin_storage
from buyin_session import capture, restore
import buyin_session


class SavedSession(unittest.TestCase):
    def test_expired_profile_opens_a_clean_window_with_playwright_155(self):
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            folder = Path(tmp)
            dashboard = "https://buyin.jinritemai.com/dashboard"
            original = buyin_session.open_profile(p.chromium, folder, "owner", headless=True)
            original.route("**/*", lambda route: route.fulfill(body="fixture"))
            original.pages[0].goto(dashboard)
            original.pages[0].evaluate("localStorage.setItem('previous-login', 'expired')")
            original.add_cookies([{"name": "sessionid", "value": "expired-fixture", "url": dashboard}])
            original.close()
            index = store._actor_index(folder, "owner")
            store.private_dir(index.parent)
            store.put(index, '{"actor":"owner","expired":true}')

            with patch.object(BrowserContext, "set_storage_state", None, create=True):
                fresh = buyin_session.open_profile(p.chromium, folder, "owner", headless=True)
            try:
                fresh.route("**/*", lambda route: route.fulfill(body="fixture"))
                fresh.pages[0].goto(dashboard)
                self.assertFalse(fresh.cookies())
                self.assertIsNone(fresh.pages[0].evaluate("localStorage.getItem('previous-login')"))
            finally:
                fresh.close()

    def test_saved_login_loads_before_the_persistent_profile_exists_with_playwright_155(self):
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            folder = Path(tmp)
            saved = folder / "storage-state.json"
            store.put(saved, '{"cookies":[{"name":"sessionid","value":"authorized-fixture",'
                             '"domain":".jinritemai.com","path":"/"}],"origins":[]}')
            with patch.object(BrowserContext, "set_storage_state", None, create=True):
                restored = buyin_session.open_profile(p.chromium, folder, "owner", saved=saved, headless=True)
            try:
                self.assertTrue(any(cookie["name"] == "sessionid" for cookie in restored.cookies()))
            finally:
                restored.close()

    def test_rejected_import_presents_the_next_scan_in_the_persistent_profile(self):
        import json
        import time
        import buyin_setup_browser as setup_browser

        owner, workbench_session, run_id = "owner", "fixture-login", "a" * 32
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            stored = folder / "sessions" / run_id
            store.private_dir(stored)
            store.put(stored / "storage-state.json", json.dumps({
                "cookies": [{"name": "sessionid", "value": "expired-fixture", "domain": ".jinritemai.com", "path": "/"}],
                "origins": [],
            }))
            selection = store._actor_index(folder, owner, workbench_session)
            store.private_dir(selection.parent)
            store.put(selection, json.dumps({
                "actor": owner, "profile": run_id, "entryRole": "creator", "workbenchSession": workbench_session,
            }))
            store.save(folder, {
                "actor": owner, "workbenchSession": workbench_session, "runId": run_id, "taskId": "task",
                "status": "opening", "remoteBrowser": True, "heartbeat": time.time(), "sku": "12345",
                "automaticRead": True, "readRequested": True, "requestedRankingMetric": "gmv",
            })
            profile = buyin_session.profile_path(folder, owner, workbench_session)
            opened, rendered = [], []
            deadline = time.monotonic() + 15

            def fixture_open(*args, saved=None, **kwargs):
                context = buyin_session.open_profile(*args, saved=saved, **kwargs)
                context.route("**/*", lambda route: route.fulfill(
                    content_type="text/html; charset=utf-8", body="<h1>扫码登录</h1>"))
                opened.append((bool(saved), bool(context.cookies())))
                return context

            def finish_after_frame(context, directory, state, last_frame):
                status = store.get(directory / "setup.json")
                if not status.get("loginExpired") and time.monotonic() < deadline:
                    return last_frame
                rendered.append((status.get("loginExpired"), status.get("readRequested"), bool(context.cookies())))
                store.update(directory, run_id, {"waiting"}, "cancelled", "测试完成")
                return last_frame

            with patch.object(BrowserContext, "set_storage_state", None, create=True), \
                    patch.object(setup_browser, "open_profile", side_effect=fixture_open), \
                    patch.object(setup_browser, "restrict_remote_navigation"), \
                    patch.object(setup_browser, "LANDING_WAIT_SECONDS", 0), \
                    patch.object(setup_browser, "remote_screen", side_effect=finish_after_frame):
                setup_browser.run(run_id, folder)

            self.assertEqual(opened, [(True, True), (False, False)], rendered)
            self.assertEqual(rendered, [(True, True, False)])
            self.assertTrue((profile / "Default" / "Preferences").is_file())
            self.assertIsNone(store.login_file(folder, owner, workbench_session))

    def test_administrator_browser_profile_survives_restart_and_is_not_shared(self):
        import time
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as p:
            folder = Path(tmp)
            first = buyin_session.open_profile(p.chromium, folder, "owner-a", headless=True)
            first.route("**/*", lambda r: r.fulfill(content_type="text/html", body="<p>offline fixture</p>"))
            page = first.new_page()
            page.goto("https://buyin.jinritemai.com/dashboard")
            page.evaluate("localStorage.setItem('fixture-account', 'owner-a')")
            first.add_cookies([{"name": "sessionid", "value": "offline-fixture-only", "domain": ".jinritemai.com", "path": "/", "expires": time.time() + 3600}])
            first.close()
            same = buyin_session.open_profile(p.chromium, folder, "owner-a", headless=True)
            same.route("**/*", lambda r: r.fulfill(content_type="text/html", body="<p>offline fixture</p>"))
            page = same.new_page()
            page.goto("https://buyin.jinritemai.com/dashboard")
            self.assertEqual(page.evaluate("localStorage.getItem('fixture-account')"), "owner-a")
            self.assertTrue(any(c["name"] == "sessionid" for c in same.cookies()))
            same.close()
            other = buyin_session.open_profile(p.chromium, folder, "owner-b", headless=True)
            other.route("**/*", lambda r: r.fulfill(content_type="text/html", body="<p>offline fixture</p>"))
            page = other.new_page()
            page.goto("https://buyin.jinritemai.com/dashboard")
            self.assertIsNone(page.evaluate("localStorage.getItem('fixture-account')"))
            self.assertFalse(any(c["name"] == "sessionid" for c in other.cookies()))
            other.close()

    def test_session_storage_and_indexed_db_are_retained_only_for_buyin(self):
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True, **launch_options(p.chromium))
            original = browser.new_context()
            original.route("**/*", lambda r: r.fulfill(content_type="text/html", body="<p>本地离线页面</p>"))
            page = original.new_page()
            page.goto("https://buyin.jinritemai.com/dashboard")
            original.add_cookies([{"name": "sessionid", "value": "offline-fixture-only", "domain": ".jinritemai.com", "path": "/"}])
            page.evaluate("""async () => {
                sessionStorage.setItem('CURRENT_SHOP_TYPE_KEY', 'fixture-creator');
                const db = await new Promise(resolve => { const r = indexedDB.open('fixture-auth', 1);
                    r.onupgradeneeded = () => r.result.createObjectStore('tokens'); r.onsuccess = () => resolve(r.result); });
                await new Promise(resolve => { const t = db.transaction('tokens', 'readwrite');
                    t.objectStore('tokens').put('fixture-token', 'auth'); t.oncomplete = resolve; });
                db.close();
            }""")
            login = original.new_page()
            login.goto("https://buyin.jinritemai.com/mpa/account/roles-select")
            storage, sessions = capture(original, page=page)
            self.assertTrue(storage["origins"][0].get("indexedDB"))
            self.assertEqual(buyin_storage(storage)["origins"], storage["origins"])
            restored = browser.new_context(storage_state=buyin_storage(storage))
            restore(restored, sessions)
            restored.route("**/*", lambda r: r.fulfill(content_type="text/html", body="<p>本地离线页面</p>"))
            same = restored.new_page()
            same.goto("https://buyin.jinritemai.com/dashboard")
            self.assertEqual(same.evaluate("sessionStorage.getItem('CURRENT_SHOP_TYPE_KEY')"), "fixture-creator")
            token = same.evaluate("""async () => { const db = await new Promise(resolve => {
                const r=indexedDB.open('fixture-auth',1); r.onsuccess=()=>resolve(r.result); });
                return await new Promise(resolve => { const r=db.transaction('tokens').objectStore('tokens').get('auth');
                    r.onsuccess=()=>{resolve(r.result);db.close();}; }); }""")
            self.assertEqual(token, "fixture-token")
            other = restored.new_page()
            other.goto("https://example.test/")
            self.assertIsNone(other.evaluate("sessionStorage.getItem('CURRENT_SHOP_TYPE_KEY')"))
            browser.close()


if __name__ == "__main__":
    unittest.main()
