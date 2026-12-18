"""Read a product-scoped Buyin GMV table in an authorized browser session."""
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from time import monotonic
from urllib.parse import parse_qsl, quote, urlsplit
from buyin_profile import official_report, profile, task_sku
from buyin_browser import launch_options


class ReportUnavailable(Exception):
    pass


def is_buyin(url):
    return official_report(url)


def report_scope_preserved(template, requested, landed):
    """The configured product selector must survive navigation as an entire parameter/path."""
    spec, initial, final = map(urlsplit, (template, requested, landed))
    if not is_buyin(landed) or initial.path != final.path:
        return False
    def bound(value):
        return "{productId}" in value or "{productUrl}" in value
    found = bound(spec.path)
    for original, expected, actual in ((spec, initial, final), tuple(urlsplit(p.fragment) for p in (spec, initial, final))):
        if bound(original.path):
            if expected.path != actual.path:
                return False
            found = True
        for name, value in parse_qsl(original.query):
            if bound(value):
                want = [v for k,v in parse_qsl(expected.query) if k == name]
                got = [v for k,v in parse_qsl(actual.query) if k == name]
                if len(want) != 1 or got != want:
                    return False
                found = True
    return found


GMV_HEADER = re.compile(r"(?:本品|视频)?(?:成交金额|支付金额|GMV)(?:[（(](元|万元|亿元|分)[）)])?", re.I)


def source_money(value, header_unit=None):
    match = re.fullmatch(r"[¥￥]?\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*(亿元|亿|万元|万|元|分)?", value.strip())
    if not match:
        raise ReportUnavailable("百应表格包含区间、隐藏或缺失的成交金额，请导入确切 GMV。")
    cell_unit = {"亿": "亿元", "万": "万元"}.get(match[3], match[3])
    if cell_unit and header_unit and cell_unit != header_unit:
        raise ReportUnavailable("百应成交金额列的单位与单元格不一致，请核对榜单。")
    unit = cell_unit or header_unit or ("元" if value.lstrip().startswith(("¥", "￥")) else None)
    number = Decimal(match[1].replace(",", "") + (match[2] or ""))
    return number * {"元": 1, "万元": 10000, "亿元": 100000000, "分": Decimal(".01")}[unit or "元"], unit


def yuan(value):
    return source_money(value)[0]


def later_page(url):
    parsed = urlsplit(url)
    for key, value in parse_qsl(parsed.query) + parse_qsl(urlsplit(parsed.fragment).query):
        key = key.replace("_", "").lower()
        if value.isdigit() and ((key in {"page", "pageno", "pagenum", "currentpage"} and int(value) > 1)
                               or (key == "offset" and int(value) > 0)):
            return True
    return False


def source_period(url):
    parts=urlsplit(url)
    selected={}
    for key,value in parse_qsl(parts.query)+parse_qsl(urlsplit(parts.fragment).query):
        name={"startdate":"periodStart","enddate":"periodEnd"}.get(key.replace("_","").lower())
        if name:
            try:
                day=date.fromisoformat(value).isoformat()
            except ValueError:
                continue
            if name in selected and selected[name]!=day:
                raise ReportUnavailable("百应来源地址有多个不同统计日期，请核对来源期间。")
            selected[name]=day
    return selected


def _fixed_table(page, sku):
    from buyin_scope import scoped_gmv_table
    table = scoped_gmv_table(page, sku) if is_buyin(page.url) else None
    if table is None:
        raise ReportUnavailable("百应当前榜单缺少该商品标识，或出现其他商品。请重新选择本商品的视频成交金额榜，再确认绑定。")
    return table


