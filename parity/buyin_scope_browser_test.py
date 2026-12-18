"""Product binding in a fresh browser with only locally fulfilled fixture pages."""
import json
import re
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "services/sources"), str(ROOT / "services/api")]

from playwright.sync_api import sync_playwright
from app.core import buyin_setup_store as store
from buyin_browser import launch_options
from buyin_scope import NeedsPage, scoped_gmv_table, verify_report
from buyin_setup_browser import CREATOR_HOME, HOME, authenticated_page, observe_login, open_start_page, verified_profile
import buyin_setup_browser as setup_browser

SKU = "84711"
ROUTE = "https://buyin.jinritemai.com/app#/analysis/videos?sort=gmv"
LINK = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id="


def report(header="", products=(), caption="", video="https://www.douyin.com/video/123"):
    product_header = "<th>商品ID</th>" if products else ""
    rows = "".join(f"<tr><td>100</td><td><a href='{video}'>视频</a></td>"
                   + (f"<td>{product}</td>" if products else "") + "</tr>" for product in products or ("",))
    return (f"<section>{header}<table>{caption}<thead><tr><th>成交金额（万元）</th><th>作品</th>"
            f"{product_header}</tr></thead><tbody>{rows}</tbody></table></section>")


class FixtureBrowser:
    def __init__(self, browser, body):
        self.browser = browser
        self.body = body

    def new_context(self, **kwargs):
        context = self.browser.new_context(**kwargs)
        context.route("**/*", lambda route: route.fulfill(status=200, content_type="text/html; charset=utf-8",
                                                           body=self.body))
        return context


def paged_snapshot(next_sku=SKU, next_period="2026-11-30", own=False):
    def rows(start, end, sku):
        return "".join(f'<tr><td>{i}</td><td>{200-i}.25</td><td><a href="https://www.douyin.com/video/{9000+i}">作品 {i}</a></td><td>{sku}</td></tr>'
                       for i in range(start,end))
    update=json.dumps(rows(6,11,next_sku))
    caption="我的带货视频" if own else "本商品带货视频"
    return (f'<section><h2>{caption}</h2><p><span id="period">统计期间：2026-11-01 至 2026-11-30</span></p>'
            f'<table><thead><tr><th>GMV排名</th><th>成交金额（元）</th><th>作品</th><th>商品ID</th></tr></thead>'
            f'<tbody>{rows(1,6,SKU)}</tbody></table><button>下一页</button></section>'
            f'<script>document.querySelector("button").onclick=function(){{document.querySelector("tbody").innerHTML={update};'
            f'document.querySelector("#period").textContent="统计期间：2026-11-01 至 {next_period}";this.disabled=true}}</script>')


