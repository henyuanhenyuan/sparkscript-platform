"""Bounded calls to the operator-configured research source service."""

import httpx
import asyncio
import json
import re
from datetime import date
from typing import Literal
from urllib.parse import parse_qsl, urlsplit
from pydantic import BaseModel, Field, HttpUrl, ValidationError

from app.core.config import settings
from app.core.errors import ApiError
from app.core.integrations import get_connection
from app.core.research.evidence import (ProductCard, VideoFormatFacts, benchmark_publication_window,
                                       on_domain, product_key, rejected_benchmark_ids, video_key)

LOCAL_BRIDGES = {"http://sources:8090", "http://localhost:8090", "http://127.0.0.1:8090", "http://[::1]:8090"}

_client: httpx.AsyncClient | None = None


def _client_instance() -> httpx.AsyncClient:
    global _client
    if _client is None or _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(240, connect=10),
            follow_redirects=False,
            trust_env=False,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None and not _client.is_closed:
        await _client.aclose()
    _client = None


def trusted_service(service):
    return bool(service) and service in LOCAL_BRIDGES | {settings.research_trusted_bridge_url.strip().rstrip("/")}


def buyin_sku(task):
    ids = set()
    task = task or {}
    manual = str(task.get("manualSku") or "").strip()
    if re.fullmatch(r"[0-9]{1,32}", manual):
        return manual
    for field in ("productUrl", "resolvedProductUrl"):
        url = task.get(field)
        if not url:
            continue
        try:
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443):
                return None
            on_douyin = on_domain(url, "douyin.com")
            if (field == "productUrl" and (on_douyin or on_domain(url, "iesdouyin.com"))
                    and re.fullmatch(r"/(?:share/)?video/[0-9]{1,32}/?", parts.path)):
                continue
            if not (on_douyin or on_domain(url, "jinritemai.com")):
                return None
            key = product_key(url)
            if key.startswith("douyin-product:"):
                ids.add(key.split(":", 1)[1])
            route_sku = re.search(r"/(?:product|item)/(?:detail/)?([0-9]{1,32})(?:/|$)", parts.path)
            if route_sku:
                ids.add(route_sku[1])
            trade = parts.hostname == "haohuo.jinritemai.com" and parts.path in {
                "/ecommerce/trade/detail/index.html", "/views/product/item2"}
            ids.update(
                value for name, value in parse_qsl(parts.query)
                if (name in {"productId", "product_id"} or (trade and name == "id"))
                and re.fullmatch(r"[0-9]{1,32}", value)
            )
        except (TypeError, ValueError):
            return None
    if len(ids) != 1:
        return None
    sku = ids.pop()
    return sku if re.fullmatch(r"[0-9]{1,32}", sku) else None