_PERIOD_CONTROLS = r"""table => {
    const region = table.closest('section,article,[role=region],[role=tabpanel]') || table.parentElement;
    const visible = node => node.getClientRects().length && getComputedStyle(node).visibility !== 'hidden';
    if (!region || [...region.querySelectorAll('table,[role=table],[role=grid]')].filter(visible).length !== 1) return [];
    const content = [...region.querySelectorAll('caption,legend,label,span,div,h1,h2,h3,h4,input')];
    const found = content.filter(el => visible(el) && (el.tagName === 'CAPTION' || !el.contains(table) && !table.contains(el)))
        .map(el => (el.innerText || el.textContent || '').trim())
        .filter(s => s && s.length < 180 && /统计|数据周期|数据日期|日期范围|时间范围|我的|本账号|当前账号|个人经营|账号经营/.test(s));
    const controls = [...region.querySelectorAll('input[type=date],input[placeholder*=日期],input[aria-label*=日期]')]
        .filter(el => visible(el) && !table.contains(el) && /^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$/.test(el.value));
    const tagged = role => controls.filter(el => role.test((el.getAttribute('aria-label') || '') + (el.placeholder || '')));
    const from = tagged(/开始|起始/), to = tagged(/结束|截止/);
    if (from.length === 1 && to.length === 1 && found.some(s => /统计日期|统计时间|统计期间|统计周期|日期范围/.test(s))) {
        found.push('统计期间：' + from[0].value + ' 至 ' + to[0].value);
    }
    return found;
}"""
_DAY = r"(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})"
_RANGE = re.compile(r"(?:统计(?:期间|周期|区间|日期|时间)|数据周期|数据日期|日期范围|时间范围)\s*[：:]?\s*" +
                    _DAY + r"\s*(?:至|到|~|～|—|–|-)\s*" + _DAY)


def current_period(page, sku, table=None):
    controls = (table if table is not None else _fixed_table(page, sku)).evaluate(_PERIOD_CONTROLS)
    if any(re.search(r"我的(?:作品|带货|成交|视频|经营)|本账号|当前账号|个人经营数据|账号经营数据", label) for label in controls):
        raise ReportUnavailable("当前显示的是账号自己的经营或作品明细，请打开该商品的带货视频成交榜。")
    periods = set()
    address = source_period(page.url)
    if "periodStart" in address and "periodEnd" in address:
        periods.add((address["periodStart"], address["periodEnd"]))
    for label in controls:
        for start, end in _RANGE.findall(label):
            try:
                periods.add(tuple(date(*(int(n) for n in re.split(r"[-/.]", day))).isoformat() for day in (start,end)))
            except ValueError as exc:
                raise ReportUnavailable("当前榜单的统计日期无法核对。") from exc
    if len(periods) != 1:
        raise ReportUnavailable("请在本商品的视频成交榜显示明确的统计开始和结束日期，再确认本次快照。")
    start, end = periods.pop()
    if start > end or any(address.get(k, v) != v for k,v in (("periodStart",start),("periodEnd",end))):
        raise ReportUnavailable("榜单来源地址与当前统计日期不一致，请核对同一份商品报表。")
    return {"periodStart":start, "periodEnd":end}


