"""Observe official-page availability without intercepting requests or logging their contents."""
import hashlib
import re
import time
import uuid
from urllib.parse import urlsplit

from playwright.sync_api import Error
from buyin_scope import BUYIN, LOGIN_PATH, host

PUBLIC_CREATOR_HOST = "buyin.douyinec.com"
WORKSPACE_HOSTS = {BUYIN, PUBLIC_CREATOR_HOST}
MESSAGES = {
    "network": "百应官方页面提示网络或服务异常。恢复连接后可重试当前专用窗口，或在官方页手动刷新。",
    "rate_limit": "百应官方页面提示访问频繁。请按平台提示等待后再从官方工作台打开商品。",
    "permission": "百应官方页面提示当前账号无访问权限。请在官方工作台核对角色和选品权限。",
}
NOTICES = {
    "rate_limit": re.compile(r"^(?:访问|请求|操作)(?:过于|太|过)?频繁(?:.{0,28})?$|^请求次数(?:过多|超过限制)(?:.{0,28})?$"),
    "permission": re.compile(r"^(?:您|你|当前账号|该账号|当前角色)?(?:暂时|暂)?(?:没有|无|未获得)(?:访问|查看|操作)?(?:该|此|本)?(?:页面|功能)?权限(?:.{0,32})?$|^(?:权限不足|无权访问)(?:.{0,24})?$"),
    "network": re.compile(r"^(?:网络(?:连接|服务|请求)?(?:似乎|好像)?(?:不太好|不佳|不给力|不稳定|已断开|失败|异常|错误|有(?:点|一点)?(?:小)?问题|出错了?|出了(?:点|一点)?(?:小)?问题|开小差了?)|(?:页面|服务|服务器|数据)(?:加载|请求)?(?:暂时)?(?:出错了?|异常|失败)|请求超时)(?:[，,。！!：:\s].{0,36})?$"),
}


def _working_url(url):
    return host(url) in WORKSPACE_HOSTS and not LOGIN_PATH.search(urlsplit(url).path + urlsplit(url).fragment)


def _can_reload(url):
    if host(url) != BUYIN:
        return False
    route = urlsplit(url)
    path = route.path.rstrip("/")
    if path != "/dashboard" and not path.startswith("/dashboard/"):
        return False
    return not re.search(r"(?:login|passport|oauth|submit|delete|confirm|checkout|payment|purchase|callback|logout)",
                         route.path + route.query + route.fragment, re.I)


def _visible_notice(page):
    frames = [page.main_frame]
    for frame in page.frames:
        if frame == page.main_frame or not _working_url(frame.url):
            continue
        if frame.frame_element().is_visible():
            frames.append(frame)
    for kind, expression in NOTICES.items():
        for frame in frames:
            for item in frame.get_by_text(expression).all():
                if item.is_visible() and item.evaluate(
                    "el => !el.closest('table,[role=table],[role=grid],nav,footer,a,textarea,input,[contenteditable=true]')"
                ):
                    return kind
    return None