async def browser_status(service, task=None):
    if not service:
        return {"mode":"unconfigured","ready":False,"reason":"尚未连接百应数据源，可导入官方导出的榜单。"}
    if not trusted_service(service):
        return {"mode":"unavailable","ready":False,"reason":"采集服务尚未登记为可信服务，请管理员核对设置。"}
    headers={"Authorization":"Bearer "+settings.research_bridge_token} if settings.research_bridge_token else {}
    sku = buyin_sku(task)
    try:
        client = _client_instance()
        async with client.stream("GET",service+"/capabilities/buyin",headers=headers,
                                 params={"productId": sku} if sku else None,
                                 timeout=httpx.Timeout(8,connect=2)) as response:
            response.raise_for_status()
            data=bytearray()
            async for part in response.aiter_bytes():
                data.extend(part)
                if len(data)>4096:
                    raise ValueError("oversized response")
            flags=json.loads(data)
        if not isinstance(flags,dict) or not all(type(flags.get(k)) is bool for k in ("ready","hasSession","hasTemplate","hasBrowser")):
            raise ValueError("invalid capabilities")
    except (httpx.HTTPError,ValueError):
        return {"mode":"unavailable","ready":False,"reason":"暂时无法读取百应采集服务状态，可稍后刷新或导入官方榜单。"}
    matched = bool(sku and flags.get("hasProductBinding") is True and flags.get("productMatches") is True)
    scope = "product" if matched else "otherProduct" if flags.get("hasProductBinding") is True else "template" if flags["hasTemplate"] else "none"
    saved = {"authenticated": flags["hasSession"], "bindingScope": scope}
    if flags["ready"] and flags["hasSession"] and (flags["hasTemplate"] or matched) and flags["hasBrowser"]:
        if task is not None and flags.get("needsProductId") is True and not sku:
            return {**saved,"mode":"unconfigured","ready":False,
                    "reason":"百应已授权。请先解析本任务的官方商品 ID，才能打开该商品的成交金额榜。"}
        return {**saved,"mode":"browser","ready":True,"reason":"已保存本商品适用的官方榜单绑定，采集时会重新核对商品及 GMV。" }
    if not flags["hasBrowser"]:
        return {**saved,"mode":"unavailable","ready":False,"reason":"采集服务缺少可用浏览器，请管理员检查安装，或导入官方榜单。"}
    if not flags["hasSession"]:
        return {**saved,"mode":"unconfigured","ready":False,"reason":"尚无可用的百应浏览器授权，请管理员完成官方登录和榜单绑定，或导入官方榜单。"}
    if scope == "otherProduct":
        reason = ("百应已授权。当前固定榜单绑定的是另一商品，请在百应选择本商品并打开视频成交金额榜。"
                  if sku else "百应已授权。请先解析本任务的官方商品 ID，再绑定它的视频成交金额榜。")
    elif scope in {"template", "product"}:
        reason = "已保存登录，但该榜单的绑定会话暂不能复用。请在百应重新确认当前商品的视频成交金额榜。"
    else:
        reason = "已保存百应登录。请在官方窗口选择当前商品并打开含视频成交金额的榜单，然后点「确认榜单」。"
    return {**saved,"mode":"unconfigured","ready":False,"reason":reason}


class BuyinSourceUnavailable(ApiError):
    """The source changed after a run's preflight check."""


