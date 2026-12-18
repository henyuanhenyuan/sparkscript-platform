"""Evidence validation and deterministic business rules for a product research run."""

import calendar
import hashlib
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationError, field_validator

from app.core.errors import ApiError
from app.core.research.stages import ResearchProgress
from app.core.research.gmv import UNITS, amount, metric_header, supplement_buyin
from app.core.research.rankings import (analysis_basis, batch_metric, evidence_signature, merge_settlement,
                                        settlement_row)
from app.core.research.categories import category_terms
from app.core.research.policy import CARD_SOURCES, same_product_name

CHINA = timezone(timedelta(hours=8))
FORMATS = ("真人口播", "横屏电子音", "竖屏电子音", "竖屏极短视频")
TRACKING = {"share_token", "share_app_id", "share_author_id", "share_iid", "enter_from", "from", "timestamp"}


class ProductCard(BaseModel):
    url: HttpUrl
    productId: str = Field("", max_length=100)
    promotionId: str | None = Field(None, max_length=100)
    title: str = Field("", max_length=600)
    source: str = Field("authorized_report", max_length=100)
    matched: bool = False
    relation: str | None = Field(None, max_length=40)
    matchReason: str | None = Field(None, max_length=800)


class VideoFormatFacts(BaseModel):
    videoWidth: int | None = Field(None, gt=0, le=32768)
    videoHeight: int | None = Field(None, gt=0, le=32768)
    durationMs: int | None = Field(None, gt=0, le=86400000)
    formatEvidence: str | None = Field(None, max_length=200)
    isPhotoPost: bool | None = None


class SourceVideo(VideoFormatFacts):
    model_config = ConfigDict(extra="ignore")

    url: HttpUrl
    title: str = Field(min_length=1, max_length=4096)
    platform: str = Field(min_length=1, max_length=150)
    productUrl: HttpUrl | None = None
    productCards: list[ProductCard] = Field(default_factory=list, max_length=100)
    cardChecked: bool = False
    matchType: str | None = Field(None, max_length=40)
    matchReason: str | None = Field(None, max_length=800)
    productRelation: str | None = Field(None, max_length=40)
    matchedProductUrl: HttpUrl | None = None
    matchedProductTitle: str | None = Field(None, max_length=600)
    searchQuery: str | None = Field(None, max_length=600)
    similarityEvidence: str | None = Field(None, max_length=2000)
    matchedSellingPoints: list[str] = Field(default_factory=list, max_length=20)
    sourceUrl: HttpUrl | None = None
    publishedAt: str | None = Field(None, max_length=60)
    publicationEvidenceUrl: HttpUrl | None = None
    commerce: bool | None = Field(None, strict=True)
    likes: int | None = Field(None, ge=0, strict=True)
    format: str | None = Field(None, max_length=100)
    gmv: Decimal | None = Field(None, ge=0, max_digits=17, decimal_places=2)
    gmvMetric: str | None = Field(None,min_length=1,max_length=100)
    sourceUnit: str | None = Field(None,min_length=1,max_length=10)
    sourceAmount: str | None = Field(None,min_length=1,max_length=100)
    gmvSortEvidence: Literal["source_rank","descending_column"] | None = None
    periodStart: date | None = None
    periodEnd: date | None = None
    periodLabel: Literal["近30天"] | None = None
    observedOn: date | None = None
    sourceSnapshotId: str | None = Field(None,min_length=1,max_length=128)
    sourceRank: int | None = Field(None, gt=0)
    rankingMetric: Literal["gmv","settlement"] | None = None
    settlementRank: int | None = Field(None,gt=0,strict=True)
    settlementAmountText: str | None = Field(None,min_length=1,max_length=100)
    settlementUnit: str | None = Field(None,max_length=10)
    settlementSortEvidence: Literal["source_rank","descending_column"] | None = None
    gmvSourceUrl: HttpUrl | None = None
    gmvDisplayText: str | None = Field(None,max_length=100)
    salesVolumeText: str | None = Field(None,max_length=100)
    salesSourceUrl: HttpUrl | None = None
    description: str | None = Field(None, max_length=120_000)
    descriptionSourceUrl: HttpUrl | None = None
    transcript: str | None = Field(None, max_length=240_000)

    followerCount: int | None = Field(None, ge=0, strict=True)
    sameCategory: bool | None = Field(None, strict=True)
    sameSellingPoint: bool | None = Field(None, strict=True)
    liveClip: bool | None = Field(None, strict=True)
    feedAd: bool | None = Field(None, strict=True)
    query: str | None = Field(None, max_length=600)
    searchUrl: HttpUrl | None = None
    productEvidenceUrl: HttpUrl | None = None
    interactionEvidenceUrl: HttpUrl | None = None

    @field_validator("title", "platform")
    @classmethod
    def nonempty(cls, value: str):
        if not value.strip():
            raise ValueError("不能为空")
        return value.strip()


class OfficialSettlementVideo(SourceVideo):
    url: HttpUrl | None = None
    author: str = Field(min_length=1,max_length=300)
    officialRowId: str = Field(pattern=r"^buyin_row_[a-f0-9]{32}$")
    evidenceType: Literal["official_report_row"]
    linkStatus: Literal["pending","verified"]


def canonical_url(value: str) -> str:
    parts = urlsplit(value)
    query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                   if not k.startswith("utm_") and k not in TRACKING)
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))


def on_domain(url: str, domain: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == domain or host.endswith("." + domain)


def product_key(value: str) -> str:
    # Share links and detail pages can express the same product ID differently.
    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    if on_domain(value, "jinritemai.com") or on_domain(value, "douyin.com"):
        for key, item in parse_qsl(parts.query):
            trade_id = (key == "id" and parts.hostname == "haohuo.jinritemai.com" and parts.path in
                        {"/ecommerce/trade/detail/index.html", "/views/product/item2"})
            if (key in {"product_id", "productId"} or trade_id) and item.isdigit():
                return "douyin-product:" + item
        match = re.search(r"/(?:product|item)/(?:detail/)?(\d+)(?:/|$)", parts.path)
        if match:
            return "douyin-product:" + match[1]
    elif host in {"item.jd.com", "item.m.jd.com"}:
        match = re.fullmatch(r"/(?:product/)?(\d{1,32})\.html", parts.path)
        if match:
            return "jd-product:" + match[1]
    elif re.fullmatch(r"(?:www\.)?amazon\.(?:com|cn|co\.uk|co\.jp|de|fr|ca)", host):
        match = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)", parts.path)
        if match:
            # An ASIN identifies a listing inside the particular marketplace.
            return host.removeprefix("www.") + "-asin:" + match[1]
    else:
        retailer = None
        if host in {"item.taobao.com", "detail.tmall.com", "detail.m.tmall.com"} and parts.path.rstrip("/") == "/item.htm":
            retailer = ("taobao", "id")
        elif host in {"mobile.yangkeduo.com", "mobile.pinduoduo.com"} and parts.path == "/goods.html":
            retailer = ("pinduoduo", "goods_id")
        if retailer:
            ids = [v for k, v in parse_qsl(parts.query) if k == retailer[1]]
            if len(ids) == 1 and re.fullmatch(r"\d{1,32}", ids[0]):
                return retailer[0] + "-product:" + ids[0]
    return canonical_url(value)


