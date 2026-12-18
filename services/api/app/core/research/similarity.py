"""Classify the items attached to a video before admitting it to a product sample."""
import math
import re
import unicodedata
from urllib.parse import urlsplit

from sqlalchemy.exc import SQLAlchemyError

from app.core.errors import ApiError
from app.core.knowledge import _embed_many
from app.core.model_settings import effective_llm_config
from app.core.research.evidence import FORMATS, ingest, merge_discovery_leads, on_domain, product_key, publication_day, summarize, video_key
from app.core.research.categories import related_category

# BGE-M3 cosine thresholds are specific to product titles, not video captions.
TITLE_MIN, CATEGORY_MIN = .65, .65
BATCH = 32
CARD_SOURCES = {"video_anchor", "platform_card", "product_card", "publisher_link", "authorized_report"}
LINK = re.compile(r'https?://[^\s<>"，。！？、（）【】]+', re.I)
ACCESSORIES = re.compile(r"配件|替换|替代芯|替芯|保护套|清洁刷|收纳袋|专用刷|杯[刷套架]|手机壳|贴膜|转接头|空瓶|适用于|兼容")


def _key(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme in ("http", "https") and parsed.hostname and not parsed.username and not parsed.password:
            return product_key(value)
    except ValueError:
        pass
    return None


def _normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _cos(a, b):
    denom = math.hypot(*a) * math.hypot(*b)
    return 0.0 if denom == 0.0 else sum(x * y for x, y in zip(a, b)) / denom


def _title_relevant(product, category, title, vectors):
    if any(word not in product + category for word in ACCESSORIES.findall(title)):
        return False
    title_score = _cos(vectors[product], vectors[title])
    if not category:
        return title_score >= .83
    category_score = _cos(vectors[category], vectors[title])
    if len(category) >= 2 and _normalized(category) in _normalized(title):
        return title_score >= .61 and category_score >= .60
    return title_score >= TITLE_MIN and category_score >= CATEGORY_MIN


async def _evaluate(product, category, titles):
    decisions = {}
    if not product or not titles:
        return decisions
    try:
        cfg = await effective_llm_config()
        if "bge-m3" not in (cfg.get("embedModel") or "").lower():
            return decisions
        anchors = list(dict.fromkeys(t for t in (product, category) if t))
        vectors = dict(zip(anchors, await _embed_many(anchors, cfg), strict=True))
        for start in range(0, len(titles), BATCH):
            batch = titles[start:start + BATCH]
            candidates = dict(zip(batch, await _embed_many(batch, cfg), strict=True))
            space = {**vectors, **candidates}
            for title in batch:
                decisions[title] = _title_relevant(product, category, title, space)
    except (ApiError, SQLAlchemyError, OSError):
        # Keep confirmed identities and any earlier completed batches on service failure.
        pass
    return decisions


def _published_purchase_link(row, targets):
    # The official Douyin cart result takes precedence over links mentioned in text.
    page = row.get("url") or ""
    if not _key(page) or on_domain(page, "douyin.com") or on_domain(page, "iesdouyin.com") or row.get("commerce") is not True:
        return None
    for link in LINK.findall(_text(row.get("description"))):
        link = link.rstrip(").,;”’」』")
        if _key(link) in targets:
            return link
    return None


def _missing(task, row):
    if not _key(row.get("url")) or not _text(row.get("title")) or not _text(row.get("platform")):
        return "视频来源、标题或平台"
    try:
        day = publication_day(row.get("publishedAt"))
    except (TypeError, ValueError, AttributeError):
        return "发布日期"
    if not task["windowStart"] <= day <= task["windowEnd"]:
        return "近三个月内的发布日期"
    if type(row.get("likes")) is not int or row["likes"] < 0:
        return "实际点赞数"
    if row.get("format") not in FORMATS:
        return "视频形式"
    if row.get("commerce") is False:
        return "一致的带货状态"
    return None


def _merge(rows, leads, *, verified=False):
    records = {}
    for item in [*leads, *rows]:
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not _key(url):
            continue
        row = records.setdefault(video_key(url), {})
        cards = [] if verified and item.get("cardChecked") else row.get("productCards", [])
        row.update({k: v for k, v in item.items() if v is not None and k != "productCards"})
        # Preserve multi-product carts and distinct promotions for the same SKU.
        known = {(c.get("url"), c.get("promotionId"), c.get("source")): c for c in cards}
        for card in item.get("productCards") or []:
            if isinstance(card, dict):
                key = (card.get("url"), card.get("promotionId"), card.get("source"))
                known[key] = {**known.get(key, {}), **{k:v for k,v in card.items() if v is not None and v != ""}}
        row["productCards"] = list(known.values())
    return records.values()


async def annotate_discovery(task, rows, leads):
    """Return (eligible, leads). Only attached product URLs and their own titles establish a match.

    card.matched means the same product identity. A different purchase URL may be similar by title.
    For either match, matchedProductUrl preserves the actual source URL. A bare task URL on a video
    or report is never a substitute for the attached item. Labels/scores supplied by callers are ignored.
    """
    from app.core.research.product_identity import product_urls
    targets = {_key(url) for url in product_urls(task)} - {None}
    product = _text(task.get("productName"))
    category = _text(task.get("category"))
    candidates = _merge(rows, leads)
    pending, titles = [], {}
    for row in candidates:
        for field in ("matchType", "matchedProductTitle", "matchedProductUrl", "productMatchSource"):
            row.pop(field, None)
        cards = row["productCards"]
        exact = None
        for card in cards:
            key = _key(card.get("url"))
            trusted = card.get("source", "authorized_report") in CARD_SOURCES
            same = bool(trusted and key and key in targets)
            card.update(matched=same, relation="same" if same else "unknown",
                        matchReason="购买链接对应原商品。" if same else "尚未核对为同款或相似商品。")
            if same and exact is None:
                exact = card
        published = _published_purchase_link(row, targets) if not exact else None
        if not exact and not published:
            for card in cards:
                if _key(card.get("url")) and card.get("source", "authorized_report") in CARD_SOURCES:
                    name = _text(card.get("title"))
                    if name and not related_category(category,name):
                        titles[name] = None
        pending.append((row, exact, published))
    decisions = await _evaluate(product, category, list(titles))
    eligible, remaining = [], []
    for row, exact, published in pending:
        match = exact
        evidence = "商品卡购买链接与任务商品对应。"
        if not match and published:
            evidence = "发布者在视频描述中附有原商品购买链接。"
        if not match and not published:
            for card in row["productCards"]:
                name = _text(card.get("title"))
                if not _key(card.get("url")) or card.get("source", "authorized_report") not in CARD_SOURCES:
                    continue
                family=related_category(category,name)
                if family or decisions.get(name):
                    reason=f"商品卡属于「{family}」品类，购买链接对应不同商品。" if family else "购买链接不同，商品标题与任务商品及品类相近。"
                    card.update(relation="similar", matchReason=reason)
                    if match is None:
                        match = card
                elif name in decisions:
                    card["matchReason"] = "商品标题与任务商品的对应关系不足，或可能是配件。"
                elif name:
                    card["matchReason"] = "尚无可用的商品标题比对结果。"
            if match:
                family=related_category(category,match["title"])
                evidence = (f"所附商品《{match['title']}》属于「{family}」品类。" if family else
                            f"所附商品《{match['title']}》与《{product}》的商品标题相近。")
        if match or published:
            relation = "same" if exact or published else "similar"
            row.update(productRelation=relation, matchType="same_product" if relation=="same" else "similar_product",
                       matchedProductUrl=match["url"] if match else published,
                       productMatchSource=match.get("source", "authorized_report") if match else "publisher_link")
            if match and match.get("title"):
                row["matchedProductTitle"] = match["title"]
            missing = _missing(task, row)
            if missing:
                evidence += f" 尚缺{missing}，暂列线索。"
            else:
                row["commerce"] = True
                row["productUrl"] = row["matchedProductUrl"]
        else:
            row["productRelation"] = "unknown"
            missing = True
            evidence = ("未取得可确认的商品标题及同类关系。" if row["productCards"] else "未取得来源所附商品的购买链接。")
        row["matchReason"] = row["productMatchReason"] = evidence
        (remaining if missing else eligible).append(row)
    return eligible, remaining


async def refresh_product_matches(task):
    """Reuse the saved cart observations after an operator corrects the product description."""
    report = task.get("sourceReports", {}).get("discovery", {})
    leads = report.get("leads", [])
    similar = [v for v in task["discoveryPool"] if v.get("matchType") == "similar_product"]
    if not leads and not similar:
        return
    eligible, remaining = await annotate_discovery(task, similar, leads)
    keep = {v["id"] for v in eligible if "id" in v}
    task["discoveryPool"] = [v for v in task["discoveryPool"] if
                             v.get("matchType") != "similar_product" or v["id"] in keep]
    if eligible:
        ingest(task, "discovery", {"sourceUrl": report.get("sourceUrl") or task["productUrl"] or eligible[0]["url"], "rows": eligible})
    else:
        task["discovery"] = summarize(task["discoveryPool"], task["sampleSize"])
    task.setdefault("sourceReports", {}).setdefault("discovery", {})["leads"] = merge_discovery_leads(task, remaining)