def extract_rows(page, task, report_url, fixed_sku=None, expected_period=None, coverage=None):
    # Only accept a visibly descending GMV column or rows with explicit GMV rank 1..10.
    # Never use the DOM order of arbitrary video links as a proxy for sales.
    table = (_fixed_table(page, fixed_sku) if fixed_sku else
             page.locator('table,[role="table"],[role="grid"]').filter(has_text=re.compile(r"GMV|成交金额|支付金额")).first)
    table.wait_for(timeout=12000)
    header = table.locator('thead th,[role="columnheader"]')
    original_headers=header.all_text_contents()
    names = [re.sub(r"\s+", "", s) for s in original_headers]
    gmv = next((i for i, name in enumerate(names) if GMV_HEADER.fullmatch(name)), None)
    if gmv is None:
        raise ReportUnavailable("未识别有明确金额口径的 GMV 字段，请导入百应成交金额榜。")
    header_unit = GMV_HEADER.fullmatch(names[gmv])[1]
    desc = next((i for i, name in enumerate(names) if name in ("视频原始描述", "视频完整描述", "原始描述", "完整描述", "视频描述")), None)
    rank = next((i for i, name in enumerate(names) if name in ("GMV排名", "成交金额排名", "支付金额排名")), None)
    sorted_gmv = header.nth(gmv).get_attribute("aria-sort") == "descending"
    if not sorted_gmv and rank is None:
        for _ in range(2):
            header.nth(gmv).click(timeout=2000)
            try:
                header.nth(gmv).locator("xpath=self::*[@aria-sort='descending']").wait_for(timeout=1800)
                sorted_gmv = True
                break
            except Exception:
                continue
    if not sorted_gmv and rank is None:
        raise ReportUnavailable("无法确认该表按 GMV 降序。请使用百应成交金额排名页或导出带 GMV 排名的数据。")
    if rank is None:
        page_numbers = page.locator('[aria-current="page"]').all_text_contents()
        if later_page(page.url) or any(n.strip().isdigit() and int(n.strip()) > 1 for n in page_numbers):
            raise ReportUnavailable("当前不是榜单首页。请打开按 GMV 降序的首页，或使用带明确排名的百应报表。")
    result = []
    period=expected_period or source_period(report_url)
    seen = {}
    exhausted = False
    for _ in range(10):
        # Sorting and pagination can switch a single-page report's selected item without changing its address.
        if fixed_sku:
            table = _fixed_table(page, fixed_sku)
            header = table.locator('thead th,[role="columnheader"]')
            if header.all_text_contents() != original_headers:
                raise ReportUnavailable("百应榜单列在读取期间改变，请重新打开同一商品榜单。")
            if expected_period:
                if current_period(page, fixed_sku) != expected_period:
                    raise ReportUnavailable("读取期间商品榜单的统计期间已改变，请重新确认。")
                if rank is None and header.nth(gmv).get_attribute("aria-sort") != "descending":
                    raise ReportUnavailable("读取期间榜单已取消按成交金额降序排列。")
        first_row = table.locator('tbody tr,[role="rowgroup"] [role="row"]').filter(has=page.locator('td,[role="cell"],[role="gridcell"]'))
        for row in first_row.all():
            cells = row.locator('td,[role="cell"],[role="gridcell"]')
            if cells.count() <= gmv:
                continue
            position = None
            if rank is not None:
                text = cells.nth(rank).inner_text().strip()
                if not text.isdecimal() or not 1 <= int(text) <= 10:
                    continue
                position = int(text)
            anchor = row.locator('a[href*="/video/"]').first
            if not anchor.count():
                raise ReportUnavailable("百应榜单包含无法识别的视频链接。")
            href = anchor.evaluate("(node) => node.href")
            match = re.fullmatch(r"https://(?:www\.)?douyin\.com/video/(\d+)(?:[/?#].*)?", href)
            if not match:
                raise ReportUnavailable("百应榜单返回的作品链接无法核验。")
            vid = match[1]
            raw = cells.nth(gmv).inner_text()
            hidden = coverage is not None and raw.strip() in {"", "-", "--", "—", "暂无", "未展示", "不可见"}
            value, unit = (None, None) if hidden else source_money(raw, header_unit)
            if vid in seen:
                if seen[vid] != (position, value):
                    raise ReportUnavailable("翻页后同一作品的成交金额或排名发生变化，请刷新后核对同一期榜单。")
                continue
            seen[vid] = (position, value)
            original = "" if desc is None else (cells.nth(desc).get_attribute("title") or cells.nth(desc).text_content() or "")
            if original.rstrip().endswith(("…", "...")):
                original = ""
            row={"id": vid, "url": f"https://www.douyin.com/video/{vid}", "platform": "抖音",
                           "productUrl": task["productUrl"], "sourceUrl": report_url, "commerce": True,
                           "title": anchor.inner_text().strip() or f"抖音视频 {vid}", "description": original,
                           "gmvMetric":original_headers[gmv].strip(),
                           "sourceRank":position,"gmvSortEvidence":"source_rank" if rank is not None else "descending_column",**period}
            if not hidden:
                row.update(gmv=str(value), sourceAmount=raw)
            if unit:
                row["sourceUnit"] = unit
            result.append(row)
            if len(result) == 10:
                break
        if len(result) >= 10:
            break
        nxt = page.get_by_role("button", name=re.compile(r"下一页|Next", re.I)).first
        if not nxt.count() or not nxt.is_enabled():
            exhausted = bool(nxt.count())
            break
        if not first_row.count():
            break
        before = first_row.first.inner_text()
        nxt.click()
        from playwright.sync_api import expect
        expect(first_row.first).not_to_have_text(before, timeout=5000)
    explicit_empty = (coverage is not None and not result and fixed_sku and period.get("periodStart") and period.get("periodEnd")
                      and any(item.is_visible() for item in table.get_by_text(re.compile(r"^暂无(?:数据|视频|作品)$")).all()))
    if len(result) != 10 and (coverage is None or not result and not explicit_empty):
        raise ReportUnavailable(f"百应仅取得 {len(result)} 条可核验记录，需要完整前十榜单。")
    if rank is not None:
        result.sort(key=lambda r: r["sourceRank"])
        if len(result) == 10 and [r["sourceRank"] for r in result] != list(range(1, 11)):
            raise ReportUnavailable("百应前十的排名不完整。")
    amounts = [Decimal(row["gmv"]) for row in result if "gmv" in row]
    if any(left < right for left, right in zip(amounts, amounts[1:])):
        raise ReportUnavailable("榜单的成交金额与降序排名不一致。")
    if fixed_sku:
        _fixed_table(page, fixed_sku)
        if expected_period and current_period(page, fixed_sku) != expected_period:
            raise ReportUnavailable("商品榜单的统计期间已改变，请重新确认。")
    if rank is None:
        for position, row in enumerate(result, 1):
            row["sourceRank"] = position
    if coverage is not None:
        ranks = [row["sourceRank"] for row in result]
        complete = explicit_empty or (len(result) == 10 or exhausted) and ranks == list(range(1, len(result) + 1))
        coverage["scope"] = "official" if complete else "partial"
        coverage.update(period)
        if complete and len(result) < 10:
            coverage["totalVideos"] = len(result)
    return result