def match_cards(task, row):
    from app.core.research.product_identity import product_urls
    target = {product_key(url) for url in product_urls(task)}
    for card in row.get("productCards", []):
        card["matched"] = product_key(card["url"]) in target


def verified_cards(row):
    cards = []
    for raw in row.get("productCards") or []:
        try:
            cards.append(ProductCard.model_validate(raw).model_dump(mode="json", exclude_none=True))
        except ValidationError:
            continue
    return cards


def apply_product_resolution(task, url):
    task["resolvedProductUrl"] = url


def sample_product_card(task, row):
    """Return an attached item that matches the scoped product."""
    from app.core.benchmark_carts import _product_link
    from app.core.research.product_identity import product_urls
    targets = {product_key(url) for url in product_urls(task)}
    named = exact = None
    cards = verified_cards(row)
    row["productCards"] = cards
    for card in cards:
        key = _product_link(card) if card.get("source", "authorized_report") in CARD_SOURCES else ""
        linked = bool(key and key in targets)
        same_name = bool(key and same_product_name(task.get("productName"), card.get("title")))
        card.update(matched=linked, relation="same" if linked or same_name else "unknown",
                    matchReason="挂车链接已核实为本商品。" if linked else
                    "商品名称与本任务相同。" if same_name else "挂车商品身份未核实。")
        if linked and exact is None:
            exact = card
        if same_name and named is None:
            named = card
    return exact or named


def buyin_report_scope(task, url):
    """True/False for an explicit product selector. None for an ordinary unscoped report URL."""
    from app.core.research.product_identity import product_urls
    targets = {product_key(url) for url in product_urls(task)}
    ids = {key.removeprefix("douyin-product:") for key in targets if key.startswith("douyin-product:")}
    parts = urlsplit(url)
    fragment = urlsplit(parts.fragment)
    results = []
    for name, value in parse_qsl(parts.query) + parse_qsl(fragment.query):
        field = name.replace("_", "").lower()
        if field in {"producturl", "goodsurl", "itemurl"} and value.startswith(("https://", "http://")):
            results.append(product_key(value) in targets)
        elif field in {"productid", "goodsid", "itemid"} and value.isdigit() and ids:
            results.append(value in ids)
    for path in (parts.path, fragment.path):
        match = re.search(r"/(?:goods|product|item)/(?:detail/)?(\d+)(?:/|$)", path)
        if match and ids:
            results.append(match[1] in ids)
    return all(results) if results else None


def merge_discovery_leads(task, incoming):
    previous = task.get("sourceReports", {}).get("discovery", {}).get("leads", [])
    verified_ids = {v["id"] for v in task["discoveryPool"]}
    by_id = {}
    for lead in [*previous, *incoming]:
        key = video_key(lead["url"])
        if key in verified_ids:
            continue
        raw_date = lead.get("publishedAt")
        date_value = ""
        if raw_date:
            try:
                date_value = publication_day(raw_date)
            except ValueError:
                date_value = str(raw_date)[:10]
        if date_value and not task["windowStart"] <= date_value <= task["windowEnd"]:
            by_id.pop(key, None)
            continue
        old = by_id.get(key, {})
        update = {k: v for k, v in lead.items() if v is not None and not (k in ("description", "title", "transcript") and v == "" and old.get(k))}
        if old.get("productCards") and update.get("productCards"):
            from app.core.benchmark_carts import merge_cards
            update["productCards"] = merge_cards(old.get("productCards"), update["productCards"])
        if not update.get("cardChecked") and not update.get("productCards") and (old.get("cardChecked") or old.get("productCards")):
            update.pop("cardChecked", None)
            update.pop("productCards", None)
        combined = {**old, **update}
        if update.get("productRelation") == "unknown":
            for field in ("matchType", "matchedProductUrl", "matchedProductTitle", "productMatchSource"):
                combined.pop(field, None)
        match_cards(task, combined)
        by_id[key] = combined
    return list(by_id.values())[-2000:]


def reconcile_checked_samples(task, incoming):
    """Recheck any existing sample when the publisher now returns an authoritative cart result."""
    checked = {video_key(v["url"]): v for v in incoming if v.get("cardChecked")}
    if not checked or not task["discoveryPool"]:
        return
    kept = []
    for existing in task["discoveryPool"]:
        receipt = checked.get(existing["id"])
        if receipt is None:
            kept.append(existing)
            continue
        match_cards(task, receipt)
        if any(c["matched"] or c.get("relation") == "similar" for c in receipt.get("productCards", [])):
            existing.update({k: receipt[k] for k in ("productCards","cardChecked","matchType","matchReason") if k in receipt})
            kept.append(existing)
    task["discoveryPool"] = kept
    task["discovery"] = summarize(kept, task["sampleSize"])


def video_key(value: str) -> str:
    if on_domain(value, "douyin.com") or on_domain(value, "iesdouyin.com"):
        parts = urlsplit(value)
        match = re.search(r"/(?:video|share/video)/(\d+)(?:/|$)", parts.path)
        if match:
            return "dy_" + match[1]
        modal = dict(parse_qsl(parts.query)).get("modal_id", "")
        if modal.isdigit():
            return "dy_" + modal
    return "v_" + hashlib.sha256(canonical_url(value).encode()).hexdigest()[:32]


def douyin_video_url(value: str) -> bool:
    parts = urlsplit(value)
    if parts.hostname == "v.douyin.com":
        return bool(parts.path.strip("/"))
    return video_key(value).startswith("dy_")


def publisher_video_url(value: str) -> bool:
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
        return False
    path = parts.path.rstrip("/")
    if douyin_video_url(value):
        return True
    if any(on_domain(value, host) for host in ("youtu.be", "b23.tv", "xhslink.com", "v.kuaishou.com", "vm.tiktok.com")):
        return bool(path)
    if on_domain(value, "youtube.com") and path == "/watch":
        return bool(dict(parse_qsl(parts.query)).get("v"))
    return bool(re.search(r"/(?:video|videos|shorts|short-video|explore|discovery/item|reel|watch)/[\w-]+$", path))