async def buyin_status(task=None, *, actor=None, workbench_session=None):
    if settings.buyin_browser_mode != "remote":
        workbench_session = None
    connection=await get_connection("buyin")
    if connection is None:
        from app.core.buyin_snapshots import pending_snapshot
        requested=(task or {}).get("requestedRankingMetric")
        snapshot = await asyncio.to_thread(pending_snapshot,task,buyin_sku(task),metric=requested)
        if snapshot:
            period=snapshot.get("periodLabel") or f"{snapshot['periodStart']} 至 {snapshot['periodEnd']}"
            metric="结算榜" if snapshot["rankingMetric"]=="settlement" else "精确 GMV 榜"
            count=snapshot.get("availableRows",10)
            reason = f"已取得本商品 {period} 的{metric}视频快照 {count} 条。"
            if snapshot.get("partial") and snapshot["rankingMetric"] == "settlement":
                reason = f"已取得本商品 {period} 的{metric} {count}/10 条真实视频，待补齐。"
            elif snapshot.get("partial"):
                reason += "本次读取仅覆盖已取得的记录。"
            if snapshot.get("missingWorkLinks"):
                reason+=f"其中 {snapshot['missingWorkLinks']} 条抖音作品链接需核实后才能提取口播。"
            return {"mode":"snapshot","ready":True,"authenticated":True,"bindingScope":"snapshot","reason":reason,
                    **{key:snapshot[key] for key in ("rankingMetric","periodStart","periodEnd","periodLabel","observedOn","observedAt","missingDescriptions","missingWorkLinks","evidenceType","partial","availableRows","sourceExhausted") if key in snapshot}}
        if settings.buyin_browser_mode == "existing":
            from app.core import buyin_setup_store
            from app.core.buyin_setup import worker_alive
            state = await asyncio.to_thread(buyin_setup_store.get, buyin_setup_store.directory() / "setup.json")
            matched = (state.get("bridgeMode") == "native" and state.get("taskId") == (task or {}).get("id")
                       and state.get("sku") == buyin_sku(task) and state.get("status") in buyin_setup_store.LIVE | {"ready"})
            saved_login = None
            if actor:
                saved_login = await asyncio.to_thread(
                    buyin_setup_store.login_file, buyin_setup_store.directory(), actor, workbench_session)
            authenticated = bool((matched and state.get("loginVerified") and not state.get("loginExpired")
                                  and await asyncio.to_thread(worker_alive, state)) or saved_login)
            saved_report=((task or {}).get("sourceReports") or {}).get("buyin") or {}
            receipts=saved_report.get("rankings") or {}
            saved=receipts.get(requested or "settlement",{}).get("snapshot") or {}
            count=saved.get("availableRows")
            if (saved.get("partial") is True and saved.get("sourceExhausted") is True
                    and type(count) is int and 1<=count<10):
                return {"mode":"unconfigured","ready":False,"authenticated":authenticated,"bindingScope":"none",
                        "partial":True,"availableRows":count,"rankingMetric":requested or "settlement",
                        "reason":f"本期已保存 {count}/10 条真实视频，待补齐。原窗口新增后可重新核对本榜。"}
            reason = ("已连接现有百应窗口，请先核对本商品的原窗口结算金额榜。" if authenticated
                      else "请连接你现有的百应窗口并核对本商品结算金额榜。")
            if saved_login and not matched and not state.get("loginExpired"):
                reason = "已保存百应登录。点击「读取本榜」会在原窗口切换到本商品，无需重新扫码。"
            if not buyin_sku(task):
                reason = "尚未确认本商品编号。点击“读取本榜”会先核对本期已找到的商品卡，再连接原百应窗口读取。"
            if requested == "gmv":
                reason = "现有百应窗口可采集结算金额榜。可切换到结算金额榜读取，或导入获授权的逐视频成交金额明细。"
            return {"mode":"unconfigured","ready":False,"authenticated":authenticated,
                    "savedLoginAvailable":bool(saved_login),"bindingScope":"none",
                    "rankingMetric":requested or "settlement","reason":reason}
        if requested=="settlement":
            return {"mode":"unconfigured","ready":False,"rankingMetric":"settlement",
                    "reason":"尚无本商品可读取的结算榜快照。请在百应按本品结算金额降序并确认近30天，或导入官方结算榜。"}
        return await browser_status(settings.research_source_url.strip().rstrip("/"),task)
    if not connection["enabled"]:
        return {"mode":"disabled","ready":False,"reason":"管理员已停用百应数据接口，可在本步骤导入官方榜单。"}
    return {"mode":"http","ready":True,"reason":"已配置独立的百应数据接口，可以请求本商品榜单。"}


class Lead(VideoFormatFacts):
    url: HttpUrl
    title: str = Field(max_length=4096)
    platform: str = Field(max_length=150)
    productCards: list[ProductCard] = Field(default_factory=list, max_length=100)
    cardChecked: bool = False
    publishedAt: str | None = Field(None, max_length=60)
    likes: int | None = Field(None, ge=0)
    format: str | None = Field(None, max_length=100)
    description: str | None = Field(None, max_length=120_000)
    commerce: bool | None = Field(None, strict=True)
    productUrl: HttpUrl | None = None
    searchQuery: str | None = Field(None, max_length=600)
    searchUrl: HttpUrl | None = None
    similarityEvidence: str | None = Field(None, max_length=2000)


class SearchReceipt(BaseModel):
    query: str = Field(min_length=1, max_length=600)
    searchQuery: str | None = Field(None, max_length=600)
    searchUrl: HttpUrl | None = None
    provider: str | None = Field(None, max_length=100)
    observedOn: date
    candidates: int | None = Field(None, ge=0, strict=True)
    status: Literal["completed","partial","failed"] = "completed"
    candidateUrls: list[HttpUrl] = Field(default_factory=list,max_length=200)