class BuyinPageScope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        options = launch_options(cls.playwright.chromium)
        if options is None:
            cls.playwright.stop()
            raise unittest.SkipTest("No installed Chromium for the offline browser regression")
        cls.browser = cls.playwright.chromium.launch(headless=True, **options)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def page(self, markup, url=ROUTE):
        context = FixtureBrowser(self.browser, markup).new_context()
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(url)
        return context, page

    def test_scoped_current_product_link_is_reopened_without_route_template(self):
        markup = report(f'<div><span>当前商品：</span><a href="{LINK}{SKU}">商品详情</a></div>')
        context, page = self.page(markup, ROUTE + "&session_token=fixture")
        expected = {"mode": "product", "productId": SKU, "reportUrl": ROUTE}
        self.assertEqual(verify_report(page, SKU), expected)
        self.assertEqual(verified_profile(context, FixtureBrowser(self.browser, markup), SKU,
                                          {"cookies": [], "origins": []}), expected)

    def test_original_report_is_found_when_another_workspace_tab_is_open(self):
        markup = report(products=[SKU])
        context, original = self.page(markup)
        home = context.new_page()
        home.goto(CREATOR_HOME)
        home.set_content("<h1>达人首页</h1>")
        result = verified_profile(context, FixtureBrowser(self.browser, markup), SKU, {})
        self.assertEqual(result["productId"], SKU)
        self.assertEqual(result["reportUrl"], ROUTE)
        self.assertEqual(context.pages, [original, home])

    def settlement_fixture(self):
        rows = "".join(f"<tr><td>{i}</td><td><a href='https://www.douyin.com/video/{7000+i}'>视频{i}</a></td>"
                       "<td>1千+</td></tr>" for i in range(1, 11))
        return ("<button role='tab' id='ct' aria-selected='true'>带货内容</button>"
                "<section role='tabpanel' aria-labelledby='ct'><label><input type='radio' checked>近30天</label>"
                "<table><thead><tr><th>结算金额排名</th><th>视频信息</th><th>本品结算金额</th></tr></thead>"
                "<tbody>" + rows + "</tbody></table></section>")

    def test_known_promotion_opens_in_the_same_verified_creator_window(self):
        menus = ("首页", "经营", "选品", "创作", "营销", "体验")
        home = "<nav>" + "".join(f"<a role='menuitem'>{m}</a>" for m in menus) + "</nav><b>达人</b><h2>经营数据</h2>"
        context, page = self.page(home, CREATOR_HOME)
        context.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=self.settlement_fixture()))
        result = verified_profile(context, self.browser, SKU, {}, "123456")
        self.assertEqual(result["rankingMetric"], "settlement")
        self.assertEqual(len(result["rows"]), 10)
        self.assertTrue(page.url.endswith("merch-promoting?id=123456"))
        self.assertEqual(context.pages, [page])

    def test_automatic_gmv_read_opens_the_product_and_selects_its_recent_period_and_sort(self):
        today = datetime.now(timezone(timedelta(hours=8))).date()
        start = today - timedelta(days=29)
        home = "<nav><a>商品管理</a><a>订单管理</a></nav>"
        context, page = self.page(home, CREATOR_HOME)
        rows = "".join(f"<tr><td>{500-i}</td><td><a href='https://www.douyin.com/video/{7000+i}'>视频{i}</a></td>"
                       f"<td>{SKU}</td></tr>" for i in range(1, 11))
        markup = ("<button role='tab' id='ct' aria-selected='true'>带货内容</button>"
                  "<section role='tabpanel' aria-labelledby='ct'><span id='range'>统计期间：2025-01-01 至 2025-01-07</span>"
                  f"<button onclick=\"document.querySelector('#range').textContent='统计期间：{start} 至 {today}'\">近30天</button>"
                  "<table><thead><tr><th aria-sort='none' onclick=\"this.setAttribute('aria-sort','descending')\">"
                  "成交金额（元）</th><th>作品</th><th>商品ID</th></tr></thead>" + f"<tbody>{rows}</tbody></table></section>")
        context.route("**/*", lambda route: route.fulfill(content_type="text/html; charset=utf-8", body=markup))
        self.assertIs(authenticated_page(context), page)
        result = verified_profile(context, self.browser, SKU, {}, "123456", snapshot_only=True,
                                  ranking_metric="gmv", automatic_page=page)
        self.assertEqual((result["periodStart"], result["periodEnd"]), (start.isoformat(), today.isoformat()))
        self.assertEqual([row["sourceRank"] for row in result["rows"]], list(range(1, 11)))
        self.assertEqual(context.pages, [page])

    def test_automatic_gmv_finds_the_product_in_the_official_catalog_without_a_promotion_id(self):
        catalog = "https://buyin.jinritemai.com/dashboard/merch-picking-library"
        detail = catalog + "/merch-promoting?id="
        home = f"<nav><a href='{catalog}'>选品广场</a></nav>"
        context, page = self.page(home, CREATOR_HOME)
        today = datetime.now(timezone(timedelta(hours=8))).date()
        start = today - timedelta(days=29)
        catalog_markup = ("<h1>选品广场</h1><form><input aria-label='搜索商品' name='query'><button>搜索</button></form>"
                          f"<article><p data-product-id='99999'>同名商品</p><a href='{detail}999'>推广详情</a></article>"
                          f"<article><p>商品ID：{SKU}</p><a href='{detail}812'>推广详情</a></article>")
        rows = "".join(f"<tr><td>{700-i}</td><td><a href='https://www.douyin.com/video/{7000+i}'>作品{i}</a></td>"
                       f"<td>{SKU}</td></tr>" for i in range(1, 11))
        official_report = ("<button role='tab' id='ct' aria-selected='true'>带货内容</button>"
                           f"<section role='tabpanel' aria-labelledby='ct'><span>统计期间：{start} 至 {today}</span>"
                           "<table><thead><tr><th aria-sort='descending'>成交金额（元）</th><th>作品</th>"
                           f"<th>商品ID</th></tr></thead><tbody>{rows}</tbody></table></section>")
        visited = []

        def route_catalog(route):
            url = route.request.url
            visited.append(url)
            if url == detail + "812":
                markup = official_report
            elif url.startswith(catalog + "?query="):
                markup = catalog_markup
            else:
                markup = "<h1>选品广场</h1><form><input placeholder='搜索商品' name='query'><button>搜索</button></form>"
            route.fulfill(content_type="text/html; charset=utf-8", body=markup)

        context.route(re.compile(re.escape(catalog)), route_catalog)
        result = verified_profile(context, self.browser, SKU, {}, snapshot_only=True, ranking_metric="gmv",
                                  automatic_page=page)
        self.assertEqual((result["productId"], len(result["rows"])), (SKU, 10))
        self.assertIn(catalog + f"?query={SKU}", visited)
        self.assertNotIn(detail + "999", visited)
        self.assertEqual(page.url, detail + "812")

    def test_official_catalog_tries_saved_name_but_rejects_a_different_product(self):
        from buyin_catalog import open_catalog_product

        catalog = "https://buyin.jinritemai.com/dashboard/merch-picking-library"
        detail = catalog + "/merch-promoting?id=999"
        context, page = self.page("<form><input placeholder='搜索商品' name='query'><button>搜索</button></form>", catalog)
        visited = []

        def route_catalog(route):
            visited.append(route.request.url)
            route.fulfill(content_type="text/html; charset=utf-8", body=(
                "<form><input placeholder='搜索商品' name='query'><button>搜索</button></form>"
                f"<article data-product-id='99999'><a href='{detail}'>同名商品</a></article>"))

        context.route(re.compile(re.escape(catalog)), route_catalog)
        with self.assertRaisesRegex(NeedsPage, "唯一商品"):
            open_catalog_product(page, SKU, "同名商品")
        self.assertTrue(any("%E5%90%8C%E5%90%8D%E5%95%86%E5%93%81" in url for url in visited))
        self.assertNotIn(detail, visited)

    def test_catalog_switches_products_when_the_creator_menu_has_no_clickable_entry(self):
        from buyin_catalog import open_catalog_product

        catalog = "https://buyin.jinritemai.com/dashboard/merch-picking-library"
        detail = catalog + "/merch-promoting?id="
        second_sku = "7366043948765230275"
        context, page = self.page("<nav><a>首页</a><a>选品</a></nav><div><span>选品广场</span></div>", CREATOR_HOME)
        search = "<form><input placeholder='输入商品名称/ID/链接' name='query'><button>搜索</button></form>"

        def route_catalog(route):
            url = route.request.url
            if url.startswith(detail):
                markup = "<h1>商品推广详情</h1>"
            elif "?query=" in url:
                first = f"<article data-product-id='{SKU}'><a href='{detail}812'>商品详情</a></article>"
                second = f"<article data-product-id='{second_sku}'><a href='{detail}813'>商品详情</a></article>"
                markup = search + first + (second if url.endswith(second_sku) else "")
            else:
                markup = search
            route.fulfill(content_type="text/html; charset=utf-8", body=markup)

        context.route(re.compile(re.escape(catalog)), route_catalog)
        for sku, promotion in ((SKU, "812"), (second_sku, "813")):
            result_page, result_promotion = open_catalog_product(page, sku)
            self.assertIs(result_page, page)
            self.assertEqual(result_promotion, promotion)
            self.assertEqual(page.url, detail + promotion)

    def test_catalog_reports_the_official_network_error_before_trying_another_query(self):
        from buyin_catalog import open_catalog_product

        catalog = "https://buyin.jinritemai.com/dashboard/merch-picking-library"
        endpoint = "https://buyin.jinritemai.com/pc/selection/common/material_list"
        context, page = self.page(
            "<input placeholder='输入商品名称/ID/链接'><button onclick=\"fetch('/pc/selection/common/material_list')\">搜索</button>",
            catalog,
        )
        calls = []

        def unavailable(route):
            calls.append(route.request.url)
            route.fulfill(json={"code": 11001, "msg": "当前网络不稳定，请稍后再试"})

        context.route(endpoint, unavailable)
        with self.assertRaisesRegex(NeedsPage, "网络不稳定"):
            open_catalog_product(page, SKU, "本期商品")
        self.assertEqual(calls, [endpoint])

    def test_confirmation_waits_for_official_content_to_render(self):
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        markup = "<div id='root'></div><script>setTimeout(()=>root.innerHTML=" + json.dumps(self.settlement_fixture()) + ",500)</script>"
        context, page = self.page(markup, url)
        result = verified_profile(context, self.browser, SKU, {}, "123456")
        self.assertEqual(len(result["rows"]), 10)
        self.assertEqual(context.pages, [page])

    def test_gmv_read_reports_a_settlement_only_page_without_collecting_its_rows(self):
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        context, _ = self.page(self.settlement_fixture(), url)
        with patch("buyin_settlement.settlement_snapshot", side_effect=AssertionError("Do not collect the wrong ranking")):
            with self.assertRaisesRegex(NeedsPage, "本品结算金额.*成交金额"):
                verified_profile(context, self.browser, SKU, {}, "123456", snapshot_only=True, ranking_metric="gmv")

    def test_visible_content_pane_waits_for_its_delayed_table(self):
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        content = self.settlement_fixture().split("aria-labelledby='ct'>", 1)[1].removesuffix("</section>")
        markup = ("<button role='tab' id='ct' aria-selected='true'>带货内容</button>"
                  "<section role='tabpanel' aria-labelledby='ct' id='pane'>正在加载…</section>"
                  "<script>setTimeout(()=>pane.innerHTML=" + json.dumps(content) + ",1500)</script>")
        context, page = self.page(markup, url)
        result = verified_profile(context, self.browser, SKU, {}, "123456")
        self.assertEqual(len(result["rows"]), 10)
        self.assertEqual(context.pages, [page])

    def test_verified_promotion_restores_saved_login_without_a_creator_bookmark(self):
        context, page = self.page(self.settlement_fixture())
        self.assertFalse(open_start_page(page, False, "123456"))
        self.assertTrue(page.url.endswith("merch-promoting?id=123456"))
        self.assertEqual(context.pages, [page])

    def test_product_content_can_establish_workspace_when_home_menus_are_absent(self):
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        markup = self.settlement_fixture().replace("aria-selected='true'", "aria-selected='false' onclick=\"pane.hidden=false;this.setAttribute('aria-selected','true')\"")
        markup = markup.replace("<section role='tabpanel'", "<section id='pane' hidden role='tabpanel'")
        context, page = self.page(markup, url)
        self.assertIs(setup_browser.report_account(context, None, SKU, "123456"), page)

    def test_logout_notice_during_table_loading_prevents_cached_rows_from_binding(self):
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        content = self.settlement_fixture().split("aria-labelledby='ct'>", 1)[1].removesuffix("</section>")
        markup = ("<button role='tab' id='ct' aria-selected='true'>带货内容</button>"
                  "<div id='notice'></div><section role='tabpanel' aria-labelledby='ct' id='pane'>正在加载…</section>"
                  "<script>setTimeout(()=>notice.textContent='用户未登录',200);setTimeout(()=>pane.innerHTML="
                  + json.dumps(content) + ",800)</script>")
        _, page = self.page(markup, url)
        with self.assertRaisesRegex(NeedsPage, "登录"):
            verified_profile(page.context, self.browser, SKU, {}, "123456")

    def test_gmv_table_with_per_row_reference_requires_every_row_to_match(self):
        _, page = self.page(report(products=[SKU, SKU]))
        self.assertIsNotNone(scoped_gmv_table(page, SKU))
        for unknown in ("", "12345", "同名商品"):
            page.set_content(report(products=[SKU, unknown]))
            self.assertIsNone(scoped_gmv_table(page, SKU))

    def test_checked_selector_uses_displayed_identity_and_current_report_header(self):
        _, page = self.page(report("<label for='sku'>选择商品</label><select id='sku'>"
                                   "<option>商品ID：888</option><option selected>商品ID：84711</option></select>"))
        self.assertIsNotNone(scoped_gmv_table(page, SKU))
        page.locator("select").select_option(index=0)
        self.assertIsNone(scoped_gmv_table(page, SKU))
        page.set_content(report("<header><h2>带货视频榜单</h2><span>商品编号：84711</span></header>"))
        self.assertIsNotNone(scoped_gmv_table(page, SKU))

    def test_spa_losing_its_selection_on_reopen_keeps_original_tab(self):
        context, page = self.page(report(products=[SKU]))
        with patch("buyin_setup_browser.REPLAY_WAIT_SECONDS", 0), self.assertRaisesRegex(NeedsPage, "不能还原"):
            verified_profile(context, FixtureBrowser(self.browser, report(products=["123"])), SKU,
                             {"cookies": [], "origins": []})
        self.assertFalse(page.is_closed())
        self.assertEqual(verify_report(page, SKU)["mode"], "product")

    def test_live_report_captures_ten_real_row_values_without_replay_or_description_column(self):
        context,_=self.page(paged_snapshot())
        with patch("buyin_setup_browser.REPLAY_WAIT_SECONDS",0):
            result=verified_profile(context,FixtureBrowser(self.browser,report(products=["123"])),SKU,{"cookies":[],"origins":[]})
        self.assertEqual(result["mode"],"snapshot")
        self.assertEqual((result["periodStart"],result["periodEnd"]),("2026-11-01","2026-11-30"))
        self.assertEqual([r["sourceRank"] for r in result["rows"]],list(range(1,11)))
        self.assertEqual([r["gmv"] for r in result["rows"]],[str(200-i)+".25" for i in range(1,11)])
        self.assertTrue(all(r["description"]=="" for r in result["rows"]))

    def test_complete_original_report_does_not_clone_the_logged_in_browser(self):
        class OriginalOnly:
            def new_context(self, **kwargs):
                raise AssertionError("A complete original report must not migrate its login into another context")
        context, _ = self.page(paged_snapshot())
        result = verified_profile(context, OriginalOnly(), SKU, {})
        self.assertEqual(result["mode"], "snapshot")
        self.assertEqual(len(result["rows"]), 10)

    def test_persistent_window_keeps_incomplete_report_in_place_without_replaying_login(self):
        class OriginalOnly:
            def new_context(self, **kwargs):
                raise AssertionError("The live authorization must remain in its original window")
        context, page = self.page(report(products=[SKU]))
        with self.assertRaises(NeedsPage):
            verified_profile(context, OriginalOnly(), SKU, {}, snapshot_only=True)
        self.assertFalse(page.is_closed())

    def test_snapshot_rejects_other_product_changed_period_and_own_account(self):
        from buyin import ReportUnavailable,snapshot_report
        for body in (paged_snapshot(next_sku="987"),paged_snapshot(next_period="2026-12-01"),paged_snapshot(own=True)):
            with self.subTest(body=body[:85]):
                _,page=self.page(body)
                with self.assertRaises((ReportUnavailable,NeedsPage)):
                    snapshot_report(page,verify_report(page,SKU))

    def test_snapshot_period_can_use_the_labeled_from_and_to_controls(self):
        from buyin import current_period
        header='<label>统计日期</label><input placeholder="开始日期" value="2026-11-01"><input placeholder="结束日期" value="2026-11-30">'
        _,page=self.page(report(header=header,products=[SKU]))
        self.assertEqual(current_period(page,SKU),{"periodStart":"2026-11-01","periodEnd":"2026-11-30"})

    def test_verified_promotion_retains_settlement_bands_and_only_exact_gmv(self):
        from buyin import ReportUnavailable
        from buyin_settlement import settlement_snapshot
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        rows = "".join(f"<tr><td><a href='https://www.douyin.com/video/{9000+i}'>视频{i}</a></td>"
                       f"<td>1万~2万</td><td>100+</td><td>{'￥123.45' if i == 3 else '100+'}</td></tr>"
                       for i in range(10))
        markup = ("<section><span>统计日期：2026-11-01 至 2026-11-30</span><table><thead><tr>"
                  "<th>视频信息</th><th aria-sort='descending'>本品结算金额</th><th>本品销量</th>"
                  "<th>成交金额</th></tr></thead><tbody>" + rows + "</tbody></table></section>")
        context, page = self.page(markup, url)
        captured = verified_profile(context, self.browser, SKU, {}, "123456")
        self.assertEqual([r["settlementRank"] for r in captured["rows"]], list(range(1, 11)))
        self.assertEqual(captured["rows"][0]["settlementAmountText"], "1万~2万")
        self.assertEqual(captured["rows"][0]["salesVolumeText"], "100+")
        self.assertEqual([r["gmv"] for r in captured["rows"] if "gmv" in r], ["123.45"])
        labels = "<label><input type='radio'>近7天</label><label><input type='radio' checked>近30天</label>"
        page.set_content(markup.replace("统计日期：2026-11-01 至 2026-11-30", labels))
        relative = settlement_snapshot(page, SKU, "123456")
        self.assertEqual(relative["periodLabel"], "近30天")
        self.assertRegex(relative["observedOn"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertNotIn("periodStart", relative)
        official_row = ("视频原始文案 视频发布时间 2026/10/26"
                        "<button onclick=\"window.open('https://www.douyin.com/video/9000','_blank')\">视频详情</button>")
        page.set_content(markup.replace("<a href='https://www.douyin.com/video/9000'>视频0</a>", official_row))
        with_detail = settlement_snapshot(page, SKU, "123456")
        self.assertEqual(with_detail["rows"][0]["url"], "https://www.douyin.com/video/9000")
        self.assertEqual(context.pages, [page])
        for changed, promotion in ((markup, "654321"), (markup.replace("11-30", "11-07"), "123456"),
                                   (markup.replace("9001", "9002"), "123456"),
                                   (markup.replace("统计日期：2026-11-01 至 2026-11-30", "近7天 近30天"), "123456"),
                                   (markup.replace("aria-sort='descending'", ""), "123456")):
            page.set_content(changed)
            with self.assertRaises(ReportUnavailable):
                settlement_snapshot(page, SKU, promotion)

    def test_contradictory_url_or_table_scope_does_not_bind(self):
        _, page = self.page(report(caption=f"<caption>商品ID：{SKU}</caption>"),
                            "https://buyin.jinritemai.com/videos?productId=999")
        with self.assertRaises(NeedsPage):
            verify_report(page, SKU)
        page.goto("https://buyin.jinritemai.com/videos?productId=" + SKU)
        self.assertEqual(verify_report(page, SKU)["mode"], "template")
        page.set_content(report(caption="<caption>商品编号：999</caption>"))
        self.assertIsNone(scoped_gmv_table(page, SKU))

    def test_official_content_switches_card_view_to_ranked_list_and_opens_video_actions(self):
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        rows = "".join(f"<tr><td>本商品原文{i} 视频发布时间 2026/11/01</td><td>1千+</td><td>2万+</td>"
                       f"<td><button onclick=\"window.open('https://www.douyin.com/video/{7000+i}')\">视频详情</button>"
                       f"</td></tr>" for i in range(10))
        markup = ('<button id="ct" role="tab" aria-selected="false">带货内容</button>'
                  '<section hidden id="pane" role="tabpanel" aria-labelledby="ct"><button id="vid">视频</button>'
                  '<span id="month">近30天</span><button class="card__listIcon_a" onclick="lst.hidden=false">列表</button>'
                  '<table id="lst" hidden><thead><tr><th>视频信息</th><th>销量</th>'
                  '<th aria-sort="descending">结算金额</th><th>操作</th></tr></thead><tbody>' + rows + '</tbody></table></section>'
                  '<script>ct.onclick=()=>{pane.hidden=false;ct.setAttribute("aria-selected","true")};'
                  'vid.onclick=()=>vid.className="active";month.onclick=()=>month.className="activeItem"</script>')
        context, page = self.page(markup, url)
        result = verified_profile(context, self.browser, SKU, {}, "123456")
        self.assertEqual(result["periodLabel"], "近30天")
        self.assertEqual(len(result["rows"]), 10)
        self.assertEqual(result["rows"][-1]["description"], "本商品原文9")
        self.assertEqual(result["rows"][-1]["url"], "https://www.douyin.com/video/7009")
        self.assertEqual(context.pages, [page])

    def test_first_page_source_rows_keep_missing_public_links_and_reject_duplicates(self):
        from buyin import ReportUnavailable
        from buyin_settlement import settlement_snapshot
        url = "https://buyin.jinritemai.com/dashboard/merch-picking-library/merch-promoting?id=123456"
        rows = "".join(f"<tr><td>官方完整描述 视频发布时间 2026/11/23</td><td>作者{i}</td><td>100+</td>"
                       "<td>1万+</td></tr>" for i in range(10))
        html = ("<section><label><input type='radio' checked>近30天</label><table><thead><tr>"
                "<th>视频信息</th><th>带货达人</th><th>销量</th><th aria-sort='descending'>结算金额</th>"
                "</tr></thead><tbody>" + rows + "</tbody></table></section>")
        _, page = self.page(html, url)
        snapshot = settlement_snapshot(page, SKU, "123456")
        self.assertEqual(snapshot["evidenceType"], "official_report_rows")
        self.assertTrue(all(row["url"] is None and row["description"] == "官方完整描述" for row in snapshot["rows"]))
        self.assertEqual(snapshot["rows"][9]["author"], "作者9")
        for bad in (html.replace("作者9", "作者0"), html.replace("发布时间", "没有日期"),
                    html + "<span aria-current='page'>2</span>"):
            page.set_content(bad)
            with self.assertRaises(ReportUnavailable):
                settlement_snapshot(page, SKU, "123456")

    def test_other_panels_recommendations_search_hidden_ids_and_untrusted_links_are_excluded(self):
        _, page = self.page(report())
        for header in [f"<aside>当前商品：{SKU}</aside>", f"<div hidden><span>当前商品：{SKU}</span></div>",
                       f"<a href='{LINK}{SKU}'>推荐商品</a>", f"<label>搜索商品 <input value='{SKU}'></label>",
                       f"<section><span>已选商品：{SKU}</span></section>",
                       f"<div><b>当前商品：</b><a href='https://example.test/product/{SKU}'>详情</a></div>"]:
            with self.subTest(header=header):
                page.set_content(report(header))
                self.assertIsNone(scoped_gmv_table(page, SKU))
        page.set_content(report(products=[SKU], video="https://douyin.com.example.test/video/123"))
        self.assertIsNone(scoped_gmv_table(page, SKU))

    def test_visible_login_is_distinct_from_report_and_visitor_pages(self):
        context, page = self.page("<nav><a>商品管理</a><a>带货数据</a></nav>")
        self.assertIs(authenticated_page(context), page)
        with self.assertRaises(NeedsPage):
            verify_report(page, SKU)
        page.goto(HOME)
        with self.assertRaises(NeedsPage):
            authenticated_page(context)

    def test_creator_dashboard_of_actual_shape_auto_saves_login_without_binding(self):
        menu = ("首页", "经营", "选品", "创作", "营销", "体验", "成长", "数据", "财账", "关联平台")
        markup = "<nav role='menu'>" + "".join(f"<a role='menuitem'>{item}</a>" for item in menu) + "</nav>"
        inner = "<b>达人</b><h2>经营数据</h2><a>商品管理</a>"
        context, page = self.page(markup + inner, CREATOR_HOME + "?from=test-only")
        self.assertIs(authenticated_page(context), page)
        with tempfile.TemporaryDirectory() as temp:
            path, run = Path(temp), "3" * 32
            state = {"actor": "manager-a", "runId": run, "sku": SKU, "status": "waiting",
                     "heartbeat": store.time.time()}
            store.save(path, state)
            observe_login(context, path, state)
            self.assertIsNone(store.login_file(path, state["actor"]))
            page.evaluate("localStorage.setItem('login_token', 'offline-fixture-only')")
            observe_login(context, path, state)
            self.assertTrue(store.read(path)["loginVerified"])
            self.assertIsNotNone(store.login_file(path, state["actor"]))
            self.assertTrue(store.login_entry(path, state["actor"])[1])
            self.assertNotIn("from=", (path/"login.json").read_text())
            self.assertFalse(open_start_page(page, store.login_entry(path, state["actor"])[1]))
            self.assertEqual(page.url, CREATOR_HOME)
            self.assertEqual(store.read(path)["status"], "waiting")
            self.assertFalse((path/"active.json").exists())
            with patch.object(store, "save_login") as write:
                observe_login(context, path, store.read(path))
                write.assert_not_called()
            page.set_content("<div role='alert'>登录已过期，请重新登录。</div>")
            observe_login(context, path, store.read(path))
            self.assertFalse(store.read(path)["loginVerified"])
            self.assertIsNone(store.login_file(path, state["actor"]))
            self.assertFalse(store.login_entry(path, state["actor"])[1])
        for html in (markup, inner, markup + "<h2>新闻热点</h2>"):
            page.set_content(html)
            with self.assertRaises(NeedsPage):
                authenticated_page(context)

    def test_current_creator_home_recognizes_rendered_account_data_without_menuitem_roles(self):
        menus = ("首页", "经营", "选品", "创作", "营销", "体验")
        navigation = "<header>" + "".join(f"<a>{name}</a>" for name in menus) + "</header>"
        context, page = self.page(navigation + "<h2>经营数据</h2>", CREATOR_HOME)
        with self.assertRaises(NeedsPage):
            authenticated_page(context)

        page.set_content(navigation + "<h2>经营数据</h2><section>"
                         "<div>结算有效成交金额 <a>详情</a></div>"
                         "<div>结算有效成交订单量 <a>详情</a></div></section>")
        self.assertIs(authenticated_page(context), page)

    def test_restored_creator_entry_falls_back_to_fixed_role_selector_when_expired_or_noncreator(self):
        with patch("buyin_setup_browser.LANDING_WAIT_SECONDS", 0):
            for markup, expired in [("<div>登录已过期，请重新登录。</div>", True),
                                    ("<h1>商家工作台</h1><a>商品管理</a>", False)]:
                _, page = self.page(markup)
                self.assertEqual(open_start_page(page, True), expired)
                self.assertEqual(page.url, HOME)
            self.assertFalse(open_start_page(page, False))
            self.assertEqual(page.url, HOME)


class LoginHandoff(unittest.TestCase):
    def test_shared_machine_preserves_separate_operator_sessions_and_previous_single_pointer(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            first, second = "1" * 32, "2" * 32
            # Previous release only had the latest operator pointer, without a per-actor index.
            (path/"sessions"/first).mkdir(parents=True)
            (path/"sessions"/first/"storage-state.json").write_text('{"fixture":true}', encoding="utf8")
            (path/"login.json").write_text(json.dumps({"profile":first, "actor":"manager-a"}), encoding="utf8")
            store.save(path, {"actor":"manager-b","runId":second,"sku":SKU,"status":"waiting","heartbeat":store.time.time()})
            self.assertTrue(store.save_login(path, second, {"cookies":[],"origins":[]}, waiting=True))
            self.assertEqual(store.login_file(path,"manager-b").parent.name,second)
            self.assertEqual(store.login_file(path,"manager-a").parent.name,first)
            self.assertFalse(store.login_entry(path,"manager-a")[1])
            self.assertIsNone(store.login_file(path,"someone-else"))
            store.mark_login_expired(path,second)
            self.assertIsNone(store.login_file(path,"manager-b"))
            self.assertEqual(store.login_file(path,"manager-a").parent.name,first)

    def test_only_legacy_ready_profile_owned_by_same_run_can_be_adopted(self):
        with tempfile.TemporaryDirectory() as temp:
            path, run = Path(temp), "b"*32
            base = path/"profiles"/run
            base.mkdir(parents=True)
            (base/"report-url.txt").write_text("fixture",encoding="utf8")
            (base/"storage-state.json").write_text("unread opaque fixture",encoding="utf8")
            state = {"actor":"legacy-user", "runId":run, "status":"ready"}
            store.put(path/"active.json",json.dumps({"profile":"d"*32}))
            with store.lock(path):
                self.assertFalse(store.adopt_legacy_login(path,state))
                store.put(path/"active.json",json.dumps({"profile":run}))
                self.assertFalse(store.adopt_legacy_login(path,{**state,"status":"waiting"}))
                self.assertFalse(store.adopt_legacy_login(path,{**state,"protocol":2}))
                self.assertTrue(store.adopt_legacy_login(path,state))
                self.assertFalse(store.adopt_legacy_login(path,state))
            self.assertEqual(store.login_file(path,"legacy-user"),base/"storage-state.json")
            self.assertFalse(store.login_entry(path,"legacy-user")[1])
            self.assertIsNone(store.login_file(path,"other"))

    def test_confirmed_login_can_be_reused_only_by_its_owner_and_never_activates_report(self):
        with tempfile.TemporaryDirectory() as temp:
            path, run = Path(temp), "a"*32
            state = {"actor": "creator", "runId": run, "sku": SKU, "status": "checking",
                     "heartbeat": store.time.time()}
            store.save(path, state)
            self.assertTrue(store.save_login(path, run, {"cookies": [], "origins": []}))
            self.assertFalse((path / "active.json").exists())
            self.assertIsNotNone(store.login_file(path, "creator"))
            self.assertIsNone(store.login_file(path, "other"))
            self.assertTrue(store.read(path)["loginVerified"])
            self.assertFalse(store.publish(path, run, {"mode": "product", "productId": "999", "reportUrl": ROUTE}, {}))
            scope = {"mode": "product", "productId": SKU, "reportUrl": ROUTE}
            self.assertTrue(store.publish(path, run, scope, {"cookies": [], "origins": []}))
            installed = path / "profiles" / run
            self.assertEqual(json.loads((installed / "report-binding.json").read_text()), scope)
            self.assertFalse((installed / "report-url.txt").exists())
            self.assertTrue(store.read(path)["reportBound"])
            self.assertFalse(store.save_login(path, run, {}))


if __name__ == "__main__":
    unittest.main()