def window(day: date) -> tuple[str, str]:
    year, month_zero = divmod(day.year * 12 + day.month - 1 - 3, 12)
    month = month_zero + 1
    start = date(year, month, min(day.day, calendar.monthrange(year, month)[1]))
    return start.isoformat(), day.isoformat()


def publication_day(value: str | None) -> str:
    if not value:
        raise ValueError("缺少发布日期 publishedAt")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo:
        parsed = parsed.astimezone(CHINA)
    return parsed.date().isoformat()


def lead_format_summary(leads: list[dict]) -> dict:
    """Distribution of formats already visible on unverified discovery leads."""
    counts = Counter(row.get("format") for row in leads if row.get("format") in FORMATS)
    return {"leadFormatStats": {key: {"total": counts[key], "high": 0, "ratio": None} for key in FORMATS},
            "leadFormatCounts": {key: counts[key] for key in FORMATS},
            "leadFormatTotal": sum(counts.values())}


def summarize(pool: list[dict], size: int) -> dict:
    eligible = sorted(pool, key=lambda row: (row["publishedAt"], row["id"]), reverse=True)
    high_target = (size + 1) // 2
    ordinary_target = size - high_target
    higher = [row for row in eligible if row["likes"] >= 5000][:high_target]
    ordinary = [row for row in eligible if row["likes"] < 5000][:ordinary_target]
    selected = {row["id"] for row in [*higher, *ordinary]}
    sample = [row for row in eligible if row["id"] in selected]
    counts = Counter(row["format"] for row in pool)
    high_counts = Counter(row["format"] for row in pool if row["likes"] >= 5000)
    high = sum(high_counts.values())
    format_stats = {key: {"total": counts[key], "high": high_counts[key],
                          "ratio": high_counts[key] / counts[key] if counts[key] else None}
                    for key in FORMATS}
    best = max((row["ratio"] or 0 for row in format_stats.values()), default=0)
    return {"total": len(pool), "counts": {key: counts[key] for key in FORMATS},
            "highLikes": high, "highRatio": high / len(pool) if pool else 0,
            "formatStats": format_stats,
            "recommendedFormats": [key for key, row in format_stats.items() if best and row["ratio"] == best],
            "sample": sample, "sampleHighLikes": len(higher), "highTarget": high_target, "ordinaryTarget": ordinary_target,
            "missingHigh": high_target - len(higher), "missingOrdinary": ordinary_target - len(ordinary),
            "balancedReady": len(sample) == size,
            "ready": bool(pool),
            "platforms": dict(sorted(Counter(row["platform"] for row in pool).items()))}


def refresh_discovery(task: dict) -> None:
    if "balancedReady" not in task["discovery"] and "discoveryPool" in task:
        task["discovery"] = summarize(task["discoveryPool"], task["sampleSize"])
        task["step"] = current_step(task)


def require_stage(task: dict, stage: str) -> None:
    stage={"buyin_speech":"buyin","benchmark_speech":"benchmarks"}.get(stage,stage)
    if stage == "carts":
        return
    if stage == "benchmark_carts":
        from app.core.benchmark_carts import pending
        if not pending(task):
            raise ApiError(409,"本期没有仍需补查小黄车的抖音作品。")
        stage="benchmarks"
    if stage=="benchmark_linked":
        from app.core.benchmark_linked import replaceable
        if not replaceable(task):
            raise ApiError(409,"本期没有可替换的未编辑无商品链接候选。")
        stage="benchmarks"
    progress = ResearchProgress.from_task(task)
    access = progress.access()[stage]
    if not access["ready"]:
        raise ApiError(409, access["reason"])
    if stage == "analysis" and not progress.analysis_ready:
        raise ApiError(409, "重新提炼卖点需要本商品任一份百应前十榜单的十条视频及完整原文。")


def current_step(task: dict) -> str:
    return ResearchProgress.from_task(task).step()


def clear_review(task: dict) -> None:
    task.update(acceptedIds=[], reviewed=False, reviewedBy=None, reviewedAt=None, scriptId=None)
    task.pop("generation", None)
    task.pop("generationBenchmarkIds", None)
    task.pop("scriptResults", None)


def select_benchmarks(task: dict, ids: list[str]) -> None:
    """Keep each unchanged approval and its script link when replacing another slot."""
    if ids == task["acceptedIds"]:
        return
    if not ids:
        clear_review(task)
        return
    selected = set(ids)
    entries = [row for row in task.get("scriptResults", []) if row["benchmarkId"] in selected]
    links = {row["benchmarkId"]: row["scriptId"] for row in entries}
    task.update(acceptedIds=ids, scriptId=links[ids[0]] if selected == set(links) else None)
    if entries:
        task["scriptResults"] = entries
    else:
        # An empty mapping must not shadow the candidate-flow scriptId.
        task.pop("scriptResults", None)
    if "generationBenchmarkIds" in task:
        task["generationBenchmarkIds"] = [key for key in task["generationBenchmarkIds"] if key in selected]
    task.pop("generation", None)


BENCHMARK_PUBLICATION_DAYS = 90
BENCHMARK_CRITERIA = {"commerce": "有商品挂车", "sameCategory": "同品类", "sameSellingPoint": "同卖点",
                      "followerCount": "粉丝不超过5万", "liveClip": "非直播切片", "feedAd": "非信息流广告",
                      "publishedAt": f"近{BENCHMARK_PUBLICATION_DAYS}天发布", "likes": "点赞数"}


def missing_criteria(row: dict) -> list[str]:
    return [label for field, label in BENCHMARK_CRITERIA.items() if row.get(field) is None]


def benchmark_publication_window(today: date | None = None) -> dict[str, str]:
    today = today or datetime.now(CHINA).date()
    return {"start": (today - timedelta(days=BENCHMARK_PUBLICATION_DAYS - 1)).isoformat(), "end": today.isoformat()}


def excluded_benchmark(row: dict, today: date, publication_window: dict | None = None) -> bool:
    published = row.get("publishedAt")
    days = publication_window or benchmark_publication_window(today)
    return (row.get("commerce") is False or row.get("sameCategory") is False or row.get("sameSellingPoint") is False
            or row.get("liveClip") is True or row.get("feedAd") is True or (row.get("followerCount") or 0) > 50000
            or bool(published and not days["start"] <= publication_day(published) <= days["end"]))