class RankingCoverage(BaseModel):
    scope: Literal["official", "complete_details", "partial"]
    totalVideos: int | None = Field(None, ge=0, strict=True)
    periodStart: date | None = None
    periodEnd: date | None = None


class PublicationWindow(BaseModel):
    start: date
    end: date


class ProviderReport(BaseModel):
    rankingMetric: Literal["gmv","settlement"] | None = None
    rankingCoverage: RankingCoverage | None = None
    searchSucceeded: bool | None = Field(None, strict=True)
    sourceUrl: HttpUrl | None = None
    productUrl: HttpUrl | None = None
    resolvedProductUrl: HttpUrl | None = None
    productName: str | None = Field(None, max_length=160)
    category: str | None = Field(None, max_length=100)
    query: str | None = Field(None, max_length=600)
    benchmarkPublicationWindow: PublicationWindow | None = None
    searches: list[SearchReceipt] = Field(default_factory=list, max_length=30)
    warnings: list[str] = Field(default_factory=list, max_length=100)
    leads: list[Lead] = Field(default_factory=list, max_length=2000)
    cardAttemptedIds: list[str] = Field(default_factory=list, max_length=40)
    formatAttemptedIds: list[str] = Field(default_factory=list, max_length=40)
    rows: list[dict] = Field(max_length=2000)


def validated_report(payload: dict) -> dict:
    # A resolver's optional destination is advisory; the submitted product URL remains authoritative.
    try:
        report = ProviderReport.model_validate(payload)
    except ValidationError as exc:
        problems = exc.errors(include_input=False, include_url=False)
        if all(issue["loc"] == ("resolvedProductUrl",) for issue in problems):
            report = ProviderReport.model_validate({**payload, "resolvedProductUrl": None})
            report.warnings = [*report.warnings[:99], "来源报告中的 resolvedProductUrl 超长或无效，已保留原始商品链接和其他证据。"]
        else:
            fields = "、".join(dict.fromkeys(".".join(map(str, issue["loc"])) for issue in problems[:5]))
            raise ApiError(502, f"视频来源报告字段校验失败（{fields}），请核对字段类型、长度与必填项。") from exc
    return report.model_dump(mode="json")


def format_candidate_ids(task, records):
    from app.core.research.evidence import publication_day
    candidates = []
    for row in records:
        cards = row.get("productCards") or []
        raw_day = row.get("publishedAt")
        day = ""
        if raw_day:
            try:
                day = publication_day(raw_day)
            except ValueError:
                day = str(raw_day)[:10]
        if (not cards or row.get("format") or row.get("isPhotoPost")
                or day and not task["windowStart"] <= day <= task["windowEnd"]):
            continue
        same = any(card.get("matched") is True or card.get("relation") == "same" for card in cards)
        similar = row.get("matchType") == "similar_product" or any(card.get("relation") == "similar" for card in cards)
        key = video_key(row["url"])
        if (same or similar) and key.startswith("dy_"):
            candidates.append((row.get("formatAttemptAt") or "", not same, key[3:]))
    return list(dict.fromkeys(key for _,_,key in sorted(candidates)))[:40]


