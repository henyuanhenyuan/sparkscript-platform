"""An isolated, user-operated browser for the official Buyin login and video GMV report."""
import json
import math
import os
import re
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from filelock import FileLock, Timeout

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from app.core import buyin_remote, buyin_setup_store as store
from app.core import buyin_product_entry
from buyin_browser import launch_options
from buyin_page_status import MESSAGES, PUBLIC_CREATOR_HOST, OfficialPages, observe as observe_page
from buyin_scope import BUYIN, LOGIN_PATH, NeedsPage, host, verify_report
from buyin_session import (
    ORIGIN, SSO_HOST, SSO_ORIGIN, capture as capture_session, needs_temporary_import, open_profile, profile_path,
    restore as restore_session, reusable_cookie,
)

HOME = "https://buyin.jinritemai.com/mpa/account/roles-select"
CREATOR_HOME = "https://buyin.jinritemai.com/dashboard"
LANDING_WAIT_SECONDS = 8
REPLAY_WAIT_SECONDS = 12
LOGIN_CHECK_INTERVAL = 12

LOGIN_HOSTS = {PUBLIC_CREATOR_HOST,"www.douyinec.com","douyinec.com","passport.douyinec.com","sso.douyin.com","open.douyin.com",
               "passport.douyin.com","www.douyin.com","sso.jinritemai.com","passport.jinritemai.com",
               "verify.zijieapi.com","verify.bytedance.com","verify.snssdk.com", SSO_HOST}

AUTH_NAME = re.compile(r"session|^sid(?:_|$)|sso|passport.*auth|(?:access|auth).*token|login.*(?:token|info|status)", re.I)
QR_MEDIA = (
    "img[alt*='二维码'], img[alt*='qr code' i], img[src*='qrcode' i], "
    "img[class*='qrcode' i], canvas[class*='qrcode' i], "
    ":is([class*='qrcode' i], [class*='qr-code' i], [class*='qr_code' i]) :is(img, canvas)"
)


def permitted(url):
    return url == "about:blank" or host(url) in LOGIN_HOSTS | {BUYIN}


def buyin_storage(state):
    now = time.time()
    cookies = [cookie for cookie in state.get("cookies", []) if reusable_cookie(cookie, now)]
    origins = [origin for origin in state.get("origins", [])
               if host(origin.get("origin")) in {BUYIN, SSO_HOST} and (origin.get("localStorage") or origin.get("indexedDB"))]
    if not any(AUTH_NAME.search(c["name"]) for c in cookies) and not any(
            AUTH_NAME.search(v["name"]) and v.get("value") for o in origins for v in o.get("localStorage", [])):
        raise NeedsPage("尚未发现可复用的百应登录状态，请在本机官方工作台完成登录。")
    return {"cookies":cookies,"origins":origins}


def restrict(context):
    # Apply before site scripts, including popups. Let the official site manage its
    # embedded QR sign-in, verification frames and network traffic normally.
    allowed=json.dumps(sorted(LOGIN_HOSTS|{BUYIN}))
    context.add_init_script("if(window.top===window.self && location.href!=='about:blank' && "
        "location.protocol!=='chrome-error:' && !(location.protocol==='https:' && !location.username && "
        "!location.password && (!location.port || location.port==='443') && "+allowed+".includes(location.hostname))) "
        "{window.stop();location.replace("+json.dumps(HOME)+");}")


def restrict_remote_navigation(context):
    from playwright.sync_api import Error

    def guard(route):
        request = route.request
        if request.is_navigation_request():
            try:
                top = request.frame.parent_frame is None
            except Error:
                top = True
            if top and not permitted(request.url):
                route.abort()
                return
        route.continue_()

    context.route("**/*", guard)