class OfficialPages:
    def __init__(self, context):
        self.context = context
        self.navigation = {}
        context.on("request", self._request)
        context.on("response", self._response)
        context.on("requestfailed", self._failure)

    def _main(self, request):
        if request.resource_type != "document" or not request.is_navigation_request():
            return None
        try:
            return request.frame.page if request.frame == request.frame.page.main_frame else None
        except Error:
            return None

    def _request(self, request):
        page = self._main(request)
        if page:
            self.navigation[page] = {"method":request.method, "key":uuid.uuid4().hex, "issue":None, "request": request}

    def _response(self, response):
        self._authentication(response)
        page = self._main(response.request)
        nav = self.navigation.get(page)
        if nav and nav["request"] == response.request and _working_url(response.url):
            status = response.status
            nav["issue"] = ("rate_limit" if status == 429 else "permission" if status == 403
                            else "network" if status == 408 or 500 <= status < 600 else None)
        elif response.request.resource_type in {"xhr", "fetch"} and host(response.url) in WORKSPACE_HOSTS:
            # A product-list failure sometimes appears as a generic network message.
            # Ignore background analytics, and promote a status only if the page also reports an error.
            path = urlsplit(response.url).path.lower()
            if not re.search(r"selection|alliance|product|material|goods", path) or re.search("telemetry|tracking|log|metric", path):
                return
            try:
                nav = self.navigation.get(response.request.frame.page)
            except Error:
                return
            if nav:
                if response.status in (403, 429):
                    nav["listingIssue"] = ("rate_limit" if response.status == 429 else "permission", time.monotonic())
                elif response.ok:
                    nav.pop("listingIssue", None)

    def _authentication(self, response):
        if response.request.resource_type not in {"xhr", "fetch"} or host(response.url) != BUYIN:
            return
        path = urlsplit(response.url).path
        if path != "/api/permission/menu" and not path.startswith("/pc/selection/"):
            return
        try:
            nav = self.navigation.get(response.request.frame.page)
            if not nav:
                return
            failures = nav.setdefault("loginFailures", set())
            if response.status == 401:
                failures.add(path)
                return
            body = response.body()
            if len(body) > 65536:
                return
            import json
            payload = json.loads(body)
            if not isinstance(payload, dict):
                return
            message = str(payload.get("msg") or payload.get("message") or payload.get("status_msg") or "")
            code = payload.get("code", payload.get("status_code"))
            if code in (401, -2, 20000007) and re.search("未登录|重新登录|登录.*(?:过期|失效)", message):
                failures.add(path)
            elif response.ok and code in (0, 200):
                failures.discard(path)
                if path in {"/api/permission/menu", "/pc/selection/decision/pack_detail"} and payload.get("data"):
                    nav["authenticated"] = True
        except (Error, ValueError):
            pass

    def authentication_expired(self):
        for page in self.context.pages:
            try:
                if (not page.is_closed() and _working_url(page.url)
                        and page.evaluate("document.visibilityState === 'visible'")
                        and self.navigation.get(page, {}).get("loginFailures")):
                    return True
            except Error:
                continue
        return False

    def is_authenticated(self, page):
        try:
            # Let queued response callbacks finish before reading their verdict.
            page.evaluate("document.readyState")
        except Error:
            return False
        nav = self.navigation.get(page, {})
        return bool(_working_url(page.url) and nav.get("authenticated") and not nav.get("loginFailures"))

    def _failure(self, request):
        page = self._main(request)
        nav = self.navigation.get(page)
        transient = r"ERR_(?:CONNECTION_|TIMED_OUT|NAME_NOT_RESOLVED|INTERNET_DISCONNECTED|NETWORK_CHANGED)"
        if nav and nav["request"] == request and _working_url(request.url) and re.search(transient, request.failure or ""):
            nav["issue"] = "network"

    def current(self):
        for page in reversed(self.context.pages):
            if page.is_closed() or not page.evaluate("document.visibilityState === 'visible'"):
                continue
            nav = self.navigation.get(page, {})
            target = page.url
            if page.url.startswith("chrome-error:") and nav.get("issue") == "network":
                target = nav["request"].url
            if not _working_url(target):
                continue
            kind = nav.get("issue") or _visible_notice(page)
            listing = nav.get("listingIssue")
            if kind == "network" and listing and time.monotonic() - listing[1] < 30:
                kind = listing[0]
            retry = kind == "network" and nav.get("method") == "GET" and _can_reload(target)
            key = hashlib.sha256((nav["key"] + target).encode()).hexdigest() if retry else None
            return page, kind, key
        return None, None, None

    def retry(self, key):
        page, issue, current = self.current()
        if not key or current != key or issue != "network":
            return False
        if page.url.startswith("chrome-error:"):
            page.goto(self.navigation[page]["request"].url, wait_until="commit", timeout=15000)
        else:
            page.reload(wait_until="commit", timeout=15000)
        return True


def observe(store, folder, run_id, pages):
    request = None
    with store.lock(folder):
        state = store.read(folder)
        if state.get("runId") != run_id or state.get("status") != "waiting":
            return
        request = state.pop("retryRequested", None)
        if request:
            state.pop("pageRetryKey", None)
            store.save(folder, state)
    outcome = None
    if request:
        try:
            outcome = ("已在原官方窗口重新加载，请等待页面显示。"
                       if pages.retry(request) else "官方窗口已切换页面，此次重试未执行。")
        except Error:
            outcome = "官方页面暂未加载完成，授权窗口仍保留。请检查网络后在同一窗口重试。"
    _, issue, key = pages.current()
    with store.lock(folder):
        state = store.read(folder)
        if state.get("runId") != run_id or state.get("status") != "waiting":
            return
        if (state.get("pageIssue"), state.get("pageRetryKey")) == (issue, key) and not outcome:
            return
        state.update(pageIssue=issue, pageRetryKey=key,
                     message=MESSAGES.get(issue) or outcome or "官方页面已恢复，请在专用窗口打开本商品 GMV 视频榜单。")
        store.save(folder, state)
