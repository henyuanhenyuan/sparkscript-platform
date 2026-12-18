"""Read the product's official video settlement ranking in the operator's open Buyin page."""
import re
from datetime import date, datetime, timezone, timedelta
from urllib.parse import parse_qs, urlsplit

from buyin import GMV_HEADER, ReportUnavailable, current_period, later_page, source_money
from buyin_scope import BUYIN, VIDEO, host, report_address, scoped_settlement_table


class PublicWorkMissing(ReportUnavailable):
    """A verified product row has no accessible public work link."""


def open_product_video_table(page, sku, promotion_id):
    """Open the public-facing controls of this task's verified official promotion detail."""
    if not promotion_id:
        return
    report, _ = report_address(page.url, sku)
    parsed = urlsplit(report)
    if (parsed.path != "/dashboard/merch-picking-library/merch-promoting"
            or parse_qs(parsed.query).get("id") != [promotion_id]):
        return
    tab = page.get_by_role("tab", name="带货内容", exact=True)
    if tab.count() != 1 or not tab.is_visible():
        if page.locator('table:visible,[role=table]:visible,[role=grid]:visible').count():
            return  # A report may already be displayed without a content switcher.
        from playwright.sync_api import TimeoutError
        from buyin_scope import NeedsPage
        try:
            tab.wait_for(state="visible", timeout=8000)
        except TimeoutError as exc:
            raise NeedsPage("本商品的「带货内容」尚未加载，请保留原窗口，等商品详情出现后再核对。") from exc
    if tab.get_attribute("aria-selected") != "true":
        tab.click(timeout=2500)
    pane = page.get_by_role("tabpanel", name="带货内容", exact=True)
    pane.wait_for(state="visible", timeout=5000)
    # The SPA exposes its tab/pane before the list or card controls have loaded.
    pane.locator('table:visible,[role=table]:visible,[role=grid]:visible,[class*="__listIcon_"]:visible').first.wait_for(timeout=8000)
    video = pane.get_by_role("button", name="视频", exact=True)
    if video.count() == 1 and video.is_visible() and not re.search("active", video.get_attribute("class") or "", re.I):
        video.click(timeout=2500)
    month = pane.get_by_text("近30天", exact=True)
    if month.count() == 1 and month.is_visible():
        month.click(timeout=2500)
    if not pane.locator('table:visible,[role=table]:visible,[role=grid]:visible').count():
        # In the official card view the display-mode icon has no accessible label.
        # Only use the unique list icon inside this product's content tab.
        switch = pane.locator('[class*="__listIcon_"]:visible')
        if switch.count() == 1:
            switch.click(timeout=2500)
    table = pane.locator('table:visible,[role=table]:visible,[role=grid]:visible').first
    table.wait_for(timeout=8000)
    table.locator('tbody tr:visible,[role=rowgroup] [role=row]:visible').filter(
        has=page.locator('td,[role=cell],[role=gridcell]')).first.wait_for(timeout=8000)


def _descending(column):
    return column.evaluate("""el => el.getAttribute('aria-sort') === 'descending'
        || !!el.querySelector('.ant-table-column-sorter-down.active,.semi-table-sort-icon-desc.active')
        || [...el.querySelectorAll('[aria-pressed=true],[aria-checked=true]')].some(
            n => /降序|从高到低/.test(n.getAttribute('aria-label') || n.title || n.innerText || ''))""")


def video_address(row, page):
    candidates = set()
    for href in row.locator("a[href]:visible").evaluate_all("nodes => nodes.map(a => a.href)"):
        if VIDEO.fullmatch(href):
            candidates.add(urlsplit(href).path.split("/")[2])
        elif host(href) == BUYIN:
            # Some official links open a video detail inside Buyin. Only a field explicitly
            # identifying the work is a usable Douyin video ID.
            query = parse_qs(urlsplit(href).query)
            for field in ("aweme_id", "awemeId"):
                candidates.update(v for v in query.get(field, ()) if re.fullmatch(r"[0-9]{1,32}", v))
    if not candidates:
        # The official list may use a button: 操作 → 视频详情 opens a new public Douyin tab.
        details = row.get_by_text("视频详情", exact=True)
        if details.count() == 1 and details.is_visible():
            from playwright.sync_api import TimeoutError
            popup = None
            try:
                with page.expect_popup(timeout=4000) as pending:
                    details.click(timeout=2500)
                popup = pending.value
                popup.wait_for_url(lambda url: bool(VIDEO.fullmatch(url)), timeout=6000, wait_until="commit")
                candidates.add(urlsplit(popup.url).path.split("/")[2])
            except TimeoutError as exc:
                raise PublicWorkMissing("「视频详情」未打开可核实的公开作品链接，请保留商品榜单并重试。") from exc
            finally:
                if popup is not None and not popup.is_closed():
                    popup.close()
    if not candidates:
        raise PublicWorkMissing("该行没有可核实的抖音作品链接，请从官方视频详情复制作品链接，或导入带链接的百应榜单。")
    if len(candidates) != 1:
        raise ReportUnavailable("同一行显示多个不同作品地址，请检查官方榜单。")
    return "https://www.douyin.com/video/" + candidates.pop()


