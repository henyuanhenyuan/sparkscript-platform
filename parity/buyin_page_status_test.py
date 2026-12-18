"""Standalone browser, synthetic official pages and a temporary store. No account or real network."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from playwright.sync_api import Error, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"services/api"), str(ROOT/"services/sources")]
from app.core import buyin_setup_store as store, buyin_page_retry as api_retry
from app.core.errors import ApiError
from buyin_browser import launch_options
from buyin_page_status import OfficialPages, observe
from buyin_setup_browser import HOME, restrict, login_expired, observe_login, authenticated_page, NeedsPage

START = "https://buyin.jinritemai.com/dashboard/selection"
NETWORK = "<p role='alert'>网络出了点问题，请稍后再试</p>"


class Availability(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        options = launch_options(cls.pw.chromium)
        if not options:
            cls.pw.stop()
            raise unittest.SkipTest("Requires installed Chromium")
        cls.browser = cls.pw.chromium.launch(headless=True, **options)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        self.context = self.browser.new_context(locale="zh-CN")
        self.addCleanup(self.context.close)
        restrict(self.context)
        self.pages = OfficialPages(self.context)
        self.page = self.context.new_page()
        self.markup, self.status, self.method, self.navigations = NETWORK, 200, [], 0
        def serve(route):
            req = route.request
            if req.resource_type == "document":
                self.navigations += 1
                self.method.append(req.method)
            route.fulfill(status=self.status,body=self.markup,content_type="text/html; charset=utf-8")
        self.context.route("**/*",serve)
        self.page.goto(START)

    def test_retry_preserves_same_page_once_and_rejects_incorrect_operator_or_replaced_tab(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store, "directory",return_value=Path(tmp)):
            root, run = Path(tmp), "1"*32
            store.save(root, {"runId":run, "actor":"a","taskId":"task","protocol":2,"status":"waiting",
                              "heartbeat":store.time.time(),"message":"test","loginVerified":True})
            observe(store,root,run,self.pages)
            state=store.read(root)
            self.assertEqual(state["pageIssue"],"network")
            self.assertTrue(state["pageRetryKey"])
            with self.assertRaises(ApiError):
                api_retry.request_retry("task",run,"someone-else")
            a=api_retry.request_retry("task",run,"a")
            b=api_retry.request_retry("task",run,"a")
            self.assertFalse(a["canRetryPage"] or b["canRetryPage"])
            self.assertNotIn("pageRetryKey",a)
            self.markup = "<h1>选品广场</h1>"
            observe(store,root,run,self.pages)
            observe(store,root,run,self.pages)
            self.assertEqual((self.navigations,self.method,self.page.url),(2,["GET","GET"],START))
            state=store.read(root)
            self.assertIsNone(state["pageIssue"])
            self.assertTrue(state["loginVerified"])
            self.assertEqual(state["status"],"waiting")
            self.page.set_content(NETWORK)
            key=self.pages.current()[2]
            self.page.evaluate("location.hash='another-tab'")
            self.assertFalse(self.pages.retry(key))

    def test_business_login_failure_overrides_cached_account_landmarks(self):
        self.page.set_content("<nav><a>商品管理</a><a>带货数据</a></nav><span>已显示的账号头像</span>")
        self.context.route("**/api/permission/menu", lambda route: route.fulfill(
            content_type="application/json", body='{"code":401,"msg":"请重新登录"}'))
        self.page.evaluate("fetch('/api/permission/menu').then(r=>r.json())")
        self.assertTrue(self.pages.authentication_expired())
        with tempfile.TemporaryDirectory() as tmp:
            folder, run = Path(tmp), "a" * 32
            state = {"actor": "owner", "runId": run, "status": "waiting", "heartbeat": store.time.time()}
            store.save(folder, state)
            observe_login(self.context, folder, state, self.pages)
            self.assertFalse(store.read(folder).get("loginVerified", False))
            self.assertTrue(store.read(folder)["loginExpired"])
            self.assertIsNone(store.login_file(folder, "owner"))

    def test_user_not_logged_in_toast_is_not_mistaken_for_a_valid_session(self):
        self.page.set_content("<nav><a>商品管理</a><a>带货数据</a></nav><div role='alert'>用户未登录</div>")
        self.assertTrue(login_expired(self.context))
        self.page.set_content("<table><tr><td>用户未登录</td></tr></table>")
        self.assertFalse(login_expired(self.context))

    def test_public_selection_success_does_not_clear_a_denied_business_session(self):
        self.page.set_content("<p>商品页面</p>")
        self.context.route("**/api/permission/menu", lambda route: route.fulfill(
            content_type="application/json", body='{"code":401,"msg":"请重新登录"}'))
        self.context.route("**/pc/selection/config", lambda route: route.fulfill(
            content_type="application/json", body='{"code":0,"data":{}}'))
        self.page.evaluate("fetch('/api/permission/menu').then(r=>r.json())")
        self.page.evaluate("fetch('/pc/selection/config').then(r=>r.json())")
        self.assertTrue(self.pages.authentication_expired())
        self.context.route("**/api/permission/menu", lambda route: route.fulfill(
            content_type="application/json", body='{"code":0,"data":{}}'))
        self.page.evaluate("fetch('/api/permission/menu').then(r=>r.json())")
        self.assertFalse(self.pages.authentication_expired())

    def test_non_json_http_401_still_invalidates_business_login(self):
        self.context.route("**/api/permission/menu", lambda route: route.fulfill(status=401,body="Unauthorized"))
        self.page.evaluate("fetch('/api/permission/menu').then(r=>r.text())")
        self.assertTrue(self.pages.authentication_expired())

    def test_protected_product_success_verifies_login_without_homepage_landmarks(self):
        self.page.set_content("<button role='tab'>带货内容</button><button role='tab'>商品详情</button>")
        self.context.route("**/pc/selection/decision/pack_detail", lambda route: route.fulfill(
            content_type="application/json", body='{"code":0,"data":{"product_id":"84711"}}'))
        self.page.evaluate("fetch('/pc/selection/decision/pack_detail').then(r=>r.json())")
        self.assertIs(authenticated_page(self.context, self.pages), self.page)

    def test_public_configuration_success_is_not_login_proof(self):
        self.page.set_content("<button role='tab'>带货内容</button>")
        self.context.route("**/pc/selection/config", lambda route: route.fulfill(
            content_type="application/json", body='{"code":0,"data":{"theme":"default"}}'))
        self.page.evaluate("fetch('/pc/selection/config').then(r=>r.json())")
        with self.assertRaises(NeedsPage):
            authenticated_page(self.context, self.pages)

    def test_denied_throttled_and_post_documents_never_enable_retry(self):
        for status,markup,expected in [(429,NETWORK,"rate_limit"),(403,NETWORK,"permission"),
                            (200,"<h1>访问过于频繁，请稍后再试</h1>","rate_limit"),
                            (200,"<h1>暂无权限</h1>","permission"),
                            (200,"<table><tr><td>网络错误</td></tr></table>",None)]:
            with self.subTest(status=status,expected=expected):
                self.status,self.markup=status,markup
                self.page.goto(START)
                self.assertEqual(self.pages.current()[1:],(expected,None))
        self.markup = NETWORK
        self.page.set_content("<form method='post' action='/dashboard/selection'></form>")
        with self.page.expect_navigation(): self.page.evaluate("document.querySelector('form').submit()")
        self.assertEqual(self.method[-1], "POST")
        self.assertEqual(self.pages.current()[1:],("network",None))

    def test_official_listing_xhr_throttling_needs_visible_failure(self):
        self.page.set_content("<h1>选品广场</h1>")
        self.status=429
        self.page.evaluate("fetch('/api/selection/products').then(r=>r.text())")
        self.assertEqual(self.pages.current()[1:],(None,None))
        self.page.set_content(NETWORK)
        self.assertEqual(self.pages.current()[1:],("rate_limit",None))
        self.status=200
        self.page.evaluate("fetch('/api/selection/products').then(r=>r.text())")
        self.assertEqual(self.pages.current()[1],"network")

    def test_known_failed_official_get_document_can_retry_after_network_recovers(self):
        self.context.route("**/dashboard/offline",lambda route:route.abort("internetdisconnected"))
        with self.assertRaises(Error):
            self.page.goto("https://buyin.jinritemai.com/dashboard/offline")
        self.page.wait_for_timeout(200)
        _, issue, key=self.pages.current()
        self.assertEqual(issue,"network")
        self.assertTrue(key)
        self.context.unroute("**/dashboard/offline")
        self.markup="<h1>选品广场</h1>"
        self.assertTrue(self.pages.retry(key))
        self.assertEqual(self.page.url,"https://buyin.jinritemai.com/dashboard/offline")

    def test_official_creator_portal_and_third_party_iframe_load_without_granting_report_scope(self):
        self.markup="<h1>达人入口</h1>"
        self.page.goto("https://buyin.douyinec.com/daren")
        self.assertEqual(self.page.url, "https://buyin.douyinec.com/daren")
        self.page.set_content("<iframe src='https://media.example.test/content'></iframe>")
        self.page.frame_locator("iframe").get_by_role("heading", name="达人入口").wait_for(timeout=3000)
        self.page.goto("https://buyin.douyinec.com.other.example/daren",wait_until="commit")
        self.page.wait_for_url(HOME,timeout=3000)


if __name__=="__main__": unittest.main()