def recent_period(page, sku):
    def verified_period():
        period = current_period(page, sku)
        first, last = (date.fromisoformat(period[name]) for name in ("periodStart", "periodEnd"))
        today = datetime.now(timezone(timedelta(hours=8))).date()
        if (last - first).days != 29 or (today - last).days not in (0, 1):
            raise ReportUnavailable("当前成交金额榜的统计日期与近30天不符。")
        return period

    try:
        return verified_period()
    except ReportUnavailable:
        table = _fixed_table(page, sku)
        region = table.locator("xpath=ancestor::*[self::section or self::article or @role='region' or @role='tabpanel'][1]")
        options = [option for option in region.get_by_text("近30天", exact=True).all() if option.is_visible()]
        if len(options) != 1:
            raise
    options[0].click(timeout=2500)
    deadline = monotonic() + 5
    while True:
        try:
            return verified_period()
        except ReportUnavailable:
            if monotonic() >= deadline:
                raise
            page.wait_for_timeout(250)


def snapshot_report(page, binding, *, recent_only=False):
    sku = binding["productId"]
    from buyin_scope import verify_report
    period = recent_period(page, sku) if recent_only else current_period(page, sku)
    binding = verify_report(page, sku)
    product = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + sku
    coverage = {}
    rows = extract_rows(page, {"productUrl":product}, binding["reportUrl"], fixed_sku=sku,
                       expected_period=period, coverage=coverage)
    return {"mode":"snapshot", "productId":sku, "reportUrl":binding["reportUrl"], **period,
            "rows":rows, "rankingCoverage":coverage}


