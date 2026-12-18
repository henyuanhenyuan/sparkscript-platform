"""Find the exact product through the authorized Buyin selection marketplace."""
import re
import time
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error

from app.core.buyin_product_entry import PROMOTION_PAGE, promotion_page
from buyin_scope import BUYIN, PRODUCT_KEYS, NeedsPage, host, product_link_ids

PROMOTION_PATH = urlsplit(PROMOTION_PAGE).path
CATALOG_PAGE = PROMOTION_PAGE.rsplit("/", 1)[0]
CATALOG = "选品广场"
SEARCH = re.compile(r"商品\s*(?:名|编号|ID|链接|关键字|关键词)|(?:搜索|寻找|找|输入).*商品|^搜索$", re.I)
NO_PRODUCT = "在百应选品广场未核对到唯一商品。请检查本期商品链接，或导入百应官方 GMV 榜单。"
LISTING_PATH = "/pc/selection/common/material_list"
RESULT_LINK = f'a:is([href^="{PROMOTION_PATH}?"],[href^="{PROMOTION_PAGE}?"])'
CARD_EVIDENCE = r"""
(links, resultSelector) => links.map(link => {
  const ids = new Set();
  const productLinks = new Set();
  let card = link;
  for (let depth = 0; card && depth < 5 && !card.matches('main,body,html'); depth++, card = card.parentElement) {
    if (new Set([...card.querySelectorAll(resultSelector)].map(a => new URL(a.href).searchParams.get('id'))).size > 1) break;
    for (const item of [card, ...card.querySelectorAll('[data-product-id],[data-goods-id]')]) {
      if (!item.getClientRects().length) continue;
      if (item.dataset.productId) ids.add(item.dataset.productId);
      if (item.dataset.goodsId) ids.add(item.dataset.goodsId);
    }
    for (const match of (card.innerText || '').matchAll(/(?:商品\s*(?:ID|编号)|货品\s*ID)\s*[：:]?\s*(\d{1,32})(?!\d)/gi)) {
      ids.add(match[1]);
    }
    for (const item of card.querySelectorAll('a[href]')) {
      if (item.getClientRects().length) productLinks.add(item.href);
    }
    if (ids.size || card.matches('article,li,tr,[role=row]')) break;
  }
  return {href: link.href, ids: [...ids], productLinks: [...productLinks]};
})
"""


def catalog_search(page):
    field = page.get_by_role("searchbox", name=SEARCH).or_(page.get_by_role("textbox", name=SEARCH))
    return field.or_(page.get_by_placeholder(SEARCH)).and_(page.locator("input:visible")).first


def catalog_visible(page):
    if page.is_closed() or host(page.url) != BUYIN:
        return False
    catalog_route = urlsplit(page.url).path.rstrip("/") == PROMOTION_PATH.rsplit("/", 1)[0]
    heading = page.get_by_role("heading", name=CATALOG, exact=True).first
    return (catalog_route or heading.is_visible()) and catalog_search(page).is_visible()


def selection_page(page):
    if host(page.url) != BUYIN:
        raise NeedsPage("当前百应账号尚未进入官方达人选品工作台。")
    if catalog_visible(page):
        return page

    # The dashboard and the previous product can show a non-interactive menu label.
    response = page.goto(CATALOG_PAGE, wait_until="domcontentloaded", timeout=15000)
    if host(page.url) != BUYIN or (response is not None and not response.ok):
        raise NeedsPage("未能打开百应选品广场。请核对当前账号的选品权限，或导入官方 GMV 榜单。")
    catalog_search(page).wait_for(state="visible", timeout=7000)
    if not catalog_visible(page):
        raise NeedsPage("未能核对百应选品广场的搜索页。请打开本商品的官方榜单，或导入官方 GMV 榜单。")
    return page


def exact_catalog_promotions(page, sku):
    if host(page.url) != BUYIN:
        return set()
    matched = set()
    for row in page.locator(RESULT_LINK + ":visible").evaluate_all(CARD_EVIDENCE, RESULT_LINK):
        url = urlsplit(row["href"])
        query = parse_qs(url.query)
        promotion = query.get("id", [])
        if host(row["href"]) != BUYIN or url.path != PROMOTION_PATH or len(promotion) != 1 or not promotion_page(promotion[0]):
            continue
        ids = set(row["ids"])
        ids.update(value for link in row["productLinks"] for value in product_link_ids(link))
        ids.update(value for name, values in query.items()
                   if name.replace("_", "").lower() in PRODUCT_KEYS for value in values)
        if ids == {sku}:
            matched.add(promotion[0])
    return matched


def open_catalog_product(page, sku, name=None):
    """Submit a product search and open only a same-SKU official promotion link."""
    problem = None

    def observe_search(response):
        nonlocal problem
        if (host(response.url) != BUYIN or urlsplit(response.url).path != LISTING_PATH
                or response.request.resource_type not in {"xhr", "fetch"}):
            return
        if response.status == 429:
            problem = "百应选品广场提示访问频繁，请按官方提示等待后重试。"
        elif response.status == 403:
            problem = "百应选品广场提示当前账号无权访问，请核对官方账号的选品权限。"
        elif response.ok:
            try:
                payload = response.json()
            except (Error, ValueError):
                return
            if isinstance(payload, dict) and payload.get("code", payload.get("status_code")) == 11001:
                message = payload.get("msg") or payload.get("message") or payload.get("status_msg") or ""
                if isinstance(message, str) and "网络不稳定" in message:
                    problem = "百应选品广场提示当前网络不稳定。可稍后重试，或在授权窗口打开本商品的官方榜单。"

    observed_page = None
    try:
        page = selection_page(page)
        page.on("response", observe_search)
        observed_page = page
        for query in (sku, name):
            if not query or host(page.url) != BUYIN:
                continue
            search = catalog_search(page)
            search.fill(query, timeout=3000)
            submit = page.get_by_role("button", name="搜索", exact=True).and_(page.locator(":visible"))
            if submit.count() == 1:
                submit.click(timeout=2000)
            else:
                search.press("Enter", timeout=2000)
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if problem:
                    raise NeedsPage(problem)
                try:
                    matched = exact_catalog_promotions(page, sku)
                except Error:
                    matched = set()  # The official search can navigate or update in place.
                if len(matched) > 1:
                    raise NeedsPage(NO_PRODUCT)
                if matched:
                    promotion = matched.pop()
                    page.goto(promotion_page(promotion), wait_until="domcontentloaded", timeout=15000)
                    return page, promotion
                page.wait_for_timeout(200)
    except Error as exc:
        raise NeedsPage("百应选品广场的搜索暂时未能完成。请稍后重试，或导入官方 GMV 榜单。") from exc
    finally:
        if observed_page is not None:
            observed_page.remove_listener("response", observe_search)
    if problem:
        raise NeedsPage(problem)
    raise NeedsPage(NO_PRODUCT)