def scan_region(page):
    from playwright.sync_api import Error

    width, height = buyin_remote.WIDTH, buyin_remote.HEIGHT
    for frame in page.frames:
        if not permitted(frame.url) or frame.url == "about:blank":
            continue
        for candidate in frame.locator(QR_MEDIA).all()[:8]:
            try:
                box = candidate.bounding_box(timeout=250)
            except Error:
                continue
            if not box:
                continue
            x, y, size_x, size_y = box["x"], box["y"], box["width"], box["height"]
            if (not 96 <= size_x <= 360 or not 96 <= size_y <= 360 or not .8 <= size_x / size_y <= 1.25
                    or x < 0 or y < 0 or x + size_x > width or y + size_y > height):
                continue
            left, top = max(0, math.floor(x) - 70), max(0, math.floor(y) - 60)
            right, bottom = min(width, math.ceil(x + size_x) + 70), min(height, math.ceil(y + size_y) + 100)
            return left, top, right - left, bottom - top
    return None


def remote_screen(context, folder, state, last_frame):
    from playwright.sync_api import Error

    run_id = state["runId"]
    if time.time() - state.get("remoteViewedAt", 0) > buyin_remote.VIEW_TTL:
        if last_frame:
            buyin_remote.frame_path(folder, run_id).unlink(missing_ok=True)
        return 0
    page = next((candidate for candidate in reversed(context.pages) if permitted(candidate.url)), None)
    if page is None:
        return last_frame
    command = buyin_remote.take_input(folder, run_id) if state.get("remoteInput") else None
    if not command and time.monotonic() - last_frame < .9:
        return last_frame
    try:
        if command and page.url != "about:blank":
            kind = command["kind"]
            if kind == "click":
                page.mouse.click(command["x"], command["y"])
            elif kind == "scroll":
                page.mouse.move(buyin_remote.WIDTH // 2, buyin_remote.HEIGHT // 2)
                page.mouse.wheel(0, command["y"])
            elif kind == "key":
                page.keyboard.press(command["value"])
            elif kind == "text":
                page.keyboard.insert_text(command["value"])
        region = (
            scan_region(page) if state.get("workbenchSession") and not state.get("loginVerified")
            and not state.get("pageIssue") else None
        )
        clip = {"clip": dict(zip(("x", "y", "width", "height"), region, strict=True))} if region else {}
        content = page.screenshot(type="jpeg", quality=90 if region else 65, timeout=2500, scale="css", **clip)
        buyin_remote.save_frame(folder, run_id, content, region=region)
    except Error:
        pass  # A role selection can close or replace the current page.
    return time.monotonic()


def workspace_pages(context):
    return [page for page in reversed(context.pages)
            if host(page.url) == BUYIN and not LOGIN_PATH.search(urlsplit(page.url).path + urlsplit(page.url).fragment)]


def creator_dashboard(page, *, require_creator=False):
    if host(page.url) != BUYIN or urlsplit(page.url).path.rstrip("/") != "/dashboard":
        return False
    expected = ("首页", "经营", "选品", "创作", "营销", "体验", "成长", "数据", "财账", "关联平台")
    def visible(locator):
        return any(item.is_visible() for item in locator.all())
    if not visible(page.get_by_text("经营数据", exact=True)):
        return False
    menu = sum(visible(page.get_by_role("menuitem", name=name, exact=True)) for name in expected)
    if menu >= 5 and (visible(page.get_by_text("达人", exact=True))
                      or not require_creator and visible(page.get_by_text("商品管理", exact=True))):
        return True
    # The current creator homepage uses ordinary navigation links. The two
    # account-only settlement tiles distinguish it from the public visitor shell.
    tiles = ("结算有效成交金额", "结算有效成交订单量")
    return (all(visible(page.get_by_text(re.compile(r"^" + label + r"(?:\s*详情)?$"))) for label in tiles)
            and sum(visible(page.get_by_text(name, exact=True)) for name in expected) >= 5)


def creator_role(page):
    return creator_dashboard(page, require_creator=True)


def open_start_page(page, creator, promotion_id=None):
    """Restore a saved session at its verified product entry or fixed official role entry."""
    from playwright.sync_api import Error
    promotion = buyin_product_entry.promotion_page(promotion_id)
    if promotion:
        # A login saved from a product tab may have no creator-home bookmark.
        # The bound promotion is an entry point; its account and rows are still
        # verified independently before any report is published.
        page.goto(promotion, wait_until="domcontentloaded", timeout=20000)
        return login_expired(page.context)
    expired = False
    if creator:
        try:
            page.goto(CREATOR_HOME, wait_until="domcontentloaded", timeout=15000)
            deadline = time.monotonic() + LANDING_WAIT_SECONDS
            while host(page.url) == BUYIN and urlsplit(page.url).path.rstrip("/") == "/dashboard":
                if login_expired(page.context):
                    expired = True
                    break
                if creator_role(page):
                    return False
                if time.monotonic() >= deadline:
                    break
                page.wait_for_timeout(300)
            expired = expired or login_expired(page.context)
        except Error:
            pass
    if page.url != HOME:
        page.goto(HOME, wait_until="commit", timeout=15000)
    return expired


def authenticated_page(context, monitor=None):
    """Require an official authenticated workspace landmark, never just a visitor cookie."""
    for page in workspace_pages(context):
        if monitor and monitor.is_authenticated(page):
            return page
        if creator_dashboard(page):
            return page
        if page.get_by_text(re.compile(r"^(退出登录|退出当前账号|切换账号)$")).first.is_visible():
            return page
        if page.locator('table,[role="table"],[role="grid"]').filter(has_text=re.compile("GMV|成交金额|支付金额|结算金额")).first.is_visible():
            return page
        landmarks = ("商品管理", "带货数据", "我的合作", "订单管理", "选品广场", "数据中心", "内容管理", "佣金收入", "我的橱窗")
        menus = page.locator("nav,aside,[role=navigation],[role=menu]")
        found = sum(menus.get_by_text(word, exact=True).first.is_visible() for word in landmarks)
        if found >= 2:
            return page
        workspace = page.get_by_text(re.compile(r"^(达人|机构|商家|百应)?工作台$"))
        if workspace.first.is_visible() and sum(page.get_by_text(word, exact=True).first.is_visible()
                                                for word in landmarks) >= 2:
            return page
    raise NeedsPage("请在专用百应窗口完成官方登录，进入达人、机构或商家工作台后确认登录。")


def report_account(context, monitor, sku, promotion_id):
    try:
        return authenticated_page(context, monitor)
    except NeedsPage:
        if not promotion_id:
            raise
        from buyin_settlement import open_product_video_table
        for page in workspace_pages(context):
            open_product_video_table(page, sku, promotion_id)
        return authenticated_page(context, monitor)


def login_expired(context):
    """Detect an explicit login-expired notice or a visible request to log in again."""
    from playwright.sync_api import Error

    notice = re.compile(r"^(?:(?:您的?|当前)?登录(?:状态)?(?:已)?(?:过期|失效)(?:[，,。!！\s]*请重新登录)?|请重新登录|用户未登录|未登录|请先登录)[。!！]?$")
    for page in reversed(context.pages):
        try:
            if page.is_closed() or host(page.url) not in LOGIN_HOSTS | {BUYIN}:
                continue
            if page.evaluate("document.visibilityState === 'visible'"):
                for item in page.get_by_text(notice).all():
                    if item.is_visible() and item.evaluate("el => !el.closest('table,[role=table],[role=grid],nav,footer,a,textarea,input,[contenteditable=true]')"):
                        return True
        except Error:
            continue
    return False


def official_signin_visible(context):
    from playwright.sync_api import Error

    prompt = re.compile(r"^(?:请)?(?:使用\s*)?(?:手机)?(?:抖音(?:\s*APP)?\s*)?(?:扫码登录|扫一扫(?:登录)?)[。！!]?$", re.I)
    for page in reversed(context.pages):
        try:
            if page.is_closed():
                continue
            hostname = host(page.url)
            if hostname not in LOGIN_HOSTS | {BUYIN} or not page.evaluate("document.visibilityState === 'visible'"):
                continue
            location = urlsplit(page.url)
            login_page = hostname == SSO_HOST or LOGIN_PATH.search(location.path + location.fragment)
            if login_page and scan_region(page):
                return True
            for frame in page.frames:
                if host(frame.url) in LOGIN_HOSTS | {BUYIN} and any(item.is_visible() for item in frame.get_by_text(prompt).all()):
                    return True
        except Error:
            continue
    return False


def observe_login(context, folder, state, monitor=None, *, replaying_saved=False):
    """An explicitly started dedicated window may retain its confirmed login once."""
    if login_expired(context) or monitor and monitor.authentication_expired():
        store.mark_login_expired(folder, state["runId"])
        return
    if state.get("loginVerified"):
        return
    try:
        promotion = state.get("verifiedPromotionId") or state.get("initialPromotionId")
        page = (report_account(context, monitor, state["sku"], promotion)
                if state.get("automaticRead") and state.get("readRequested") else authenticated_page(context, monitor))
        storage, sessions = capture_session(context, page=page)
        storage = buyin_storage(storage)
    except NeedsPage:
        if replaying_saved and not state.get("loginExpired") and official_signin_visible(context):
            store.mark_login_expired(folder, state["runId"])
        return
    store.save_login(folder, state["runId"], storage, waiting=True, creator=creator_role(page), session_storage=sessions)


def verified_profile(context, browser, sku, state, promotion_id=None, session_storage=None, *,
                     snapshot_only=False, ranking_metric=None, automatic_page=None, product_name=None,
                     recent_only=False):
    from playwright.sync_api import Error
    candidates = workspace_pages(context)
    visible, background = [], []
    for page in candidates:
        try:
            (visible if page.evaluate("document.visibilityState === 'visible'") else background).append(page)
        except Error:
            continue
    candidates = visible + background
    recent_only = recent_only or automatic_page is not None
    problem = NeedsPage("请在原百应窗口打开本商品的「带货内容」，核对近30天结算金额榜或精确成交 GMV 榜。")
    for page in candidates:
        try:
            return _verified_page(page, browser, sku, state, promotion_id, session_storage, snapshot_only,
                                  ranking_metric, recent_only)
        except NeedsPage as exc:
            problem = exc
        except Error:
            problem = NeedsPage("原窗口的商品页面正在切换，请等榜单加载后再核对。")
    destination = buyin_product_entry.promotion_page(promotion_id)
    if destination:
        pages = [automatic_page] if automatic_page in candidates else candidates
        for page in pages:
            try:
                if page.url == destination or (page != automatic_page and not creator_dashboard(page)):
                    continue
                # A verified original-video anchor identifies this promotion's SKU.
                # Reuse the same signed-in page; do not open another login window.
                page.goto(destination, wait_until="domcontentloaded", timeout=20000)
                return _verified_page(page, browser, sku, state, promotion_id, session_storage, snapshot_only,
                                      ranking_metric, recent_only)
            except Error as exc:
                raise NeedsPage("本商品推广详情暂未加载，请保留原百应窗口并稍后重试。") from exc
    elif automatic_page is not None and ranking_metric == "gmv":
        from buyin_catalog import open_catalog_product
        page, promotion_id = open_catalog_product(automatic_page, sku, product_name)
        return _verified_page(page, browser, sku, state, promotion_id, session_storage, snapshot_only,
                              ranking_metric, recent_only)
    raise problem


def _verified_page(page, browser, sku, state, promotion_id, session_storage, snapshot_only, ranking_metric, recent_only):
    result = _read_profile(page, browser, sku, state, promotion_id, session_storage, snapshot_only, ranking_metric,
                           recent_only)
    if login_expired(page.context):
        raise NeedsPage("百应商品页提示登录失效，请重新验证官方登录。")
    return result


def _read_profile(page, browser, sku, state, promotion_id, session_storage, snapshot_only, ranking_metric, recent_only):
    from playwright.sync_api import Error
    from buyin import ReportUnavailable
    from buyin_scope import scoped_settlement_table
    from buyin_settlement import open_product_video_table, settlement_snapshot
    if promotion_id:
        open_product_video_table(page, sku, promotion_id)
    settlement = scoped_settlement_table(page, sku, promotion_id)
    if ranking_metric == "settlement" and settlement is None:
        raise NeedsPage("当前页面未找到本商品的逐视频结算金额榜。请在带货内容中打开该榜单再读取。")
    if settlement is not None and ranking_metric != "gmv":
        # A second transaction column does not make these the top ten by GMV.
        exact_sort = settlement.locator('[aria-sort=descending]').filter(has_text=re.compile("GMV|成交金额|支付金额"))
        if ranking_metric == "settlement" or not exact_sort.count():
            try:
                return settlement_snapshot(page, sku, promotion_id)
            except ReportUnavailable as exc:
                raise NeedsPage(str(exc)) from exc
    try:
        binding = verify_report(page, sku)
    except NeedsPage as exc:
        if ranking_metric == "gmv" and settlement is not None:
            raise NeedsPage("当前「带货内容」已找到本品结算金额榜，尚未核验到本商品逐视频成交金额（GMV）榜。请打开有成交金额及作品链接的官方明细，或导入百应 GMV 报告。") from exc
        raise
    from buyin import snapshot_report
    try:
        return snapshot_report(page, binding, recent_only=recent_only)
    except ReportUnavailable as original_problem:
        if snapshot_only or browser is None:
            raise NeedsPage(str(original_problem)) from original_problem
    validation = browser.new_context(storage_state=state, accept_downloads=False, locale="zh-CN")
    restore_session(validation, session_storage)
    try:
        restrict(validation)
        check = validation.new_page()
        check.goto(binding["reportUrl"], wait_until="domcontentloaded", timeout=20000)
        limit = time.monotonic() + REPLAY_WAIT_SECONDS
        while True:
            try:
                replay = verify_report(check, sku)
                if replay != binding:
                    raise NeedsPage("独立会话打开的页面与当前商品榜单不一致。")
                break
            except NeedsPage:
                if time.monotonic() >= limit:
                    raise NeedsPage("登录已保存，但单独重开此页不能还原本商品的 GMV 视频榜单。请使用百应商品详情中的榜单链接，或从您平时使用的百应工作台导出该商品 CSV/XLSX 再导入。")
                check.wait_for_timeout(350)
    except (Error, NeedsPage):
        from buyin import snapshot_report
        try:
            return snapshot_report(page, binding)
        except (ReportUnavailable, Error) as exc:
            reason = str(exc) if isinstance(exc, ReportUnavailable) else "当前页面暂未能完整读取十条作品。"
            raise NeedsPage("登录已保存，但单独重开此页不能还原本商品榜单。" + reason) from exc
    finally:
        validation.close()
        if not page.is_closed():
            page.bring_to_front()
    return binding


def open_signin(context):
    page = next((candidate for candidate in reversed(context.pages) if permitted(candidate.url)), None)
    if page is None:
        return
    location = urlsplit(page.url)
    if host(page.url) == BUYIN and not LOGIN_PATH.search(location.path + location.fragment):
        page.goto(HOME, wait_until="commit", timeout=15000)


def wait_for_signin(folder, run_id, automatic):
    message = store.AUTO_LOGIN_MESSAGE if automatic else "百应商品接口提示登录失效，请重新验证官方登录。"
    store.update(folder, run_id, {"checking"}, "waiting", message,
                 **({"readRequested": True} if automatic else {}))
    store.mark_login_expired(folder, run_id)


def monitor_profile(context, remote):
    restrict(context)
    if remote:
        restrict_remote_navigation(context)
    return OfficialPages(context)


def run(run_id,folder):
    from playwright.sync_api import Error, sync_playwright
    browser_id = run_id
    with ExitStack() as profile_locks, sync_playwright() as pw:
        options=launch_options(pw.chromium)
        if options is None:
            raise NeedsPage("未找到 Edge、Chrome 或 Playwright Chromium，请安装浏览器或导入百应文件。")
        with store.lock(folder):
            current = store.read(folder)
            if current.get("runId") != run_id or current.get("status") != "opening":
                return
            workbench_session = current.get("workbenchSession")
        if workbench_session is not None:
            profile = profile_path(folder, current["actor"], workbench_session)
            store.private_dir(profile.parent)
            try:
                # Another helper may still be closing this same profile after the
                # API moved the run on. It needs the separate setup lock to exit.
                profile_locks.enter_context(FileLock(str(profile.with_suffix(".lock")), timeout=25))
            except Timeout as exc:
                raise NeedsPage("原百应授权浏览器正在关闭，请稍后重新打开。") from exc
        with store.lock(folder):
            current = store.read(folder)
            if current.get("runId") != run_id or current.get("status") != "opening":
                return
            saved, creator = store.login_entry(folder, current["actor"], workbench_session)
        remote = current.get("remoteBrowser") is True
        temporary_import = workbench_session is not None and needs_temporary_import(saved, profile)
        context = open_profile(pw.chromium, folder, current["actor"], saved=saved, headless=remote,
                               workbench_session=workbench_session)
        browser = context.browser
        try:
            official_pages = monitor_profile(context, remote)
            page=context.pages[0] if context.pages else context.new_page()
            retained = bool(saved) or any(AUTH_NAME.search(cookie["name"]) for cookie in context.cookies([ORIGIN, SSO_ORIGIN]))
            try_creator_home = creator or workbench_session is not None and retained
            message=("已载入您此前确认的专用百应会话。请进入官方工作台，打开本商品的 GMV 视频榜单并确认。"
                     if retained else "请在官方窗口扫码进入工作台。本机识别登录后会为您留存专用会话，打开本商品 GMV 视频榜单后请回来确认绑定。")
            expired = False
            try:
                expired = open_start_page(page, try_creator_home, current.get("initialPromotionId") if retained else None)
                if current.get("taskId") == store.AUTHORIZATION_TASK_ID:
                    message = store.AUTHORIZATION_LOGIN_MESSAGE
                elif current.get("automaticRead"):
                    message = store.AUTO_LOGIN_MESSAGE
            except Error:
                message = ("暂未打开百应官方页面。可在原授权窗口重试，登录后系统会继续读取。"
                           if current.get("automaticRead") else
                           "暂未打开百应。请检查网络并在授权窗口中刷新官方页面，登录后回工作台确认。")
            if not store.update(folder,run_id,{"opening"},"waiting",message,canOpenProduct=True,workerPid=os.getpid()):
                return
            if expired:
                store.mark_login_expired(folder, run_id)
            restore_deadline = time.monotonic() + 30
            beat=0
            next_login_check = 0
            last_frame = 0
            opened_signin = False
            initial_promotion = buyin_product_entry.promotion_page(current.get("initialPromotionId"))
            while True:
                if not context.pages:
                    # Role changes can replace a tab with a popup.
                    try:
                        context.wait_for_event("page",timeout=3000)
                    except Error:
                        return
                with store.lock(folder):
                    state=store.read(folder)
                    if ((state.get("browserId") or state.get("runId"))!=browser_id
                            or not store.owned_by(state, current["actor"], workbench_session)
                            or state.get("status") not in store.LIVE | {"ready"}):
                        return
                    if state["runId"] != run_id:
                        if remote:
                            buyin_remote.frame_path(folder, run_id).unlink(missing_ok=True)
                            last_frame = 0
                        run_id = state["runId"]
                        initial_promotion = buyin_product_entry.promotion_page(state.get("initialPromotionId"))
                        restore_deadline = time.monotonic() + 30
                        next_login_check = 0
                        opened_signin = False
                    if time.monotonic()-beat>6:
                        state.update(heartbeat=time.time(),expires=time.time()+store.TIME_LIMIT)
                        store.save(folder,state)
                        beat=time.monotonic()
                automatic = bool(state.get("automaticRead"))
                authorization_only = state["taskId"] == store.AUTHORIZATION_TASK_ID
                if temporary_import and state.get("loginExpired"):
                    # Playwright 1.55 may replay an older export in a temporary context.
                    # A fresh scan must take place in the durable profile for this workbench login.
                    buyin_remote.frame_path(folder, run_id).unlink(missing_ok=True)
                    context.close()
                    if browser and browser.is_connected():
                        browser.close()
                    saved = None
                    context = open_profile(pw.chromium, folder, current["actor"], headless=remote,
                                           workbench_session=workbench_session)
                    browser = context.browser
                    official_pages = monitor_profile(context, remote)
                    page = context.pages[0] if context.pages else context.new_page()
                    temporary_import, opened_signin = False, True
                    last_frame, next_login_check = 0, 0
                    store.update(folder, run_id, {"waiting"}, "waiting", state["message"],
                                 remoteActivityAt=time.time(), remoteInput=None)
                    try:
                        open_start_page(page, False)
                    except Error:
                        pass  # Retry stays available in this same browser profile.
                    continue
                if state["status"] == "waiting" and not automatic and (state.get("openPromotionId") or (initial_promotion and state.get("loginVerified"))):
                    explicit = state.get("openPromotionId")
                    destination = buyin_product_entry.take_promotion(folder, run_id) if explicit else initial_promotion
                    initial_promotion = None
                    try:
                        # Auto-navigation happens once from the verified creator homepage. Manual navigation
                        # stays in the same signed-in official workspace and never receives an arbitrary URL.
                        pages = [p for p in workspace_pages(context) if p.evaluate("document.visibilityState === 'visible'")]
                        target = pages[0] if pages else None
                        if target and destination and (explicit or creator_dashboard(target)):
                            target.goto(destination, wait_until="domcontentloaded", timeout=20000)
                            store.update(folder,run_id,{"waiting"},"waiting","已打开本商品推广详情。请在「带货内容」核对逐视频成交金额和原文。")
                        elif explicit:
                            store.update(folder,run_id,{"waiting"},"waiting","请先在专用窗口进入已登录的百应工作台，再打开本商品。")
                    except Error:
                        store.update(folder,run_id,{"waiting"},"waiting","本商品推广详情暂未加载。请保留原窗口，可重试打开或刷新官方页面。")
                if state["status"] in {"waiting","ready"} and (state.get("retryRequested") or time.monotonic() >= next_login_check):
                    next_login_check = time.monotonic() + (2 if automatic and state.get("readRequested") else LOGIN_CHECK_INTERVAL)
                    try:
                        if state["status"] == "waiting":
                            observe_login(context, folder, state, official_pages,
                                          replaying_saved=bool(workbench_session is not None and saved))
                        elif login_expired(context) or official_pages.authentication_expired():
                            store.mark_login_expired(folder, run_id)
                        observe_page(store, folder, run_id, official_pages)
                    except Error:
                        pass  # Official role changes may replace the current tab while it is being inspected.
                    if temporary_import and store.get(folder / "setup.json").get("loginExpired"):
                        continue
                if (remote or automatic or authorization_only) and state.get("loginVerified"):
                    opened_signin = False
                if ((remote or automatic) and state["status"] == "waiting" and state.get("loginExpired")
                        and not state.get("pageIssue") and not opened_signin):
                    opened_signin = True
                    try:
                        open_signin(context)
                    except Error:
                        pass  # Leave the official page available for the operator to retry.
                if state.get("readRequested") and store.advance_restored_read(folder, run_id, restore_deadline):
                    continue
                if remote and state["status"] == "waiting":
                    last_frame = remote_screen(context, folder, state, last_frame)
                if state["status"]=="checking":
                    confirmed = False
                    try:
                        if login_expired(context) or official_pages.authentication_expired():
                            wait_for_signin(folder, run_id, automatic)
                            continue
                        _, issue, key = official_pages.current()
                        if issue:
                            store.update(folder,run_id,{"checking"},"waiting",MESSAGES[issue],
                                         pageIssue=issue,pageRetryKey=key,
                                         **({"readRequested": True} if automatic and issue == "network" else {}))
                            continue
                        promotion = state.get("verifiedPromotionId") or state.get("initialPromotionId")
                        official = report_account(context, official_pages, state["sku"], promotion)
                        auth, sessions = capture_session(context, page=official)
                        auth=buyin_storage(auth)
                        if not store.save_login(folder,run_id,auth,creator=creator_role(official),session_storage=sessions):
                            continue
                        confirmed = True
                        requested = state.get("requestedRankingMetric")
                        binding=verified_profile(context,browser,state["sku"],auth,promotion,sessions,
                                                 snapshot_only=True, ranking_metric=requested,
                                                 automatic_page=official if automatic and not state.get("manualRead") else None,
                                                 recent_only=automatic,
                                                 product_name=state.get("productName"))
                        if requested and binding.get("rankingMetric", "gmv") != requested:
                            raise NeedsPage("当前打开的是另一种榜单。请切换到所选榜单后再点击读取。")
                        if login_expired(context) or official_pages.authentication_expired():
                            raise NeedsPage("百应商品接口提示登录失效，请重新验证官方登录。")
                    except NeedsPage as exc:
                        if login_expired(context) or official_pages.authentication_expired() or official_signin_visible(context):
                            wait_for_signin(folder, run_id, automatic)
                            continue
                        message = str(exc)
                        if confirmed and "登录已保存" not in message:
                            message = "专用百应登录已保存。" + message
                        store.update(folder,run_id,{"checking"},"waiting",message,loginVerified=confirmed,
                                     **({"readFailure": message} if automatic and confirmed else {}))
                    except Error:
                        store.update(folder,run_id,{"checking"},"waiting","页面正在切换或暂时无法读取，请回到已登录的官方窗口，待商品榜单加载后再次确认。")
                    else:
                        if not store.publish(folder,run_id,binding,auth,sessions):
                            store.update(folder,run_id,{"checking"},"waiting",
                                         "当前榜单未能保存，请检查商品、统计期间和逐视频来源后重试。")
                        elif remote:
                            buyin_remote.frame_path(folder, run_id).unlink(missing_ok=True)
                            last_frame = 0
                # A role selection can replace the original tab. Pump Playwright
                # events independently of any individual tab's lifecycle.
                if context.pages:
                    try:
                        context.pages[-1].wait_for_timeout(450)
                    except Error:
                        if context.pages:
                            time.sleep(.2)
        finally:
            if remote:
                buyin_remote.frame_path(folder, run_id).unlink(missing_ok=True)
            try:
                context.close()
                if workbench_session is not None and browser and browser.is_connected():
                    browser.close()
            except Error:
                pass


def finish_window(folder, browser_id, status, message):
    state = store.get(folder / "setup.json")
    if (state.get("browserId") or state.get("runId")) == browser_id:
        store.update(folder, state["runId"], store.LIVE | {"ready"}, status, message)


if __name__=="__main__":
    run_id,folder=sys.argv[1],Path(sys.argv[2])
    try:
        run(run_id,folder)
        finish_window(folder,run_id,"cancelled","百应核对窗口已关闭，本管理员的登录已保留，可再次打开。")
    except NeedsPage as exc:
        finish_window(folder,run_id,"error",str(exc))
    except Exception as error:
        # Include only the exception class, never messages containing URLs or credentials.
        finish_window(folder,run_id,"error",
            f"本机授权窗口已断开（{type(error).__name__}）。请重新打开，或导入百应 CSV/XLSX。")