def rejected_benchmark_ids(task: dict) -> set[str]:
    rejected = set(task.get("removedIds", []))
    rejected.update(row["videoId"] for row in task.get("rejectedBenchmarks", []))
    for round_record in task.get("rejectedBenchmarkRounds", []):
        rejected.update(row["id"] for row in round_record["candidates"])
    return rejected


def clear_benchmarks(task: dict) -> None:
    for decision in task.get("rejectedBenchmarks",[]):
        if decision.get("replacementPending"):
            decision["replacementPending"] = False
    task.update(benchmarks=[], removedIds=[], batchPresented=False)
    task.pop("benchmarkSearchQueries", None)
    task.pop("benchmarkSearchRounds", None)
    task.pop("benchmarkTriedQueries", None)
    task.get("sourceReports", {}).pop("benchmarks", None)
    clear_review(task)


def _example_search_terms(task: dict, category: str) -> list[str]:
    """Expand current product language using the sample vocabulary; do not read reference scripts as facts."""
    def positive_phrases(value):
        return [part for part in re.split(r"[，,。；;、\n]", value or "")
                if part and not re.search(r"不(?:是|带|含|要|需要|属于|适合)|没有|并非|无(?:缎光|水光|清透|双头|体验装)|非(?:涂抹|双头|水光|缎光)", part)]

    category_parts = positive_phrases(category)
    identity = category_parts + positive_phrases(task.get("productName"))
    signals = identity + [phrase for point in task["points"] for phrase in positive_phrases(point.get("label"))]

    def has(parts, *terms):
        return any(term in part for part in parts for term in terms)

    def product_type(*terms):
        # For broad categories such as 彩妆, the product name may supply the subtype.
        if has(category_parts, *terms):
            return True
        broad = category in {"彩妆", "面部彩妆", "底妆", "美妆", "护肤", "面部护理", "眼部护理", "美妆护肤"}
        return broad and has(identity, *terms)

    results = []
    if product_type("腮红") and has(signals, "缎光"):
        results.append("缎光腮红")
    if product_type("多用液", "腮红液", "高光液") and has(signals, "双头", "两头", "双端"):
        if has(signals, "多用", "二合一") or (has(signals, "腮红") and has(signals, "高光")):
            results.append("双头多用液")
            if has(signals, "腮红") and has(signals, "高光"):
                results.append("腮红高光双头液")
    if product_type("高光", "提亮液"):
        if has(signals, "清透"):
            results.append("清透高光")
        if has(signals, "水光"):
            results.append("水光高光")
    if product_type("面膜"):
        if has(signals, "尝鲜装", "体验装", "试用装"):
            results.extend(("体验装面膜", "面膜尝鲜装"))
        if has(signals, "组合装", "套组"):
            results.append("面膜组合装")
    if product_type("眼膜") and has(signals, "涂抹", "刷涂", "厚敷"):
        results.append("涂抹式眼膜")
    return results


def refresh_query(task: dict) -> None:
    task["query"] = ""
    task["searchQueries"] = []
    if not task["points"] or not task["category"]:
        return
    if search_queries := task.get("benchmarkSearchQueries"):
        task.update(query=search_queries[0], searchQueries=search_queries.copy())
        return
    category = task["category"].strip()
    primary = (task["points"][0].get("searchTerm") or task["points"][0]["label"]).strip()
    task["query"] = f"{primary} {category}"
    # These four category searches occur in the cloud highlighter task.
    aliases = ("提亮液", "高光", "提亮", "底妆") if category in {"高光液", "提亮液", "液体高光"} else ()
    base_terms = [task["query"], category, *task.get("searchTerms", []), *category_terms(category), *aliases, primary,
                  *_example_search_terms(task, category)]
    base = list(dict.fromkeys(base_terms))[:10]
    expanded = [q for q in (task.get("expandedSearchQueries") or []) if q]
    task["searchQueries"] = list(dict.fromkeys([*base, *expanded]))[:20] if expanded else base


def expand_benchmark_queries(task: dict) -> list[str]:
    """Add untried product/point queries for a later benchmark search round."""
    existing = list(dict.fromkeys(str(q).strip() for q in task.get("searchQueries") or [] if str(q).strip()))
    tried = set(task.get("benchmarkTriedQueries") or [])
    category = (task.get("category") or "").strip()
    product = " ".join((task.get("productName") or "").split())
    candidates = []
    if product:
        candidates.append(product[:64])
        if category:
            candidates.append(f"{product} {category}"[:64])
    for point in (task.get("points") or [])[:6]:
        label = " ".join(str(point.get("label") or "").split())
        if not label:
            continue
        candidates.append(label[:64])
        if category:
            candidates.append(f"{label} {category}"[:64])
    added = []
    for query in candidates:
        if query and query not in existing and query not in tried and query not in added:
            added.append(query)
    task["searchQueries"] = list(dict.fromkeys([*existing, *added]))[:20]
    if added:
        task["expandedSearchQueries"] = list(dict.fromkeys([*(task.get("expandedSearchQueries") or []), *added]))[:20]
        if task.get("benchmarkSearchQueries"):
            task["benchmarkSearchQueries"] = list(dict.fromkeys([*task["benchmarkSearchQueries"], *added]))[:20]
    task["benchmarkTriedQueries"] = list(dict.fromkeys([*tried, *existing, *added]))[:200]
    return added