def settlement_period(page, sku, table, observed_on):
    try:
        precise = current_period(page, sku, table)
    except ReportUnavailable as exc:
        if "显示明确的统计开始和结束日期" not in str(exc):
            raise
        # Only accept a checked/selected control in the table's region. Both 7-day and
        # 30-day labels may be visible even when 7 days is selected.
        selected = table.evaluate("""table => {
            let parent = table.parentElement;
            for (let depth = 0; parent && depth < 6; depth++, parent = parent.parentElement) {
                if (parent.matches('main,body,html') || [...parent.querySelectorAll('table,[role=table],[role=grid]')]
                        .filter(t => t.getClientRects().length).length !== 1) break;
                const controls = [...parent.querySelectorAll('input:checked,[aria-checked=true],[aria-pressed=true],[aria-selected=true],option:checked,[class*="activeItem"]')];
                for (const el of controls) {
                    const label = el.labels?.[0] || el.closest('label') || el;
                    if ((label.getClientRects().length || el.closest('select')?.getClientRects().length)
                            && [el.getAttribute('aria-label'), label.innerText, el.textContent].some(t => t?.trim() === '近30天')) return true;
                }
                if (parent.matches('section,article,[role=tabpanel],[role=region]')) break;
            }
            return false;
        }""")
        if not selected:
            raise ReportUnavailable("请在本商品视频列表明确选中「近30天」，或显示统计起止日期。") from exc
        return {"periodLabel": "近30天", "observedOn": observed_on}
    if (date.fromisoformat(precise["periodEnd"]) - date.fromisoformat(precise["periodStart"])).days != 29:
        raise ReportUnavailable("请在带货视频榜选择近30天，确认榜单显示的统计起止日期。")
    return precise