def read_report(task):
    selected = profile()
    url = task.get("resolvedUrl") or task["productUrl"]
    sku = task_sku(task)
    status = selected.capabilities(sku)
    tpl = selected.template
    state = str(selected.state) if selected.state else ""
    if not status["ready"]:
        if status["hasProductBinding"] and not status["productMatches"]:
            raise ReportUnavailable("已保存的固定榜单对应其他商品或本商品标识尚未解析。请为当前商品选择并绑定官方视频成交金额榜。")
        missing = "、".join(item for item, ready in (("有效的授权浏览器状态文件", status["hasSession"]),
                                                   ("官方商品 GMV 榜单地址", status["hasTemplate"])) if not ready)
        raise ReportUnavailable(f"百应自动读取缺少{missing}。可在本步点「导入来源数据」上传百应 CSV/XLSX，"
                                "或请管理员在设置中完成百应官方登录和榜单绑定。")
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
    fixed = status["hasProductBinding"]
    if not fixed and not ("{productUrl}" in tpl or ("{productId}" in tpl and sku)):
        raise ReportUnavailable("百应榜单地址需要绑定当前商品链接或可解析的商品 ID。")
    url = selected.report_url if fixed else tpl.replace("{productUrl}", quote(url, safe="")).replace("{productId}", sku or "")
    if not is_buyin(url):
        raise ReportUnavailable("榜单地址需要指向巨量百应。")
    try:
        with sync_playwright() as browser_api:
            options=launch_options(browser_api.chromium)
            if options is None:
                raise ReportUnavailable("未找到可用的浏览器，请管理员安装 Playwright Chromium、Microsoft Edge 或 Chrome。")
            browser = browser_api.chromium.launch(**options)
            context = None
            try:
                context = browser.new_context(storage_state=state, locale="zh-CN")
                from buyin_session import restore
                restore(context, state_path=state)
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=18000)
                if not is_buyin(page.url) or urlsplit(page.url).path != urlsplit(url).path:
                    raise ReportUnavailable("百应登录态失效或未进入该商品的 GMV 榜单。")
                if not fixed and not report_scope_preserved(tpl, url, page.url):
                    raise ReportUnavailable("百应跳转后无法确认榜单对应的商品。")
                if fixed or sku and "{productId}" in tpl:
                    from buyin_scope import NeedsPage, verify_report
                    # SPA navigation can finish before the GMV video's row arrives.
                    try:
                        page.locator('table:visible a[href*="/video/"]:visible,[role="table"]:visible a[href*="/video/"]:visible,'
                                     '[role="grid"]:visible a[href*="/video/"]:visible').first.wait_for(timeout=12000)
                    except PlaywrightTimeout as exc:
                        raise ReportUnavailable("百应当前页面没有可读的视频成交金额榜。请检查本商品榜单及账号权限，或导入官方导出。") from exc
                    try:
                        confirmed = verify_report(page, sku)
                    except NeedsPage as exc:
                        raise ReportUnavailable(str(exc)) from exc
                    if confirmed.get("productId") != sku:
                        raise ReportUnavailable("重新打开的官方榜单未能确认当前商品，请重新绑定。")
                    source = confirmed["reportUrl"]
                    rows = extract_rows(page, task, source, fixed_sku=sku, coverage=None)
                    return {"sourceUrl": source, "rows": rows}
                return {"sourceUrl": page.url, "rows": extract_rows(page, task, page.url)}
            finally:
                if context is not None:
                    context.close()
                browser.close()
    except PlaywrightTimeout as exc:
        raise ReportUnavailable("未能读取百应 GMV 表格，请检查登录态、账号权限及榜单地址。") from exc