def ingest(task: dict, stage: str, batch: dict, *, observed_on=None, official_rows=False,
           allow_compass_export=False, benchmark_window=None) -> None:
    require_stage(task, stage)
    rows = batch["rows"]
    report = str(batch["sourceUrl"])
    compass_export = False
    report_product = None
    if stage == "buyin":
        metric = batch_metric(batch)
        if not on_domain(report, "buyin.jinritemai.com"):
            parts = urlsplit(report)
            compass_export = (allow_compass_export and parts.scheme == "https"
                              and parts.netloc in {"compass.jinritemai.com", "compass.jinritemai.com:443"})
            if not compass_export:
                raise ApiError(400, "请提供巨量百应报告链接，或上传带有电商罗盘官方链接的 GMV 文件。")
            if metric != "gmv" or not batch.get("productUrl"):
                raise ApiError(400, "请核对并确认罗盘导出覆盖本商品的逐视频成交金额排名。")
        partial_official=False
        if official_rows:
            from app.core.buyin_official_rows import KIND, capture_count
            snapshot=batch.get("snapshot") or {}
            try:
                expected=capture_count(snapshot)
                partial_official=snapshot.get("partial") is True
                if partial_official and snapshot.get("evidenceType")!=KIND:
                    raise ValueError("缺少官方观察依据")
            except ValueError as exc:
                raise ApiError(400,"部分官方榜单需要来源已耗尽的完整观察依据。") from exc
            if metric!="settlement" or len(rows)!=expected:
                raise ApiError(400,"官方原行模式须读取结算前十或已耗尽来源的全部实际原行。")
        previous_evidence = evidence_signature(task)
        scoped = buyin_report_scope(task, report)
        if scoped is False:
            raise ApiError(400, "百应来源页指定的是其他商品，请核对当前商品的榜单。")
        from app.core.research.product_identity import product_url, product_urls
        resolved_product = product_url(task)
        report_product = batch.get("productUrl") or (resolved_product if scoped else None)
        if report_product and product_key(str(report_product)) not in {
                product_key(url) for url in product_urls(task)}:
            raise ApiError(400, "百应报告声明的商品与当前商品不一致。")
    queries = set(task.get("searchQueries") or [task["query"]]) if stage == "benchmarks" else set()
    batch_query = (batch.get("query") or "").strip()
    if stage == "benchmarks" and batch_query not in queries:
        raise ApiError(400, "查询词不属于本次卖点和品类的搜索计划。")
    if stage == "benchmarks" and batch.get("productUrl"):
        from app.core.research.product_identity import product_urls
        if product_key(str(batch["productUrl"])) not in {product_key(url) for url in product_urls(task)}:
            raise ApiError(400, "对标报告使用的参照商品与本任务的原始商品链接不一致。")
    today = datetime.now(CHINA).date()
    saved_benchmarks = {row["id"]: row for row in task.get("benchmarks", [])} if stage == "benchmarks" else {}
    rejected_ids = rejected_benchmark_ids(task) if stage == "benchmarks" else set()
    indexed = {}
    ineligible = set()
    leads = []
    excluded = 0
    periods = {"periodStart":set(),"periodEnd":set()}
    for number, raw in enumerate(rows, start=1):
        try:
            model=OfficialSettlementVideo if official_rows else SourceVideo
            row = model.model_validate(raw).model_dump(mode="json", exclude_none=True)
            if stage in ("discovery", "benchmarks") and not douyin_video_url(row["url"]):
                excluded += 1
                continue
            row["sourceUrl"] = row.get("sourceUrl", report)
            if official_rows:
                row.setdefault("url",None)
            row["id"] = row["officialRowId"] if official_rows else video_key(row["url"])
            match_cards(task, row)
            if stage in ("discovery", "buyin"):
                linked = row.get("productUrl") or (report_product if stage == "buyin" else batch.get("productUrl"))
                if stage == "buyin" and not linked:
                    raise ValueError("请提供商品链接列、带有商品参数的百应来源页，或明确确认该导出属于当前商品")
                from app.core.research.product_identity import product_urls
                task_keys = {product_key(url) for url in product_urls(task)}
                similarity = (stage == "discovery" and row.get("matchType") == "similar_product" and
                              any(c.get("relation") == "similar" and c["url"] == row.get("matchedProductUrl") for c in row["productCards"]))
                if not similarity and (not linked or product_key(str(linked)) not in task_keys):
                    raise ValueError("商品链接缺失或不属于本任务")
                row["productUrl"] = row["matchedProductUrl"] if similarity else str(linked)
            if stage == "discovery":
                row["publishedAt"] = publication_day(row.get("publishedAt"))
                if row.get("commerce") is False or not task["windowStart"] <= row["publishedAt"] <= task["windowEnd"]:
                    excluded += 1
                    ineligible.add(row["id"])
                    continue
                if not similarity and (on_domain(row["url"], "douyin.com") or on_domain(row["url"], "iesdouyin.com")) and not any(c["matched"] for c in row["productCards"]):
                    leads.append(row)
                    ineligible.add(row["id"])
                    continue
                if row.get("commerce") is not True or row.get("format") not in FORMATS or "likes" not in row:
                    raise ValueError("请提供带货标识、四类之一的视频形式和实际点赞数")
            elif stage == "buyin":
                if row["sourceUrl"] != report and (compass_export or not on_domain(row["sourceUrl"], "buyin.jinritemai.com")):
                    raise ValueError("每条成交金额需要与官方报告来源一致")
                if not (official_rows and row["url"] is None) and not douyin_video_url(row["url"]):
                    raise ValueError("百应榜单的视频链接须指向具体抖音作品")
                if buyin_report_scope(task, row["sourceUrl"]) is False:
                    raise ValueError("成交金额来源页对应其他商品")
                if metric == "settlement":
                    for field in ("gmvSourceUrl","salesSourceUrl"):
                        if row.get(field) and (not on_domain(row[field],"buyin.jinritemai.com") or buyin_report_scope(task,row[field]) is False):
                            raise ValueError("额外成交金额或销量的百应来源页并非该商品")
                    settlement_row(row, observed_on or today)
                    if row["id"] in indexed and indexed[row["id"]] != row:
                        raise ValueError("同一作品的结算数据不一致")
                    indexed[row["id"]] = row
                    continue
                if "gmv" not in row:
                    raise ValueError("需要以元计的 GMV 金额")
                if compass_export:
                    if not ("gmv" in row and row.get("sourceRank") and row.get("periodStart") and row.get("periodEnd")):
                        raise ValueError("罗盘报告需要逐视频精确成交额、来源名次和统计起止日期")
                    first = date.fromisoformat(row["periodStart"])
                    last = date.fromisoformat(row["periodEnd"])
                    if (last - first).days != 29 or (today - last).days not in (0, 1):
                        raise ValueError("罗盘报告需覆盖最近30天，统计截止日应为今天或昨天")
                header = metric_header(row["gmvMetric"]) if row.get("gmvMetric") else None
                if row.get("gmvMetric") and not header:
                    raise ValueError("原指标必须是 GMV、成交金额或支付金额，结算金额与件数不能代替")
                unit = row.get("sourceUnit")
                if unit and (unit not in UNITS or header and header[1] and unit!=header[1]):
                    raise ValueError("原始金额单位与来源指标冲突")
                if "sourceAmount" in row:
                    normalized,_ = amount(row["sourceAmount"],unit or (header[1] if header else None))
                    if "gmv" not in row or Decimal(normalized)!=Decimal(row["gmv"]):
                        raise ValueError("原始金额与换算后的 GMV 不一致")
                for key, known in periods.items():
                    if row.get(key):
                        known.add(row[key])
                if any(len(known)>1 for known in periods.values()) or (
                    periods["periodStart"] and periods["periodEnd"] and min(periods["periodStart"])>min(periods["periodEnd"])):
                    raise ValueError("榜单统计期间不一致或起始日期晚于截止日期")
                if "gmv" in row:
                    row["gmvCents"] = int(Decimal(row["gmv"]) * 100)
                    row["gmv"] = row["gmvCents"] / 100
                old = indexed.get(row["id"])
                if old and (row.get("gmvCents"), row.get("sourceRank")) != (old.get("gmvCents"), old.get("sourceRank")):
                    raise ValueError("同一视频存在相互矛盾的 GMV 或排名，请核对榜单时间和商品")
            elif stage == "benchmarks":
                if row["id"] in rejected_ids:
                    excluded += 1
                    continue
                if not publisher_video_url(row["url"]) or video_key(row["url"]) == video_key(task["productUrl"]):
                    raise ValueError("请提供搜索结果中可打开的具体视频链接")
                row["matchType"] = "similar_content"
                row["matchReason"] = row.get("similarityEvidence") or row.get("matchReason") or f"来源报告按「{task['query']}」检索，待人工确认可借鉴内容。"
                row["query"] = (row.get("query") or batch_query).strip()
                if row["query"] not in queries:
                    raise ValueError("该视频的搜索词不属于本次计划")
                published = row.get("publishedAt")
                if benchmark_window and not published:
                    published = saved_benchmarks.get(row["id"], {}).get("publishedAt")
                if published:
                    try:
                        row["publishedAt"] = publication_day(published)
                    except ValueError:
                        if not benchmark_window:
                            raise
                        excluded += 1
                        continue
                if benchmark_window:
                    published = row.get("publishedAt")
                    if not published or not benchmark_window["start"] <= published <= benchmark_window["end"]:
                        excluded += 1
                        continue
                    row["benchmarkPublicationWindow"] = benchmark_window
                if excluded_benchmark(row, today, benchmark_window):
                    excluded += 1
                    ineligible.add(row["id"])
                    continue
                if "searchUrl" not in row and row["query"] == batch_query and on_domain(report, "douyin.com") and urlsplit(report).path.startswith("/search"):
                    row["searchUrl"] = report
                if row["id"] in indexed:
                    prev_row = indexed[row["id"]]
                    if prev_row.get("productCards") or row.get("productCards"):
                        from app.core.benchmark_carts import merge_cards
                        merged_cards = merge_cards(prev_row.get("productCards"), row.get("productCards") or [])
                    else:
                        merged_cards = []
                    if prev_row.get("likes", -1) >= row.get("likes", -1):
                        for k in ("description", "transcript", "productUrl", "similarityEvidence"):
                            if not prev_row.get(k) and row.get(k):
                                prev_row[k] = row[k]
                        if merged_cards:
                            prev_row["productCards"] = merged_cards
                            prev_row["cardChecked"] = bool(prev_row.get("cardChecked") or row.get("cardChecked"))
                        continue
                    for k in ("description", "transcript", "productUrl", "similarityEvidence"):
                        if not row.get(k) and prev_row.get(k):
                            row[k] = prev_row[k]
                    if merged_cards:
                        row["productCards"] = merged_cards
                        row["cardChecked"] = bool(prev_row.get("cardChecked") or row.get("cardChecked"))
            indexed[row["id"]] = row
        except (ValueError, ValidationError) as exc:
            detail = exc.errors()[0]["loc"][0] if isinstance(exc, ValidationError) and exc.errors()[0]["loc"] else str(exc)
            raise ApiError(400, f"第 {number} 条视频校验失败，请检查 {detail}。") from exc

    distinct_in_report = len(indexed)
    def _preserve_media(rows_to_preserve):
        # Rankings can refresh independently of the media already checked for the same work.
        by_url = {}
        by_id = {}
        def _better(candidate, current):
            if current is None:
                return True
            cand_score = (bool((candidate.get("transcript") or "").strip()),
                          (candidate.get("speech") or {}).get("status") == "ready",
                          bool(candidate.get("speech")))
            curr_score = (bool((current.get("transcript") or "").strip()),
                          (current.get("speech") or {}).get("status") == "ready",
                          bool(current.get("speech")))
            return cand_score > curr_score
        for v in [*task.get("settlement", []), *task.get("buyin", [])]:
            if not (v.get("speech") or (v.get("transcript") or "").strip()):
                continue
            if v.get("id") and _better(v, by_id.get(v["id"])):
                by_id[v["id"]] = v
            if v.get("url"):
                wk = video_key(v["url"])
                if _better(v, by_url.get(wk)):
                    by_url[wk] = v
        for row in rows_to_preserve:
            old = (by_url.get(video_key(row["url"])) if row.get("url") else None) or by_id.get(row.get("id"))
            if not old:
                continue
            if not (row.get("transcript") or "").strip() or row.get("transcript") == old.get("transcript"):
                if old.get("speech") and not row.get("speech"):
                    row["speech"] = old["speech"]
                if old.get("speechQuality") and not row.get("speechQuality"):
                    row["speechQuality"] = old["speechQuality"]
                if (old.get("transcript") or "").strip():
                    row["transcript"] = old["transcript"]
                    for meta in ("transcriptBy", "transcriptAt"):
                        if old.get(meta) and not row.get(meta):
                            row[meta] = old[meta]
            if old.get("linkEvidence") and row.get("url") and not row.get("linkEvidence"):
                row["linkEvidence"] = old["linkEvidence"]
    if stage == "discovery":
        previous = {video["id"]: video for video in task["discoveryPool"] if video["id"] not in ineligible}
        for key, incoming in indexed.items():
            old = previous.get(key, {})
            if old.get("formatReview") and old.get("format") == incoming.get("format"):
                incoming["formatReview"] = old["formatReview"]
        previous.update(indexed)
        task["discoveryPool"] = list(previous.values())
        task["discovery"] = summarize(task["discoveryPool"], task["sampleSize"])
        if leads or task.get("sourceReports", {}).get("discovery"):
            merged = merge_discovery_leads(task, leads)
            task.setdefault("sourceReports", {}).setdefault("discovery", {})["leads"] = merged
    elif stage == "buyin" and metric == "settlement":
        previous=task.get("settlement") or []
        if official_rows:
            from app.core.buyin_official_rows import reconcile_links
            reconcile_links(previous,list(indexed.values()))
        elif any(r.get("officialRowId") for r in previous) and any(
                (new.get("sourceSnapshotId")==old.get("sourceSnapshotId") or not new.get("sourceSnapshotId")
                 and new["sourceUrl"]==old["sourceUrl"] and new.get("observedOn")==old.get("observedOn"))
                for new in indexed.values() for old in previous if old.get("officialRowId")):
            raise ApiError(409,"本期原行的作品链接须从同一官方快照重新核对，请在百应原榜补链。")
        _preserve_media(indexed.values())
        # An exhausted source is a whole observation of fewer than ten rows, not a supplement
        # to an older observation's different ranks or period.
        task["settlement"]=merge_settlement([] if official_rows and partial_official else previous,indexed)
        if len(task["settlement"]) == 10:
            task.pop("settlementAnalysis", None)
            task.pop("settlementPreview", None)
    elif stage == "buyin":
        if not indexed:
            raise ApiError(400, "百应报告需要至少一条带有真实成交金额的抖音作品。")
        _preserve_media(indexed.values())
        indexed = supplement_buyin(task["buyin"], indexed)
        ranked = sorted((r for r in indexed.values() if "sourceRank" in r), key=lambda r: r["sourceRank"])
        if any(a["gmvCents"] < b["gmvCents"] or a["sourceRank"] == b["sourceRank"] and a["gmvCents"] != b["gmvCents"]
               for a, b in zip(ranked, ranked[1:])):
            raise ApiError(400, "来源排名与成交金额不一致，请核对榜单或统计期间。")
        eligible = [r for r in indexed.values() if r.get("sourceRank", 1) <= 10]
        if indexed and not eligible:
            raise ApiError(400, "本报告仅包含来源排名十名以后的作品，请提供前十名榜单。")
        top = sorted(eligible, key=lambda r: (-r["gmvCents"], r.get("sourceRank", float("inf")), r["id"]))[:10]
        for rank, row in enumerate(top, 1):
            row["gmvRank"] = rank
        task["buyin"]=top
        if len(task["buyin"]) == 10:
            task.pop("settlementAnalysis", None)
            task.pop("settlementPreview", None)
    else:
        previous = {video["id"]: video for video in task["benchmarks"]}
        kept = {key: row for key, row in previous.items() if key not in ineligible}
        changed = set(ineligible)
        for key, incoming in indexed.items():
            if key in ineligible:
                continue
            old = previous.get(key, {})
            if old:
                for text_field in ("description", "transcript", "title"):
                    if incoming.get(text_field) == "" and old.get(text_field):
                        incoming.pop(text_field, None)
            if old.get("productCards") or old.get("cardChecked"):
                from app.core.benchmark_carts import merge_cards
                incoming["productCards"]=merge_cards(old.get("productCards"),incoming.get("productCards",[]))
                incoming["cardChecked"]=bool(incoming.get("cardChecked") or old.get("cardChecked"))
            row = {**old, **incoming}
            if "transcript" in incoming and incoming["transcript"] != old.get("transcript"):
                for field in ("openingText", "closingText", "quotesBy", "quotesAt", "transcriptBy", "transcriptAt"):
                    row.pop(field, None)
            row["eligibilityMissing"] = missing_criteria(row)
            # Fresh engagement counts and proof URLs do not change a previously chosen script reference.
            if old and any(row.get(k) != old.get(k) for k in ("description", "transcript", "sameCategory", "sameSellingPoint", "productUrl")):
                row.pop("benchmarkCheck", None)
                changed.add(key)
            kept[key] = row
        approved = [key for key in task["acceptedIds"] if key in kept and key not in changed]
        pending = [kept[key] for key in previous if key in kept and key not in approved]
        vacant = max(0,task["candidateCount"] - len(approved) - len(pending))
        def order(row):
            return -row.get("likes", -1)
        added = sorted((row for key,row in kept.items() if key not in previous),key=order)[:vacant]
        task["benchmarks"] = [kept[key] for key in approved] + sorted(pending+added,key=order)
        # A replacement belongs only to a vacancy created in this search plan.
        rejected = (r for r in task.get("rejectedBenchmarks",[]) if r.get("replacementPending") and r["videoId"] in task["removedIds"])
        at = datetime.now(CHINA).isoformat(timespec="milliseconds")
        for decision, candidate in zip(rejected, added):
            decision["replacementPending"] = False
            decision["replacedBy"] = {key:candidate[key] for key in ("id","title","url")}
            decision["replacedBy"].update(at=at,sourceUrl=report)
        task["batchPresented"] |= len(task["benchmarks"]) == task["candidateCount"]
        select_benchmarks(task, approved)
    task["lastImport"] = {"stage": stage, "sourceUrl": report, "received": len(rows),
                          "distinctEligible": distinct_in_report, "excluded": excluded}
    if stage == "benchmarks":
        task["lastImport"]["searchRound"] = len(task.get("rejectedBenchmarkRounds") or []) + 1
    if stage == "buyin":
        task["lastImport"]["rankingMetric"] = metric
        task["analysisBasis"] = analysis_basis(task)
        flow = task.get("flow") or {}
        ranked = task.get("settlement" if metric == "settlement" else "buyin") or []
        if 0 < len(ranked) < 10 and flow.get("stage") == "buyin" and flow.get("status") == "waiting":
            name = "结算金额" if metric == "settlement" else "精确成交 GMV"
            flow.update(waitReason="evidence",
                        reason=(f"原窗口本期仅有 {len(ranked)} 条，已保存 {len(ranked)}/10 条，待补齐。"
                                if official_rows and partial_official else f"本商品{name}榜已有 {len(ranked)}/10 条，正在等待其余作品的链接。"))
        if previous_evidence != evidence_signature(task):
            task.update(points=[],query="",searchQueries=[])
            clear_benchmarks(task)