def settlement_snapshot(page, sku, promotion_id=None):
    from playwright.sync_api import expect
    report_url, _ = report_address(page.url, sku)

    def scoped_table():
        table = scoped_settlement_table(page, sku, promotion_id)
        if table is None:
            raise ReportUnavailable("请在本商品的「带货内容」打开视频列表，核对本品结算金额列和所选商品。")
        return table

    table = scoped_table()
    observed_at = datetime.now(timezone(timedelta(hours=8)))
    observed_on = observed_at.date().isoformat()
    period = settlement_period(page, sku, table, observed_on)
    header = table.locator('thead th,[role="columnheader"]')
    columns = [re.sub(r"\s+", "", text) for text in header.all_inner_texts()]

    def index(*names):
        return next((i for i, name in enumerate(columns) if name in names), None)

    settlement = index("本品结算金额", "结算金额")
    rank_col = index("本品结算金额排名", "结算金额排名")
    volume = index("本品销量", "销量", "商品销量")
    title = index("视频", "作品", "视频标题", "作品信息", "视频信息", "视频/图文信息", "视频作品", "带货视频")
    creator = index("带货达人", "达人昵称", "达人信息", "作者", "作者信息", "创作者")
    description = index("视频原始描述", "完整描述", "视频完整描述", "原始描述", "视频描述")
    gmv = next((i for i, name in enumerate(columns) if GMV_HEADER.fullmatch(name)), None)
    if settlement is None or sum(name in {"本品结算金额", "结算金额"} for name in columns) != 1:
        raise ReportUnavailable("无法唯一确定本品结算金额列。")
    if rank_col is None:
        for _ in range(2):
            if _descending(header.nth(settlement)):
                break
            header.nth(settlement).click(timeout=2000)
            try:
                expect(header.nth(settlement)).to_have_attribute("aria-sort", "descending", timeout=700)
            except AssertionError:
                pass
        page_numbers = page.locator('[aria-current=page]:visible').all_inner_texts()
        if later_page(page.url) or any(n.strip().isdigit() and int(n.strip()) > 1 for n in page_numbers):
            raise ReportUnavailable("请从结算金额榜第一页读取前十条。")
    product = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + sku
    results = {}
    for page_index in range(10):
        table = scoped_table()
        current_header = table.locator('thead th,[role="columnheader"]')
        if ([re.sub(r"\s+", "", name) for name in current_header.all_inner_texts()] != columns
                or settlement_period(page, sku, table, observed_on) != period):
            raise ReportUnavailable("读取期间商品榜单的列或统计期间改变，请重新确认。")
        if rank_col is None and not _descending(current_header.nth(settlement)):
            raise ReportUnavailable("请确认「本品结算金额」已按从高到低排序，再读取前十条视频。")
        rows = table.locator('tbody tr:visible,[role=rowgroup] [role=row]:visible').filter(
            has=page.locator('td,[role=cell],[role=gridcell]'))
        for row in rows.all():
            cells = row.locator('td,[role=cell],[role=gridcell]')
            if cells.count() != len(columns):
                raise ReportUnavailable("视频行与榜单列无法对应，请重新加载榜单。")
            rank = len(results) + 1
            if rank_col is not None:
                raw_rank = cells.nth(rank_col).inner_text().strip()
                if not raw_rank.isdecimal():
                    raise ReportUnavailable("官方结算排名无法核对。")
                rank = int(raw_rank)
                if rank > 10:
                    continue
            try:
                url = video_address(row, page)
            except PublicWorkMissing:
                # Only the authenticated product's full, first-page ranked observation is eligible
                # for analysis without a public link. Identity is verified below against all ten creator/caption/date records.
                numbers = page.locator('[aria-current=page]:visible').all_inner_texts()
                if (creator is None or title is None or page_index or not _descending(current_header.nth(settlement))
                        or later_page(page.url) or any(n.strip().isdigit() and int(n.strip()) > 1 for n in numbers)):
                    raise
                url = None
            raw = cells.nth(settlement).inner_text().strip()
            if not re.search(r"[0-9]", raw) or len(raw) > 80:
                raise ReportUnavailable("该行的本品结算金额未显示数值或档位。")
            item = {"url": url, "platform": "抖音", "productUrl": product, "sourceUrl": report_url,
                    "commerce": True, "rankingMetric": "settlement", "settlementRank": rank,
                    "settlementAmountText": raw, "settlementSortEvidence": "source_rank" if rank_col is not None else "descending_column",
                    "title": cells.nth(title).inner_text().strip()[:1000] if title is not None else "抖音视频 " + url.rsplit("/", 1)[1],
                    "description": "", **period}
            if creator is not None:
                item["author"] = cells.nth(creator).inner_text().strip()
            if description is not None:
                cell = cells.nth(description)
                original = cell.get_attribute("title") or cell.text_content() or ""
                if not original.rstrip().endswith(("…", "...")):
                    item["description"] = original
            if title is not None and columns[title] == "视频信息":
                content = cells.nth(title).inner_text().strip()
                visible = re.fullmatch(r"([\s\S]+?)\s*视频发布时间\s*[：:]?\s*(\d{4}[/-]\d{1,2}[/-]\d{1,2})", content)
                if visible:
                    caption, published = visible.groups()
                    if not item["description"] and not caption.rstrip().endswith(("...", "…")):
                        item.update(title=caption[:1000], description=caption, descriptionSourceUrl=report_url)
                    try:
                        item["publishedAt"] = date(*(int(n) for n in re.split(r"[/-]", published))).isoformat()
                    except ValueError as exc:
                        raise ReportUnavailable("官方视频信息栏中的发布日期无效，请核对原榜单。") from exc
            if volume is not None:
                item["salesVolumeText"] = cells.nth(volume).inner_text().strip()
            if gmv is not None:
                value = cells.nth(gmv).inner_text().strip()
                try:
                    exact, unit = source_money(value, GMV_HEADER.fullmatch(columns[gmv])[1])
                except ReportUnavailable:
                    if re.search(r"\d", value):
                        item["gmvDisplayText"] = value
                else:
                    if unit:
                        item.update(gmv=str(exact), gmvMetric=columns[gmv], gmvSourceUrl=report_url,
                                    sourceAmount=value, sourceUnit=unit)
                    elif value:
                        item["gmvDisplayText"] = value
            identity = (item.get("author"), item.get("publishedAt"), item["description"])
            if not url and not all(identity):
                raise ReportUnavailable("该行的作者、发布日期、完整描述或公开作品链接不足以独立识别。")
            if url and any(other["url"] == url for other in results.values()):
                raise ReportUnavailable("结算榜出现重复作品，请重新核对分页。")
            if rank in results:
                raise ReportUnavailable("结算榜出现重复名次，请重新核对分页。")
            results[rank] = item
            if len(results) == 10:
                break
        if len(results) == 10:
            break
        next_page = page.get_by_role("button", name=re.compile(r"下一页|Next", re.I)).first
        if not rows.count() or not next_page.count() or not next_page.is_enabled():
            break
        previous = rows.first.inner_text()
        next_page.click(timeout=2500)
        expect(rows.first).not_to_have_text(previous, timeout=5000)
    ordered = sorted(results.values(), key=lambda row: row["settlementRank"])
    if [row["settlementRank"] for row in ordered] != list(range(1, 11)):
        raise ReportUnavailable(f"当前取得 {len(ordered)} 条可核实的结算记录，需要完整的官方前十名。")
    if settlement_period(page, sku, scoped_table(), observed_on) != period:
        raise ReportUnavailable("读取结束时商品榜单的统计期间已改变，请重新确认。")
    report = {"mode": "snapshot", "rankingMetric": "settlement", "productId": sku,
              "reportUrl": report_url, **period, "rows": ordered}
    if any(row["url"] is None for row in ordered):
        identities = [(r.get("author"), r.get("publishedAt"), r["description"]) for r in ordered]
        if (page_index or not all(all(identity) for identity in identities) or len(set(identities)) != 10
                or not _descending(scoped_table().locator('thead th,[role=columnheader]').nth(settlement))):
            raise ReportUnavailable("缺作品链接时，需要从本商品近30天降序首页核实十条不同的作者、日期与完整原文。")
        report.update(evidenceType="official_report_rows", sortVerified=True, sortField="本品结算金额",
                      sortDirection="desc", page=1, observedAt=observed_at.isoformat(), observedOn=observed_on,
                      periodLabel="近30天")
    return report