async def collect(task: dict, stage: str) -> dict:
    from app.core.research.product_identity import product_url
    canonical = product_url(task)
    query = {key: task[key] for key in ("productUrl", "productName", "category", "candidateCount",
                                        "sampleSize", "windowStart", "windowEnd", "query")}
    if stage == "buyin" and canonical:
        if (sku := buyin_sku(task)) and product_key(canonical) == "douyin-product:" + sku:
            query["resolvedUrl"] = canonical
            if not query["productUrl"]:
                query["productUrl"] = canonical
    if stage=="buyin" and task.get("requestedRankingMetric"):
        query["rankingMetric"]=task["requestedRankingMetric"]
    if stage == "benchmarks":
        query["referenceProductUrl"] = task["productUrl"]
        query["searchQueries"] = task.get("searchQueries") or [task["query"]]
        query["benchmarkPublicationWindow"] = task.get("benchmarkPublicationWindow") or benchmark_publication_window()
        if task.get("benchmarkSearchQueries"):
            query["benchmarkQueriesEdited"] = True
        missing = task["candidateCount"] - len(task.get("benchmarks") or [])
        query["requestedSlots"] = missing or task["candidateCount"]
        excluded = rejected_benchmark_ids(task)
        if missing:
            excluded.update(row["id"] for row in task.get("benchmarks") or [])
        query["excludedVideoIds"] = sorted(excluded)
    if stage == "discovery":
        from app.core.research.categories import category_terms
        query["relatedCategories"] = list(category_terms(task.get("category") or task.get("productName")))
    stage_connection = None if stage == "carts" else await get_connection(stage)
    if stage=="benchmarks" and (linked:=task.get("linkedBenchmarkRequest")):
        if stage_connection is not None and not stage_connection["enabled"]:
            raise ApiError(503,"对标来源已停用，请在设置里启用后重试。")
        if not trusted_service(settings.research_source_url.strip().rstrip("/")):
            raise ApiError(503,"补搜带商品链接的对标需要受信 Java 采集服务。")
        stage_connection=None
        query.update(requireProductLinks=True,requestedSlots=linked["requestedSlots"],
                     excludedVideoIds=linked["excludedVideoIds"],cartVideoIds=linked["cartVideoIds"],
                     cartSearchTerms=linked["cartSearchTerms"])
    headers = {}
    if stage_connection is not None:
        if not stage_connection["enabled"]:
            if stage == "buyin":
                raise BuyinSourceUnavailable(503, "百应数据接口已停用，可重新启用或导入本商品的官方榜单。")
            raise ApiError(503, "此阶段的数据接口已停用，可重新启用或导入授权报告。")
        endpoint = stage_connection["baseUrl"]
        if stage_connection["apiKey"]:
            headers["Authorization"] = "Bearer " + stage_connection["apiKey"]
    else:
        service = settings.research_source_url.rstrip("/")
        if stage == "buyin":
            from app.core.buyin_snapshots import pending_snapshot
            snapshot = await asyncio.to_thread(pending_snapshot,task,buyin_sku(task),metric=task.get("requestedRankingMetric"))
            if snapshot:
                return await collect_snapshot(task, snapshot)
            if settings.buyin_browser_mode == "existing":
                raise BuyinSourceUnavailable(409,"请先核对原百应窗口中的本商品榜单，再读取已核实的本榜记录。")
            if task.get("requestedRankingMetric")=="settlement":
                raise BuyinSourceUnavailable(409,"本商品结算榜快照尚不可用，请在官方商品页确认本品结算榜或导入报表。")
        if not service:
            raise ApiError(503, "未连接视频数据源。请配置 RESEARCH_SOURCE_URL 或导入授权报告。")
        if stage == "buyin":
            status=await browser_status(service, task)
            if not status["ready"]:
                raise BuyinSourceUnavailable(409 if status["mode"]=="unconfigured" else 503,status["reason"])
        endpoint = f"{service}/collect/{stage}"
        if stage in {"discovery", "carts"} and service in LOCAL_BRIDGES | {settings.research_trusted_bridge_url.strip().rstrip("/")}:
            records = [*task.get("sourceReports", {}).get("discovery", {}).get("leads", []), *task.get("discoveryPool", [])]
            pending = [v for v in records if not v.get("cardChecked") and not v.get("productCards")]
            product_name = task.get("productName") or ""
            pending.sort(key=lambda v: (v.get("cartAttemptAt") or "", not (product_name and product_name in v.get("title", ""))))
            ids = [key[3:] for v in pending if (key := video_key(v["url"])).startswith("dy_")]
            if ids:
                query["cardCandidateIds"] = list(dict.fromkeys(ids))[:40]
            if stage == "discovery" and (formats := format_candidate_ids(task, records)):
                query["formatCandidateIds"] = formats
        if stage == "carts" and not query.get("cardCandidateIds"):
            raise ApiError(409, "当前没有可交给已连接采集器补查的小黄车作品。")
        if stage in {"benchmarks", "carts"} and (task.get("resolvedProductUrl") or task.get("manualSku")):
            query["resolvedUrl"] = canonical
        overrides = {}
        providers = ("tikhub", "searxng") if stage in {"discovery", "benchmarks"} else ("tikhub",)
        for name in providers:
            saved = await get_connection(name)
            if saved is not None:
                overrides[name] = {key: saved[key] for key in ("enabled", "baseUrl", "apiKey")}
        if overrides or settings.research_bridge_token:
            trusted = settings.research_trusted_bridge_url.strip().rstrip("/")
            if service not in LOCAL_BRIDGES and service != trusted:
                raise ApiError(503, "该视频服务尚未登记为可信 Java 采集服务。请管理员核对连接地址后配置 RESEARCH_TRUSTED_BRIDGE_URL。")
            if overrides:
                query["_connections"] = overrides
            if settings.research_bridge_token:
                headers["Authorization"] = "Bearer " + settings.research_bridge_token
    try:
        client = _client_instance()
        async with client.stream("POST", endpoint, json=query, headers=headers,
                                 timeout=httpx.Timeout(240, connect=10)) as response:
            contents = bytearray()
            async for chunk in response.aiter_bytes():
                contents.extend(chunk)
                if len(contents) > 8_000_000:
                    raise ApiError(502, "来源报告过大，请减少单次返回条数。")
    except httpx.RequestError as exc:
        raise ApiError(503, "无法连接视频数据源，请检查来源服务后重试或导入授权报告。") from exc
    if not response.is_success and stage_connection is not None:
        raise ApiError(502, f"已配置的阶段接口返回 HTTP {response.status_code}，请检查地址与授权。")
    try:
        payload = json.loads(contents)
    except ValueError as exc:
        raise ApiError(502, "视频数据源返回了无法识别的报告。") from exc
    if not isinstance(payload, dict):
        raise ApiError(502, "视频数据源返回了无效报告。")
    if response.is_error:
        message = payload.get("error")
        raise ApiError(503 if response.status_code >= 500 else response.status_code,
                       str(message or "来源服务暂时无法完成采集。")[:600])
    report = validated_report(payload)
    if stage in {"discovery", "benchmarks"} and not report.get("rows") and not report.get("leads"):
        failure = next((warning for warning in report.get("warnings") or []
                        if "失败" in warning or "HTTP 402" in warning or "余额" in warning), "")
        if failure:
            raise ApiError(503, "视频搜索来源不可用：" + failure[:300])
    if stage == "benchmarks":
        expected = query["benchmarkPublicationWindow"]
        if report.get("benchmarkPublicationWindow") not in (None, expected):
            raise ApiError(502, "对标来源回执的发布时间范围与本次请求不一致。")
        report["benchmarkPublicationWindow"] = expected
    return report


async def collect_snapshot(task, snapshot):
    from app.core.buyin_snapshots import snapshot_rows
    captured = await asyncio.to_thread(snapshot_rows,task["id"],snapshot)
    if not isinstance(captured, dict) or not isinstance(captured.get("rows"), list) or not captured.get("sourceUrl"):
        raise BuyinSourceUnavailable(503, "已保存的百应榜单快照文件不完整或已损坏，请重新读取或导入榜单。")
    rows = captured["rows"]
    from app.core.research.product_identity import product_url
    report = validated_report({"sourceUrl":captured["sourceUrl"],"rows":rows,
                               "productUrl":product_url(task),
                               "rankingMetric":snapshot["rankingMetric"], "rankingCoverage":snapshot.get("rankingCoverage")})
    report["snapshot"] = {key:snapshot[key] for key in ("id","rankingMetric","periodStart","periodEnd","periodLabel","observedOn","observedAt","capturedAt","evidenceType","sourceSnapshotId","missingWorkLinks","partial","availableRows","sourceExhausted") if key in snapshot}
    return report