SENTENCE_END = re.compile(r"""(?:[。！？!?]+|[.]+(?=\s|$)|[\r\n]+)[”’」』"']*""")


def _source_sentence(source: str, quote: str, start: int, ends: list[int]) -> tuple[str, int]:
    """Return the original sentence(s) enclosing the matched words."""
    left = bisect_right(ends, start)
    right = bisect_left(ends, start + len(quote))
    begin = ends[left - 1] if left else 0
    raw = source[begin:ends[right] if right < len(ends) else len(source)]
    return raw.strip(), begin + len(raw) - len(raw.lstrip())


def independent_materials(videos: list[dict]) -> dict:
    """Group identical aligned recordings without collapsing short manual excerpts."""
    groups = {}
    material_ids = {}
    for video in videos:
        video_id = video["id"]
        speech = video.get("speech") or {}
        slices = speech.get("slices") or []
        material_ids[video_id] = video_id
        if (speech.get("status") != "ready" or len(slices) < 2
                or "\n".join(line["text"] for line in slices) != video.get("transcript")):
            continue
        signature = tuple((line["text"], line["startMs"], line["endMs"]) for line in slices)
        material_ids[video_id] = groups.setdefault(signature, video_id)
    return material_ids


def _mention_order(positions):
    orders = defaultdict(list)
    first_counts = Counter()
    for starts in positions:
        order_for = {offset: i for i, offset in enumerate(sorted(set(starts.values())), start=1)}
        first = [label for label, offset in starts.items() if order_for[offset] == 1]
        if len(first) == 1:
            first_counts[first[0]] += 1
        for label, offset in starts.items():
            orders[label].append(order_for[offset])
    return orders, first_counts


