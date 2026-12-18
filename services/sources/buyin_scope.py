"""Verify the product shown in an official Buyin GMV video table."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

BUYIN = "buyin.jinritemai.com"
PRODUCT_KEYS = {"productid", "goodsid", "itemid"}
SAFE_OPTIONS = {"page", "pageno", "pagenum", "pagesize", "limit", "offset", "sort", "sortby", "order",
                "orderby", "tab", "type", "rangetype", "datetype", "startdate", "enddate", "starttime",
                "endtime", "period"}
PRODUCT_PATH = re.compile(r"/(?:product|item|goods)/(?:detail/)?([0-9]+)(?=/|$)", re.I)
LOGIN_PATH = re.compile(r"login|passport|oauth|roles-select|sign-in", re.I)
VIDEO = re.compile(r"https://(?:www\.)?douyin\.com/video/[0-9]+(?:[/?#].*)?$")
GMV = re.compile(r"(?:本品|视频)?(?:成交金额|支付金额|GMV)(?:[（(](?:元|万元|亿元|分)[）)])?", re.I)


class NeedsPage(Exception):
    """The operator can change the page without abandoning the authorized session."""


def host(url):
    try:
        p = urlsplit(url)
        return (p.hostname or "").lower() if p.scheme == "https" and p.port in (None, 443) and not p.username and not p.password else ""
    except (ValueError, TypeError):
        return ""


def _product_parameter(key, path):
    normalized = key.replace("_", "").lower()
    return normalized in PRODUCT_KEYS or (normalized == "id" and re.search("product|item|goods", path, re.I))


def report_address(url, sku):
    if host(url) != BUYIN or not re.fullmatch(r"[0-9]{1,32}", sku) or len(url) > 8192 or any(ch in url for ch in "{}"):
        raise NeedsPage("请在百应官方工作台打开当前商品的 GMV 视频榜单。")
    p = urlsplit(url)
    frag = urlsplit(p.fragment)
    if frag.netloc or frag.scheme or LOGIN_PATH.search(p.path + frag.path):
        raise NeedsPage("当前是登录或账号选择页，请进入工作台后打开商品 GMV 视频榜单。")
    selectors = []
    fixed_links = []

    def route(part):
        def replace(match):
            selectors.append(match[1])
            return match[0][:-len(match[1])] + "{productId}"
        path = PRODUCT_PATH.sub(replace, part.path)
        pairs = []
        try:
            query = parse_qsl(part.query, max_num_fields=150)
        except ValueError as exc:
            raise NeedsPage("当前榜单地址参数无法核对，请从官方商品详情打开榜单。") from exc
        for key, value in query:
            if key == "id" and part.path == "/dashboard/merch-picking-library/merch-promoting":
                if not re.fullmatch(r"[0-9]{1,32}", value) or any(name == "id" for name, _ in pairs):
                    raise NeedsPage("商品推广详情中的推广编号无效或不唯一。")
                # This is the promotion's ID. The displayed merchandise still needs its own SKU evidence.
                pairs.append((key, value))
                fixed_links.append(value)
            elif _product_parameter(key, part.path):
                selectors.append(value)
                pairs.append((key, "{productId}"))
            elif key.replace("_", "").lower() in {"producturl", "goodsurl", "itemurl"}:
                # These selectors are supported by the collector's explicit URL configuration.
                # Dropping a contradictory selector here could change the scope upon replay.
                identities = product_link_ids(value)
                if identities != {sku}:
                    raise NeedsPage("榜单地址中的商品链接与本任务不一致或无法核实。")
                nested = urlsplit(value)
                if nested.fragment or any(not (_product_parameter(name, nested.path) or name == "id")
                                          for name, _ in parse_qsl(nested.query)):
                    raise NeedsPage("商品链接含额外参数，请使用百应商品详情中的榜单入口。")
                # Preserve the actual referenced link; never use a fixed nested SKU as a template.
                pairs.append((key, value))
                fixed_links.append(value)
            elif key.replace("_", "").lower() in SAFE_OPTIONS and re.fullmatch(r"[\w:,. -]{1,64}", value):
                pairs.append((key, value))
        return path, urlencode(pairs, safe="{}")

    path, query = route(p)
    fpath, fquery = route(frag)
    if any(value != sku for value in selectors):
        raise NeedsPage("当前榜单对应其他商品，请切换至本任务的商品。")
    clean = urlunsplit(("https", BUYIN, path, query, fpath + ("?" + fquery if fquery else "")))
    return (clean.replace("{productId}", sku), clean if selectors and not fixed_links else None)


def make_template(url, sku):
    _, template = report_address(url, sku)
    if not template:
        raise NeedsPage("当前地址没有可替换的商品编号，请核对榜单显示的当前商品。")
    return template


def product_link_ids(url):
    domain = host(url)
    if domain not in {BUYIN, "haohuo.jinritemai.com", "www.douyin.com", "douyin.com", "www.jinritemai.com"}:
        return set()
    parsed = urlsplit(url)
    ids = set()
    for part in (parsed, urlsplit(parsed.fragment)):
        if (part is not parsed and (part.scheme or part.netloc)) or LOGIN_PATH.search(part.path):
            return set()
        ids.update(PRODUCT_PATH.findall(part.path))
        for key, value in parse_qsl(part.query):
            trade_id = key == "id" and domain == "haohuo.jinritemai.com" and part.path in (
                "/ecommerce/trade/detail/index.html", "/views/product/item2")
            if (_product_parameter(key, part.path) and re.search("product|item|goods", part.path, re.I)) or trade_id:
                ids.add(value)
    return ids if ids and all(re.fullmatch(r"[0-9]{1,32}", value) for value in ids) else set()


# Inspect only the bound table, its explicit caption/label and an unambiguous
# nearby current-product selector. Return narrowly extracted IDs and product
# links. Video descriptions, recommendation cards and search inputs are excluded.
_TABLE_EVIDENCE = r"""
table => {
  const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden';
  const text = e => e.innerText || '';
  const ids = [], links = [], rows = [];
  const accountScope = /我的(?:作品|带货|成交|视频|经营)|本账号(?:作品|视频|成交)|个人经营数据|账号经营数据/;
  let personal = accountScope.test(table.getAttribute('aria-label') || '');
  const idLabel = /(?:商品|货品)\s*(?:ID|编号|编码)\s*[:：#]?\s*([0-9]{1,32})(?![0-9])/gi;
  const details = (el, bare = false) => {
    const found = [...text(el).matchAll(idLabel)].map(m => m[1]);
    if (bare && /^[0-9]{1,32}$/.test(text(el).trim())) found.push(text(el).trim());
    const a = [...el.querySelectorAll('a[href]')];
    if (el.matches('a[href]')) a.push(el);
    return {ids: found, links: a.filter(visible).map(link => link.href)};
  };
  const add = el => {
    if (!visible(el)) return;
    const item = details(el);
    ids.push(...item.ids); links.push(...item.links);
  };
  const videoLinks = [...table.querySelectorAll('a[href]')].filter(visible).map(a => a.href);
  const headers = [...table.querySelectorAll('thead th,[role=columnheader]')].filter(visible)
                   .map(el => text(el).replace(/\s/g, ''));
  const cols = headers.map((v,i) => /^(?:关联商品|带货商品|商品|货品)(?:ID|编号|编码|链接|信息|详情|名称)?$/i.test(v) ? i : -1).filter(i => i >= 0);
  if (cols.length) {
    for (const row of table.querySelectorAll('tbody tr,[role=row]')) {
      const cells = [...row.querySelectorAll('td,[role=cell],[role=gridcell]')];
      if (!visible(row) || !cells.length) continue;
      const evidence = {ids: [], links: []};
      for (const i of cols) if (visible(cells[i])) {
        const item = details(cells[i], /ID|编号|编码/i.test(headers[i]));
        evidence.ids.push(...item.ids); evidence.links.push(...item.links);
      }
      rows.push(evidence);
    }
  }
  for (const el of table.querySelectorAll(':scope > caption')) {
    if (visible(el) && accountScope.test(text(el))) personal = true;
    add(el);
  }
  for (const id of (table.getAttribute('aria-labelledby') || '').split(/\s+/)) {
    const el = document.getElementById(id);
    if (el && !el.contains(table)) {
      if (visible(el) && accountScope.test(text(el))) personal = true;
      add(el);
    }
  }
  const region = table.closest('section,article,[role=region],[role=tabpanel]');
  for (let section=table.parentElement, depth=0; section && depth < 5; section=section.parentElement, depth++) {
    if (section.matches('body,html,main') || [...section.querySelectorAll('table,[role=table],[role=grid]')].filter(visible).length !== 1) break;
    for (const el of section.querySelectorAll('header,[role=heading],h1,h2,h3,h4')) {
      if (!visible(el) || table.contains(el) || el.contains(table) || text(el).length > 260 ||
          el.closest('aside,nav,[role=listbox],[role=list]') ||
          el.closest('section,article,[role=region],[role=tabpanel]') !== region) continue;
      if (accountScope.test(text(el))) personal = true;
      if (/(?:商品详情|商品分析|商品视频|视频榜单|视频排名|带货视频|成交金额|GMV)/i.test(text(el)) &&
          /(?:商品|货品)\s*(?:ID|编号|编码)/i.test(text(el))) add(el);
    }
    for (const control of section.querySelectorAll('select,[role=combobox]')) {
      if (!visible(control) || table.contains(control) || control.closest('section,article,[role=region],[role=tabpanel]') !== region) continue;
      const labels = [...(control.labels || [])].map(text).join(' ') + ' ' +
          (control.getAttribute('aria-label') || '') + ' ' +
          (control.getAttribute('aria-labelledby') || '').split(/\s+/).map(id => document.getElementById(id)?.innerText || '').join(' ');
      if (!/(?:当前商品|已选商品|选择商品|筛选商品|所选商品)/.test(labels)) continue;
      if (control.matches('select')) {
        for (const option of control.selectedOptions) {
          ids.push(...[...option.text.matchAll(idLabel)].map(m => m[1]));
          if (/^[0-9]{1,32}$/.test(option.text.trim())) ids.push(option.text.trim());
        }
      } else add(control);
    }
    // Text labels must be small, displayed controls outside the results table.
    for (const label of section.querySelectorAll('div,label,dt,span,strong,b,h1,h2,h3,h4,[role=heading]')) {
      if (table.contains(label) || label.contains(table) || !visible(label) || label.closest('aside,nav,[role=listbox],[role=list]')) continue;
      if (label.closest('section,article,[role=region],[role=tabpanel]') !== region) continue;
      const t = text(label).trim();
      if (t.length > 200 || label.querySelector('input,textarea,ul,[role=listbox],table')) continue;
      if (!/^(?:当前商品|已选商品|所选商品|选中商品|正在分析的商品)(?:\s*[:：]|\s*ID\s*[:：]?|\s*编号\s*[:：]?|$)/i.test(t)) continue;
      let container = label;
      const parent = label.parentElement;
      if (parent && !parent.contains(table) && text(parent).length <= 240 &&
          !parent.querySelector('input,textarea,ul,[role=listbox],table')) container = parent;
      add(container);
      const explicit = text(container).match(/(?:当前商品|已选商品|所选商品|选中商品)\s*(?:ID|编号)?\s*[:：]\s*([0-9]{1,32})(?![0-9])/i);
      if (explicit) ids.push(explicit[1]);
    }
    if (section === region) break;
  }
  return {ids, links, rows, headers, videoLinks, personal};
}
"""


def _identities(item):
    ids = set(item["ids"])
    for link in item["links"]:
        ids.update(product_link_ids(link))
    return ids


def _table(page, sku, bound_url, settlement=False):
    accepted = []
    for table in page.locator('table,[role="table"],[role="grid"]').all():
        if not table.is_visible():
            continue
        info = table.evaluate(_TABLE_EVIDENCE)
        metric = any(header in {"本品结算金额", "结算金额"} for header in info["headers"]) if settlement else any(
            GMV.fullmatch(header) for header in info["headers"])
        video_evidence = any(VIDEO.fullmatch(url) for url in info["videoLinks"])
        if settlement:
            video_evidence = video_evidence or any(name in {"视频", "视频信息", "视频标题", "带货视频"} for name in info["headers"])
        if info["personal"] or not (metric and video_evidence):
            continue
        heading = _identities(info)
        rows = [_identities(row) for row in info["rows"]]
        if any(identity - {sku} for identity in [heading, *rows]):
            continue
        all_rows_bound = bool(rows) and all(identity == {sku} for identity in rows)
        if bound_url or heading == {sku} or all_rows_bound:
            accepted.append(table)
    return accepted[0] if len(accepted) == 1 else None


def scoped_gmv_table(page, sku):
    try:
        _, template = report_address(page.url, sku)
    except NeedsPage:
        return None
    return _table(page, sku, bool(template))


def scoped_settlement_table(page, sku, promotion_id=None):
    try:
        url, template = report_address(page.url, sku)
    except NeedsPage:
        return None
    parsed = urlsplit(url)
    expected = str(promotion_id or "")
    promotion_matches = (parsed.path == "/dashboard/merch-picking-library/merch-promoting"
                         and re.fullmatch(r"[0-9]{1,32}", expected)
                         and [v for k, v in parse_qsl(parsed.query) if k == "id"] == [expected])
    return _table(page, sku, bool(template or promotion_matches), settlement=True)


def verify_report(page, sku):
    url, template = report_address(page.url, sku)
    if _table(page, sku, bool(template)) is None:
        raise NeedsPage("请在本任务商品详情中选择视频 GMV 榜单，确认有成交金额列及作品链接；若地址没有商品编号，榜单还需显示已选商品编号或官方商品链接。也可导入百应导出的 CSV/XLSX。")
    if template:
        return {"mode": "template", "productId": sku, "reportUrl": url, "template": template}
    return {"mode": "product", "productId": sku, "reportUrl": url}