def rank_points(videos: list[dict], mentions: list[dict], *, allow_missing=False) -> list[dict]:
    checked = [row for row in videos if not allow_missing or (row.get("transcript") or "").strip()]
    originals = {row["id"]: row for row in checked}
    if not originals or len(checked) != len(originals) or not allow_missing and len(originals) != 10:
        raise ApiError(422, "卖点分析需要十条不同的百应视频。")
    sentence_ends = {}
    positions = defaultdict(lambda: defaultdict(dict))
    primary = {}
    by_label = defaultdict(dict)
    reviewed_without_mention = set()
    for mention in mentions:
        video_id, label, quote, field, emphasis = (mention.get(k) for k in ("videoId", "label", "quote", "field", "emphasis"))
        if set(mention) == {"videoId", "observation"} and mention["observation"] == "no_supported_mention" and video_id in originals:
            reviewed_without_mention.add(video_id)
            continue
        if video_id not in originals or field != "transcript" or emphasis not in {"primary", "secondary"}:
            raise ApiError(422, "卖点引用须来自本期视频的实际口播原文。")
        source = originals[video_id].get(field) or ""
        if not isinstance(quote, str) or not quote.strip():
            raise ApiError(422, "模型引用缺少视频原文。")
        start = mention.get("quoteStart")
        if start is None:
            start = source.find(quote)
        if type(start) is not int or start < 0 or not source.startswith(quote, start):
            raise ApiError(422, "模型引用无法在对应视频原文中定位，请重新分析。")
        if not isinstance(label, str) or not 0 < len(label.strip()) <= 120:
            raise ApiError(422, "模型没有返回有效卖点名称。")
        label = label.strip()
        if emphasis == "primary" and primary.setdefault(video_id, label) != label:
            raise ApiError(422, "同一条视频出现多个主要概念，请重新分析。")
        field_starts = positions[video_id][field]
        field_starts[label] = min(start, field_starts.get(label, start))
        source_key = (video_id, field)
        if source_key not in sentence_ends:
            sentence_ends[source_key] = [match.end() for match in SENTENCE_END.finditer(source)]
        sentence, sentence_start = _source_sentence(source, quote, start, sentence_ends[source_key])
        key = (video_id, field, sentence_start, sentence)
        previous = by_label[label].get(key)
        mention_start = min(start, previous.get("mentionStart", start)) if previous else start
        if previous:
            previous["mentionStart"] = mention_start
        if key not in by_label[label] or emphasis == "primary":
            evidence={"videoId": video_id, "field": field, "quote": sentence,
                      "quoteStart": sentence_start, "mentionStart": mention_start, "emphasis": emphasis}
            if allow_missing and originals[video_id].get("url"):
                evidence["videoUrl"] = originals[video_id]["url"]
            index = 0
            slices = (originals[video_id].get("speech") or {}).get("slices") or []
            for line in slices:
                end = index + len(line["text"])
                if index <= start < end and source[index:end] == line["text"]:
                    evidence.update(sliceIndex=line["index"], startMs=line["startMs"], endMs=line["endMs"])
                    break
                index = end + 1
            by_label[label][key] = evidence
    if not positions or set(positions) | reviewed_without_mention != set(originals) or set(positions) & reviewed_without_mention:
        raise ApiError(422, "有原文的作品都需逐条核对，请复核缺失的卖点分析记录及原句。")

    material_ids = independent_materials(checked)
    independent_total = len(set(material_ids.values()))
    orders, first_counts = _mention_order(fields["transcript"] for fields in positions.values())
    distinct_positions = defaultdict(dict)
    for video_id, fields in positions.items():
        shared = distinct_positions[material_ids[video_id]]
        for label, offset in fields["transcript"].items():
            shared[label] = min(shared.get(label, offset), offset)
    independent_orders, independent_first_counts = _mention_order(distinct_positions.values())

    ranked = []
    for label, citations in by_label.items():
        evidence = list(citations.values())
        primary_ids = {item["videoId"] for item in evidence if item["emphasis"] == "primary"}
        measured = Counter(e["emphasis"] for e in evidence)
        video_count = len({item["videoId"] for item in evidence})
        independent_count = len(independent_orders[label])
        independent_primary = len({material_ids[video_id] for video_id in primary_ids})
        ranked.append({"label": label, "evidence": evidence, "primaryMentions": len(primary_ids),
                       "primaryEvidenceCount": measured["primary"], "secondaryEvidenceCount": measured["secondary"],
                       "secondaryMentions": video_count - len(primary_ids), "score": video_count + len(primary_ids),
                       "mentions": len(evidence), "videoCount": video_count, "coverageRatio": video_count / len(originals),
                       **({"coverageTotal": len(originals)} if allow_missing else {}),
                       "firstMentionCount": first_counts[label],
                       "averageMentionOrder": sum(orders[label]) / len(orders[label]),
                       "independentVideoCount": independent_count, "independentTotal": independent_total,
                       "independentFirstMentionCount": independent_first_counts[label],
                       "independentAverageMentionOrder": sum(independent_orders[label]) / independent_count,
                       "independentPrimaryMentions": independent_primary})
    ranked.sort(key=lambda item: (-item["independentVideoCount"], -item["independentFirstMentionCount"],
                                  item["independentAverageMentionOrder"], -item["independentPrimaryMentions"], item["label"]))
    main = max(ranked, key=lambda item: item["independentFirstMentionCount"], default=None)
    if main is not None:
        if main["independentFirstMentionCount"] >= 2:
            ranked.remove(main)
            ranked.insert(0,main)
        ranked[0]["firstMentionConsensus"] = ranked[0]["independentFirstMentionCount"] >= 2
    return ranked[:4]