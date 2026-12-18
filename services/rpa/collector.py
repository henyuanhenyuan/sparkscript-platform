"""内置 RPA 的最小采集器。

只做「尽力采集 + 如实报告」：公开页能拿到的就写回；拿不到（登录、字幕、榜单、
挂车证据）就抛 Blocked，由 agent 通过 release 记录阻断原因，不伪造材料。
"""

import asyncio
import json
import os
import re
import time
import urllib.request

import tikhub
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote, urlparse


class Blocked(Exception):
    """采集缺条件；消息会原样显示给操作者。"""


@dataclass
class Config:
    headless: bool = True
    douyin_state: str | None = None
    buyin_state: str | None = None
    buyin_url: str | None = None
    ollama_base: str = ""
    model: str = "qwen3:4b"
    timeout_ms: int = 30_000
    scrolls: int = 8
    max_videos: int = 70
    search_concurrency: int = 2
    job_timeout_seconds: int = 600

    @classmethod
    def from_env(cls) -> "Config":
        def flag(name: str, default: bool) -> bool:
            raw = os.environ.get(name)
            if raw is None:
                return default
            return raw.strip().lower() not in ("0", "false", "no", "off")

        return cls(
            headless=flag("RPA_HEADLESS", True),
            douyin_state=os.environ.get("RPA_DOUYIN_STATE") or None,
            buyin_state=os.environ.get("RPA_BUYIN_STATE") or None,
            buyin_url=os.environ.get("RPA_BUYIN_URL") or None,
            ollama_base=(os.environ.get("RPA_OLLAMA_URL") or os.environ.get("OLLAMA_BASE_URL") or "").rstrip("/"),
            model=os.environ.get("LOCAL_MODEL") or "qwen3:4b",
            timeout_ms=int(os.environ.get("RPA_TIMEOUT_MS") or "30000"),
            scrolls=int(os.environ.get("RPA_SCROLLS") or "8"),
            max_videos=int(os.environ.get("RPA_MAX_VIDEOS") or "70"),
            search_concurrency=max(1, int(os.environ.get("RPA_SEARCH_CONCURRENCY") or "2")),
            job_timeout_seconds=max(60, int(os.environ.get("RPA_JOB_TIMEOUT_SECONDS") or "600")),
        )


def beijing_today() -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()


def _parse_day(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _month_before(day: date) -> date:
    year, month = day.year, day.month - 1
    if month == 0:
        year, month = year - 1, 12
    while True:
        try:
            return date(year, month, day.day)
        except ValueError:
            day = day.replace(day=day.day - 1)


def parse_count(value: object) -> int | None:
    text = str(value or "").strip().replace(",", "").replace("+", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(万|w|W|亿)?", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit in ("万", "w", "W"):
        number *= 10_000
    elif unit == "亿":
        number *= 100_000_000
    return int(number)


def parse_published(text: str, body: str = "") -> str | None:
    today = _parse_day(beijing_today())
    for source in (text, body):
        if not source:
            continue
        match = re.search(r"(20\d{2})[-年./](\d{1,2})[-月./](\d{1,2})", source)
        if match:
            try:
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3))).isoformat()
            except ValueError:
                continue
        match = re.search(r"(\d{4})-(\d{2})-(\d{2})", source)
        if match:
            return match.group(0)
        match = re.search(r"(\d+)\s*天前", source)
        if match and today:
            return (today - timedelta(days=int(match.group(1)))).isoformat()
        match = re.search(r"(\d+)\s*小时前|刚刚", source)
        if match and today:
            return today.isoformat()
        match = re.search(r"发布时间[：:]\s*(20\d{2}-\d{2}-\d{2})", source)
        if match:
            return match.group(1)
    return None


CATEGORY_RULES = (
    ("唇膜", "唇膜", ("唇膜", "唇部护理", "唇膏")),
    ("唇膏", "唇膏", ("唇膏", "唇部护理", "唇膜")),
    ("唇釉", "唇釉", ("唇釉", "唇部护理", "唇膜")),
    ("眼膜", "眼膜", ("眼膜", "眼部护理")),
    ("眼霜", "眼霜", ("眼膜", "眼部护理")),
    ("面霜", "面霜", ("面霜", "秋冬护肤")),
    ("面膜", "面膜", ("面膜", "涂抹面膜", "秋冬护肤")),
    ("定妆", "定妆喷雾", ("定妆喷雾", "定妆", "底妆")),
    ("高光", "高光", ("高光", "提亮", "底妆")),
    ("提亮", "提亮", ("高光", "提亮", "底妆")),
    ("遮瑕", "遮瑕", ("遮瑕", "遮瑕液", "底妆")),
)


def _query_plan(basis: dict) -> list[str]:
    """按大品类及相关品类搜索；不把卖点短语硬拼成搜索词。"""
    category = str(basis.get("category") or "").strip()
    base, related = category, ()
    for keyword, name, terms in CATEGORY_RULES:
        if keyword in category:
            base, related = name, terms
            break
    queries = [base, *related] if base else []
    if re.search("提亮|高光", category):
        queries += ["遮瑕", "遮瑕液", "遮瑕盘", "液体腮红", "泪沟遮瑕", "高光液", "妆前乳"]
    return list(dict.fromkeys(query for query in queries if query))


VIDEO_JS = r"""
() => {
  const txt = (sel) => (document.querySelector(sel)?.textContent || "").trim();
  const body = document.body ? (document.body.innerText || "") : "";
  const desc = document.querySelector('meta[name="description"]')?.content || "";
  const blobs = [];
  document.querySelectorAll('script').forEach((node) => {
    const text = node.textContent || "";
    if (text.length > 20 && text.length < 3000000 && /video|nickname|digg_count|create_time/.test(text)) {
      blobs.push(text.slice(0, 600000));
    }
  });
  const tracks = Array.from(document.querySelectorAll('track')).map((node) => node.src).filter(Boolean);
  return {
    title: document.title || "",
    desc,
    author: txt('[data-e2e="video-author-name"]') || txt('[data-e2e="user-name"]') || txt('[data-e2e="video-author"]'),
    likes: txt('[data-e2e="like-count"]'),
    digg: txt('[data-e2e="video-player-digg"]'),
    followers: txt('[data-e2e="follower-count"]') || txt('[data-e2e="user-fans"]'),
    publish: txt('[data-e2e="publish-time"]'),
    videoDesc: txt('[data-e2e="video-desc"]'),
    cart: !!document.querySelector(
      'a[href*="haohuo.jinritemai.com"], [data-e2e*="cart"], [data-e2e*="shop"], [class*="cart"], [class*="Cart"]'
    ),
    cartUrl: (() => {
      const anchor = document.querySelector('a[href*="haohuo.jinritemai.com"]');
      if (anchor && anchor.href) return anchor.href;
      const match = body.match(/https?:\/\/haohuo\.jinritemai\.com\/[^\s"'<>]+/);
      return match ? match[0] : "";
    })(),
    duration: (document.querySelector('video')?.duration || 0),
    tracks,
    body: body.slice(0, 12000),
    blobs: blobs.slice(0, 3),
  };
}
"""


def _json_pick(blobs: list[str], key: str) -> object | None:
    for blob in blobs:
        match = re.search(rf'"{re.escape(key)}"\s*:\s*("(?:[^"\\]|\\.)*"|\d+)', blob)
        if not match:
            continue
        raw = match.group(1)
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            continue
    return None


def _first_text(*values: object) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _unique_result_count(parts: list[dict]) -> int:
    ids: set[str] = set()
    for part in parts:
        for item in part.get("results") or []:
            video_id = str(item.get("videoId") or "")
            if video_id:
                ids.add(video_id)
    return len(ids)


def _merge_payloads(target: int, pipeline: dict, parts: list[dict]) -> dict:
    results: dict[str, dict] = {}
    searches: list[dict] = []
    seen_search: set[tuple] = set()
    observed = ""
    for part in parts:
        observed = observed or str(part.get("observedOn") or "")
        for run in part.get("searches") or []:
            key = (run.get("query"), run.get("searchUrl"))
            if key not in seen_search:
                seen_search.add(key)
                searches.append(run)
        for item in part.get("results") or []:
            video_id = str(item.get("videoId") or "")
            if video_id and video_id not in results:
                results[video_id] = item
    ordered = sorted(results.values(), key=lambda item: -int(item.get("likes") or 0))
    for index, item in enumerate(ordered):
        item["role"] = "hook" if index < max(5, target // 2) else "selling"
    return {
        "sellingRevision": pipeline.get("sellingRevision"),
        "observedOn": observed or beijing_today(),
        "platform": "douyin_web",
        "sort": "likes_desc",
        "searches": searches,
        "results": ordered,
    }


async def _playwright_browser(config: Config):
    try:
        from playwright.async_api import async_playwright
    except ImportError as error:  # pragma: no cover - depends on host install
        raise Blocked(
            "内置 RPA 未安装 Playwright。请在 API 使用的 Python 里执行 "
            "`pip install playwright` 和 `playwright install chromium`，或让影刀领取。"
        ) from error
    playwright = await async_playwright().start()
    try:
        try:
            browser = await playwright.chromium.launch(headless=config.headless)
        except Exception:
            try:
                browser = await playwright.chromium.launch(
                    headless=config.headless, channel="msedge"
                )
            except Exception as error:  # noqa: BLE001 - explain how to fix instead of dumping the banner
                raise Blocked(
                    "内置 RPA 浏览器不可用：请在 API 的 Python 里执行 `playwright install chromium`，"
                    "或确保本机安装了 Microsoft Edge；也可让影刀领取。"
                ) from error
    except Exception:
        await playwright.stop()
        raise
    return playwright, browser


async def collect(
    task: dict, stage: str, config: Config, progress=None
) -> tuple[str, dict, str]:
    pipeline = task.get("pipeline") or {}
    if stage != "douyin_search":
        playwright, browser = await _playwright_browser(config)
        try:
            return await _collect_selling(browser, task, config)
        finally:
            await browser.close()
            await playwright.stop()

    # 采集后端自动择优：TikHub → DrissionPage → Playwright，能采到就采用，能合并就合并。
    target = int(task.get("candidateTarget") or 10)
    parts: list[dict] = []
    errors: list[str] = []

    if tikhub.enabled():
        try:
            action, payload, summary = await asyncio.to_thread(_collect_search_tikhub, task)
            parts.append(payload)
            if _unique_result_count(parts) >= target:
                return action, _merge_payloads(target, pipeline, parts), summary
        except Exception as error:  # noqa: BLE001 - fall through to browser backends
            errors.append(f"TikHub：{error}")
            print(f"TikHub 采集未完成，继续尝试浏览器：{error}", flush=True)

    engine = (os.environ.get("RPA_ENGINE") or "auto").lower()
    if engine != "playwright":
        try:
            action, payload, summary = await _collect_search_dp(task, config, progress)
            parts.append(payload)
            if _unique_result_count(parts) >= target:
                return action, _merge_payloads(target, pipeline, parts), summary
        except ImportError:
            pass  # DrissionPage not installed; fall back to Playwright.
        except Exception as error:  # noqa: BLE001 - fall through to Playwright
            errors.append(f"DrissionPage：{error}")
            print(f"DrissionPage 采集未完成，继续尝试 Playwright：{error}", flush=True)

    try:
        playwright, browser = await _playwright_browser(config)
        try:
            action, payload, summary = await _collect_search(browser, task, config, progress)
            parts.append(payload)
        finally:
            await browser.close()
            await playwright.stop()
    except Exception as error:  # noqa: BLE001 - report combined reasons below
        errors.append(f"Playwright：{error}")
        print(f"Playwright 采集未完成：{error}", flush=True)

    if not parts:
        raise Blocked("内置 RPA 采集失败：" + "；".join(errors[:3]))
    merged = _merge_payloads(target, pipeline, parts)
    if not merged["results"]:
        raise Blocked("内置 RPA 没有采到合格候选：" + "；".join(errors[:3]))
    summary = f"已合并采集 {len(merged['results'])}/{target} 条合格候选人（TikHub/浏览器自动择优）。"
    return "research_douyin", merged, summary


def _collect_search_tikhub(task: dict) -> tuple[str, dict, str]:
    """TikHub：近一个月搜索 → 按点赞 → 单视频详情核验商品卡，不需要浏览器登录。"""
    pipeline = task.get("pipeline") or {}
    basis = pipeline.get("buyin") or pipeline.get("searchBasis") or {}
    if not basis:
        raise Blocked("还没有卖点依据，不能搜索对标。请先完成卖点提炼。")
    queries = _query_plan(basis)
    if not queries:
        raise Blocked("卖点依据里没有可用的搜索词（缺 category）。")
    target = int(task.get("candidateTarget") or 10)
    observed = datetime.strptime(beijing_today(), "%Y-%m-%d").date()
    product = str(task.get("productName") or "").strip()
    detail_budget = max(0, int(os.environ.get("TIKHUB_DETAIL_BUDGET") or "40"))
    searches: list[dict] = []
    skipped: dict[str, int] = {}
    pool: dict[str, tuple[dict, str]] = {}
    top10_ids = {item.get("videoId") for item in basis.get("top10") or []}

    def note(reason: str) -> None:
        skipped[reason] = skipped.get(reason, 0) + 1

    for query in queries[:4]:
        try:
            items = tikhub.search_items(query)
        except tikhub.Blocked as error:
            note("TikHub 搜索失败")
            if pool:
                break
            raise Blocked(str(error))
        search_url = "https://www.douyin.com/search/" + quote(query) + "?type=video"
        searches.append(
            {
                "query": query,
                "searchUrl": search_url,
                "evidenceUrl": search_url,
                "observedOn": observed.isoformat(),
            }
        )
        for item in items:
            video_id = str(item.get("itemId") or "").strip()
            if not video_id or video_id in pool or video_id in top10_ids:
                continue
            reason = tikhub.basic_reason(item, observed, product)
            if reason:
                note(reason)
                continue
            pool[video_id] = (item, query)

    if not pool:
        reasons = "、".join(f"{key}{value}条" for key, value in skipped.items()) or "无可用样本"
        raise Blocked(f"TikHub 没有返回进入核验的视频：{reasons}。")

    results: list[dict] = []
    for item, query in sorted(pool.values(), key=lambda pair: -int(pair[0].get("likes") or 0)):
        if len(results) >= target or detail_budget <= 0:
            break
        video_id = str(item.get("itemId") or "").strip()
        try:
            detail = tikhub.video_detail(video_id)
        except tikhub.Blocked:
            note("详情读取失败")
            continue
        detail_budget -= 1
        candidate, reason = tikhub.normalize(item, query, observed, product, detail)
        if candidate is None:
            note(reason or "不符合采集范围")
            continue
        results.append(candidate)

    if not results:
        reasons = "、".join(f"{key}{value}条" for key, value in skipped.items()) or "无可用样本"
        raise Blocked(f"TikHub 没有返回符合条件的候选：{reasons}。")
    results.sort(key=lambda item: -int(item.get("likes") or 0))
    for index, item in enumerate(results):
        item["role"] = "hook" if index < max(5, target // 2) else "selling"
    payload = {
        "sellingRevision": pipeline.get("sellingRevision"),
        "observedOn": observed.isoformat(),
        "platform": "douyin_web",
        "sort": "likes_desc",
        "searches": searches,
        "results": results,
    }
    summary = f"TikHub 采集 {len(results)}/{target} 条合格候选；跳过：{skipped or '无'}。"
    return "research_douyin", payload, summary


async def _collect_search_dp(task: dict, config: Config, progress=None) -> tuple[str, dict, str]:
    import douyin_dp

    pipeline = task.get("pipeline") or {}
    basis = pipeline.get("buyin") or pipeline.get("searchBasis") or {}
    if not basis:
        raise Blocked("还没有卖点依据，不能搜索对标。请先完成卖点提炼。")
    queries = _query_plan(basis)
    if not queries:
        raise Blocked("卖点依据里没有可用的搜索词（缺 category 或 points）。")
    target = int(task.get("candidateTarget") or 10)
    results: list[dict] = []
    seen: set[str] = set()
    searches: list[dict] = []
    skipped: dict[str, int] = {}
    observed = None

    def report(message: str, data: dict | None = None) -> None:
        if progress is None:
            return
        try:
            progress(message, data or {})
        except Exception:  # noqa: BLE001 - progress reporting must never break collection
            pass

    deadline = time.monotonic() + config.job_timeout_seconds
    for query in queries[:4]:
        if time.monotonic() > deadline:
            skipped["采集超时"] = skipped.get("采集超时", 0) + 1
            break
        want = max(1, target - len(results))
        try:
            data = await asyncio.to_thread(
                douyin_dp.search,
                query,
                want,
                report,
                str(task.get("productName") or "").strip() or None,
                max(60.0, deadline - time.monotonic()),
                config.headless,
            )
        except douyin_dp.Blocked as error:
            if results:
                break
            raise Blocked(str(error))
        observed = data.get("observedOn") or observed
        for entry in data.get("searches") or []:
            if not any(item.get("query") == entry.get("query") for item in searches):
                searches.append(entry)
        for item in data.get("results") or []:
            if item["videoId"] in seen:
                continue
            seen.add(item["videoId"])
            results.append(item)
        skipped.update(data.get("skipped") or {})
        if len(results) >= target:
            break

    if not results:
        raise Blocked("没有采集到合格候选。")
    observed = observed or (datetime.now(timezone.utc) + timedelta(hours=8)).date().isoformat()
    payload = {
        "sellingRevision": pipeline.get("sellingRevision"),
        "observedOn": observed,
        "platform": "douyin_web",
        "sort": "likes_desc",
        "searches": searches,
        "results": sorted(results, key=lambda item: -item["likes"]),
    }
    summary = f"已采集 {len(results)}/{target} 条合格候选；跳过原因：{skipped or '无'}。"
    return ("research_douyin", payload, summary)


async def _collect_search(browser, task: dict, config: Config, progress=None) -> tuple[str, dict, str]:
    def report(message: str, data: dict | None = None) -> None:
        if progress is None:
            return
        try:
            progress(message, data or {})
        except Exception:  # noqa: BLE001 - progress reporting must never break collection
            pass

    pipeline = task.get("pipeline") or {}
    basis = pipeline.get("buyin") or pipeline.get("searchBasis") or {}
    if not basis:
        raise Blocked("还没有卖点依据，不能搜索对标。请先完成卖点提炼。")
    queries = _query_plan(basis)
    if not queries:
        raise Blocked("卖点依据里没有可用的搜索词（缺 category 或 points）。")
    target = int(task.get("candidateTarget") or 10)
    report(f"正在按卖点搜索抖音，目标 {target} 条候选。", {"target": target, "percent": 0})
    context = await browser.new_context(
        storage_state=config.douyin_state or None,
        locale="zh-CN",
        viewport={"width": 1440, "height": 900},
    )
    observed = beijing_today()
    searches: list[dict] = []
    found: dict[str, dict] = {}
    deadline = time.monotonic() + config.job_timeout_seconds
    search_sem = asyncio.Semaphore(max(1, config.search_concurrency))

    async def discover_query(query: str) -> dict | None:
        async with search_sem:
            if time.monotonic() > deadline:
                return None
            tab = await context.new_page()
            try:
                search_url = "https://www.douyin.com/search/" + quote(query) + "?type=video"
                try:
                    await tab.goto(search_url, wait_until="domcontentloaded", timeout=config.timeout_ms)
                except Exception:  # noqa: BLE001 - one broken query should not kill the run
                    return None
                await tab.wait_for_timeout(2000)
                # 抖音搜索范围：一个月内 + 最多点赞（与源采集范围一致；失败时仍由逐条核对兜底）
                try:
                    filter_button = tab.get_by_text("筛选", exact=True).first
                    if await filter_button.is_visible():
                        await filter_button.hover()
                        for label in ("一个月内", "一月内", "一个月", "最多点赞"):
                            option = tab.get_by_text(label, exact=True).first
                            if await option.is_visible():
                                await option.click()
                                await tab.wait_for_timeout(250)
                except Exception:  # noqa: BLE001 - filters are best effort; post-checks still enforce scope
                    pass
                for _ in range(max(1, config.scrolls)):
                    if time.monotonic() > deadline:
                        break
                    await tab.mouse.wheel(0, 2400)
                    await tab.wait_for_timeout(700)
                links = await tab.eval_on_selector_all(
                    'a[href*="/video/"]',
                    "nodes => nodes.map(n => ({href: n.href, text: (n.innerText || '').slice(0, 240)}))",
                )
                return {"query": query, "searchUrl": search_url, "links": links}
            finally:
                await tab.close()

    try:
        discovered = await asyncio.gather(
            *(discover_query(query) for query in queries[:6]), return_exceptions=True
        )
    finally:
        await context.close()
    for batch in discovered:
        if not isinstance(batch, dict):
            continue
        searches.append(
            {
                "query": batch["query"],
                "searchUrl": batch["searchUrl"],
                "evidenceUrl": batch["searchUrl"],
                "observedOn": observed,
            }
        )
        for link in batch["links"]:
            parsed = urlparse(link.get("href") or "")
            match = re.search(r"/video/(\d+)", parsed.path)
            if not match:
                continue
            video_id = match.group(1)
            if video_id in found:
                continue
            found[video_id] = {
                "videoId": video_id,
                "url": f"https://www.douyin.com/video/{video_id}",
                "query": batch["query"],
                "cardText": link.get("text") or "",
            }
        report(
            f"搜索「{batch['query']}」：累计发现 {len(found)} 条视频，目标 {target} 条。",
            {
                "target": target,
                "found": len(found),
                "percent": min(50, round(len(found) / max(target * 2, 1) * 50)),
            },
        )

    if not found:
        raise Blocked(
            "抖音搜索页没有解析到视频链接。通常是未登录、验证码或页面结构变化；"
            "请提供 RPA_DOUYIN_STATE 登录态，或让影刀领取。"
        )

    valid: list[dict] = []
    skipped: dict[str, int] = {}
    visited = 0
    observed_day = _parse_day(observed) or date.today()
    month_floor = _month_before(observed_day)
    detail_context = await browser.new_context(
        storage_state=config.douyin_state or None,
        locale="zh-CN",
        viewport={"width": 1440, "height": 900},
    )
    try:
        detail = await detail_context.new_page()
        report(
            f"已找到 {len(found)} 条视频，开始逐条核对近1个月、粉丝与挂车条件。",
            {"target": target, "found": len(found), "percent": 50},
        )
        for item in list(found.values())[: config.max_videos]:
            if time.monotonic() > deadline:
                skipped["采集超时"] = skipped.get("采集超时", 0) + 1
                break
            visited += 1
            if visited % 5 == 0:
                report(
                    f"已核对 {visited} 条视频，其中 {len(valid)} 条符合条件。",
                    {
                        "target": target,
                        "found": len(found),
                        "visited": visited,
                        "valid": len(valid),
                        "percent": min(95, round(50 + len(valid) / max(target, 1) * 45)),
                    },
                )
            try:
                await detail.goto(item["url"], wait_until="domcontentloaded", timeout=config.timeout_ms)
                await detail.wait_for_timeout(1800)
                info = await detail.evaluate(VIDEO_JS)
            except Exception:  # noqa: BLE001
                skipped["页面打不开"] = skipped.get("页面打不开", 0) + 1
                continue
            blobs = info.get("blobs") or []
            body = _first_text(info.get("body"), info.get("desc"), item.get("cardText"))
            haystack = f"{body} {item.get('cardText') or ''}"
            if any(word in haystack for word in ("直播回放", "直播切片", "信息流广告", "游戏", "电视剧", "电竞")):
                skipped["直播、广告或无关素材"] = skipped.get("直播、广告或无关素材", 0) + 1
                continue
            product_name = str(task.get("productName") or "").strip()
            if len(product_name) >= 4 and product_name in haystack:
                skipped["含目标商品或品牌"] = skipped.get("含目标商品或品牌", 0) + 1
                continue
            followers = parse_count(info.get("followers")) or parse_count(_json_pick(blobs, "follower_count"))
            if not followers:
                match = re.search(r"粉丝\s*([\d.]+[万亿]?)\s*获赞", body)
                followers = parse_count(match.group(1)) if match else None
            if not followers:
                match = re.search(r"([\d.]+[万亿]?)\s*粉丝", body)
                followers = parse_count(match.group(1)) if match else None
            published = parse_published(info.get("publish") or "", body)
            create_time = _json_pick(blobs, "create_time")
            if not published and isinstance(create_time, (int, float)) and create_time > 0:
                published = (datetime.fromtimestamp(create_time, timezone.utc) + timedelta(hours=8)).date().isoformat()
            if not published:
                skipped["发布日期未知"] = skipped.get("发布日期未知", 0) + 1
                continue
            day = _parse_day(published)
            if not day or day < month_floor or day > observed_day:
                skipped["超出近1个月窗口"] = skipped.get("超出近1个月窗口", 0) + 1
                continue
            if followers is None:
                skipped["粉丝数未知"] = skipped.get("粉丝数未知", 0) + 1
                continue
            if followers > 100_000:
                skipped["粉丝超过10万"] = skipped.get("粉丝超过10万", 0) + 1
                continue
            # 与源采集范围一致：打开同一视频的商品卡弹层，核实「购物｜…」挂车证据。
            modal_url = (
                "https://www.douyin.com/search/" + quote(item["query"]) + "?modal_id=" + item["videoId"]
            )
            try:
                await detail.goto(modal_url, wait_until="domcontentloaded", timeout=config.timeout_ms)
                await detail.wait_for_timeout(1500)
                shop = detail.locator(".xgplayer-shop-anchor").first
                shopping_label = (
                    ((await shop.inner_text()).split("\n") or [""])[0].strip()
                    if await shop.is_visible()
                    else ""
                )
            except Exception:  # noqa: BLE001 - unreadable modal counts as missing evidence
                shopping_label = ""
            if not re.match(r"^购物\s*[|｜]", shopping_label):
                skipped["未核实同视频商品卡"] = skipped.get("未核实同视频商品卡", 0) + 1
                continue
            creator = _first_text(info.get("author"), _json_pick(blobs, "nickname"), "未知达人")
            likes = (
                parse_count(info.get("likes"))
                or parse_count(info.get("digg"))
                or parse_count(_json_pick(blobs, "digg_count"))
                or 0
            )
            popup_digg = detail.locator('[data-e2e="video-player-digg"]').first
            if await popup_digg.is_visible():
                likes = parse_count(await popup_digg.inner_text()) or likes
            description = _first_text(info.get("videoDesc"), info.get("desc"), info.get("title"), item.get("cardText"))
            cart_url = str(info.get("cartUrl") or "").strip()
            if not cart_url:
                try:
                    anchor = detail.locator('a[href*="haohuo.jinritemai.com"]').first
                    if await anchor.is_visible():
                        cart_url = (await anchor.get_attribute("href")) or ""
                except Exception:  # noqa: BLE001 - cart link is optional extra evidence
                    cart_url = ""
            segments = [part.strip() for part in re.split(r"[。！？!?；;\n]+", description) if part.strip()][:10]
            structure = (
                [{"label": part[:40], "keep": True, "reason": ""} for part in segments]
                or [{"label": "整段口播", "keep": True, "reason": ""}]
            )
            valid.append(
                {
                    "videoId": item["videoId"],
                    "url": item["url"],
                    "title": (description or info.get("title") or item["videoId"])[:200],
                    "creator": creator[:80],
                    "query": item["query"],
                    "likes": int(likes),
                    "publishedOn": published,
                    "followers": int(followers),
                    "contentType": "ugc",
                    "shoppingCart": True,
                    "cartUrl": cart_url,
                    "shoppingLabel": shopping_label,
                    "shoppingEvidenceUrl": modal_url,
                    "metricsEvidenceUrl": item["url"],
                    "openingText": description[:200],
                    "visual": "搜索页视频卡片与视频首帧（内置 RPA 记录）",
                    "reason": f"在「{item['query']}」搜索结果中按点赞筛选；粉丝 {followers}，用于参考开头与卖点结构。",
                    "role": "hook" if len(valid) < max(5, target // 2) else "selling",
                    "duplicateNote": "",
                    "structure": structure,
                }
            )
            if len(valid) >= target:
                break
    finally:
        await detail_context.close()

    if not valid:
        reasons = "、".join(f"{key}{count}条" for key, count in skipped.items()) or "无可用样本"
        raise Blocked(
            f"已打开 {visited} 条视频，但没有一条同时满足近1个月、粉丝≤10万、有挂车证据：{reasons}。"
            "可补充登录态后重试，或让影工领取。"
        )
    payload = {
        "sellingRevision": pipeline.get("sellingRevision"),
        "observedOn": observed,
        "platform": "douyin_web",
        "sort": "likes_desc",
        "searches": searches,
        "results": sorted(valid, key=lambda item: -item["likes"]),
    }
    return (
        "research_douyin",
        payload,
        f"已采集 {len(valid)}/{target} 条合格候选；跳过原因：{skipped or '无'}。",
    )


async def _collect_selling(browser, task: dict, config: Config) -> tuple[str, dict, str]:
    if not config.buyin_url:
        raise Blocked(
            "卖点采集需要百应榜单页地址。请设置 RPA_BUYIN_URL（支持 {productUrl}、{productId} 占位），"
            "或让影刀领取卖点任务。"
        )
    product_url = str(task.get("productUrl") or "")
    product_id = _extract_product_id(product_url)
    url = config.buyin_url.replace("{productUrl}", quote(product_url, safe="")).replace("{productId}", product_id)
    context = await browser.new_context(
        storage_state=config.buyin_state or config.douyin_state or None,
        locale="zh-CN",
        viewport={"width": 1440, "height": 900},
    )
    page = await context.new_page()
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=config.timeout_ms)
        await page.wait_for_timeout(3000)
        for _ in range(max(2, config.scrolls)):
            await page.mouse.wheel(0, 1800)
            await page.wait_for_timeout(800)
        rows = await page.eval_on_selector_all(
            'a[href*="/video/"]',
            "nodes => nodes.map(n => ({href: n.href, text: (n.innerText || '').slice(0, 200)}))",
        )
    finally:
        await context.close()
    unique: dict[str, dict] = {}
    for row in rows:
        match = re.search(r"/video/(\d+)", urlparse(row.get("href") or "").path)
        if not match:
            continue
        unique.setdefault(
            match.group(1),
            {
                "videoId": match.group(1),
                "url": f"https://www.douyin.com/video/{match.group(1)}",
                "creator": (row.get("text") or "").strip()[:80],
            },
        )
    top = list(unique.values())[:10]
    if len(top) < 10:
        raise Blocked(
            f"百应榜单页只解析到 {len(top)} 条视频，不足 Top10。请确认 RPA_BUYIN_URL 指向近30天结算榜，"
            "并已提供百应登录态；否则请让影刀领取。"
        )

    observed = beijing_today()
    product_name = str(task.get("productName") or "")
    scenario = str(task.get("specification") or "")
    detail_context = await browser.new_context(
        storage_state=config.douyin_state or None,
        locale="zh-CN",
        viewport={"width": 1440, "height": 900},
    )
    analyzed: list[dict] = []
    top10: list[dict] = []
    deadline = time.monotonic() + config.job_timeout_seconds
    try:
        detail = await detail_context.new_page()
        for index, item in enumerate(top, start=1):
            if time.monotonic() > deadline:
                top10.extend(
                    {
                        "rank": later,
                        "videoId": source["videoId"],
                        "url": source["url"],
                        "creator": source["creator"],
                        "exclusionReason": "采集超时，未能核验本行",
                    }
                    for later, source in enumerate(top[index - 1 :], start=index)
                )
                break
            matched = bool(product_name and product_name in item["creator"])
            try:
                await detail.goto(item["url"], wait_until="domcontentloaded", timeout=config.timeout_ms)
                await detail.wait_for_timeout(1500)
                info = await detail.evaluate(VIDEO_JS)
                transcript = await _transcript(detail, info)
                duration = float(info.get("duration") or 0)
            except Exception:  # noqa: BLE001
                transcript, duration, info = "", 0.0, {}
            description = _first_text(info.get("videoDesc"), info.get("desc"), info.get("title"))
            matched = matched or bool(
                description and (product_name in description or (scenario and scenario in description))
            )
            row = {
                "rank": index,
                "videoId": item["videoId"],
                "url": item["url"],
                "creator": _first_text(info.get("author"), item["creator"], "未知达人")[:80],
            }
            if matched:
                row["matched"] = True
                row["productId"] = product_id
            else:
                row["exclusionReason"] = "未能核实与本商品同品，不作为卖点来源"
            top10.append(row)
            if matched and transcript and len(analyzed) < 4:
                analyzed.append(
                    {
                        "videoId": item["videoId"],
                        "transcript": transcript,
                        "transcriptEvidenceUrl": item["url"],
                        "durationSeconds": duration or max(1.0, len(transcript) / 4),
                        "reviewNote": "内置 RPA 从页面字幕/可见文案提取，需人工复核",
                    }
                )
    finally:
        await detail_context.close()

    if len(analyzed) < 3:
        raise Blocked(
            f"只拿到 {len(analyzed)} 条同品且有文字稿的视频，无法提炼 1 主 + 2–3 辅卖点。"
            "卖点转写需要登录态可见字幕或人工/ASR；不伪造转写。请让影刀领取或补齐字幕。"
        )
    points, keywords = await _extract_points(analyzed, product_name, observed, config)
    payload = {
        "productUrl": product_url,
        "productId": product_id,
        "category": _category(description_seed=" ".join(
            _first_text(item.get("transcript"))[:200] for item in analyzed
        ), fallback=product_name),
        "observedOn": observed,
        "window": {
            "from": (_parse_day(observed) - timedelta(days=30)).isoformat(),
            "to": (_parse_day(observed) - timedelta(days=1)).isoformat(),
            "days": 30,
            "metric": "settlement_amount",
            "order": "desc",
            "evidenceUrl": url,
        },
        "top10": top10,
        "analyzed": analyzed,
        "points": points,
        "keywords": keywords,
        "transitionNotes": "按主卖点开场、辅助卖点递进，原片位置用于内部结构参考。",
    }
    return "research_buyin", payload, f"已采集 Top10 与 {len(analyzed)} 条转写，卖点由本地模型提炼。"


_TRACK_ALLOWED_DOMAINS = (
    "douyin.com",
    "douyinvod.com",
    "douyincdn.com",
    "douyinpic.com",
    "amemv.com",
    "bytecdn.cn",
    "bytedance.com",
    "ibytedtos.com",
    "zjcdn.com",
)


def _is_safe_track_url(src: str) -> bool:
    try:
        parsed = urlparse(str(src or "").strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not host or parsed.username or parsed.password:
        return False
    return any(host == domain or host.endswith("." + domain) for domain in _TRACK_ALLOWED_DOMAINS)


async def _transcript(page, info: dict) -> str:
    for src in info.get("tracks") or []:
        if not _is_safe_track_url(src):
            continue
        try:
            response = await page.request.get(src, timeout=15000)
            if not response.ok:
                continue
            raw = await response.text()
            lines = [
                line.strip()
                for line in raw.splitlines()
                if line.strip() and "-->" not in line and not line.strip().isdigit() and line.strip() != "WEBVTT"
            ]
            text = "".join(line for line in lines if not line.startswith("NOTE"))
            if text:
                return text
        except Exception:  # noqa: BLE001
            continue
    return ""


def _extract_product_id(product_url: str) -> str:
    match = re.search(r"(?:id|product_id|goods_id)=(\d+)", product_url)
    return match.group(1) if match else "unknown"


def _category(description_seed: str, fallback: str) -> str:
    for name in ("提亮液", "定妆喷雾", "眼膜", "面霜", "面膜", "高光", "遮瑕"):
        if name in description_seed or name in fallback:
            return name
    return fallback[:40] or "美妆护肤"


async def _extract_points(
    analyzed: list[dict], product_name: str, observed: str, config: Config
) -> tuple[list[dict], list[dict]]:
    if not config.ollama_base:
        raise Blocked("本地模型未配置，无法从转写提炼卖点。请设置 RPA_OLLAMA_URL 或 OLLAMA_BASE_URL。")
    videos = [item["videoId"] for item in analyzed]
    prompt = (
        "根据下面的视频转写提炼卖点。只使用转写原文，不编造。\n"
        f"商品：{product_name}\n视频：{videos}\n"
        f"转写：{json.dumps([{'videoId': item['videoId'], 'transcript': item['transcript']} for item in analyzed], ensure_ascii=False)}\n"
        "输出严格 JSON："
        '{"points":[{"id":"p1","kind":"main","name":"主卖点","searchTerm":"搜索词","rationale":"依据",'
        '"quotes":[{"videoId":"","text":"原文逐字片段","startSeconds":0,"endSeconds":3,"visual":"画面","context":"前后承接"}]}],'
        '"keywords":[{"rank":1,"term":"逐字出现的词","count":3,"videos":[""],"category":"功效","quotes":[{"videoId":"","text":"逐字原话"}]}]}。'
        "要求：1 个 main + 2–3 个 support，main 至少来自两条视频；8–30 个高频词，按频次降序，"
        "category 只能是 痛点/功效/成分/场景/人群/价格/感受/信任/品类/其他；每条 analyzed 视频都要参与。"
    )
    body = {
        "model": config.model,
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2},
        "messages": [
            {"role": "system", "content": "你是严格的短视频卖点分析器，只输出 JSON。"},
            {"role": "user", "content": prompt},
        ],
    }
    request = urllib.request.Request(
        f"{config.ollama_base}/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    def _fetch_ollama() -> dict:
        with urllib.request.urlopen(request, timeout=180) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        data = await asyncio.to_thread(_fetch_ollama)
        content = str(((data.get("message") or {}).get("content")) or "").strip()
        draft = json.loads(content[content.find("{") : content.rfind("}") + 1])
    except Exception as error:  # noqa: BLE001
        raise Blocked(f"本地模型提炼卖点失败：{error}") from error
    transcripts = {item["videoId"]: item["transcript"] for item in analyzed}
    points = [item for item in (draft.get("points") if isinstance(draft.get("points"), list) else []) if isinstance(item, dict)]
    keywords = [item for item in (draft.get("keywords") if isinstance(draft.get("keywords"), list) else []) if isinstance(item, dict)]
    if len(points) < 3 or points[0].get("kind") != "main":
        raise Blocked("本地模型没有给出 1 主 + 2–3 辅卖点，请重试或让影刀领取。")
    used: set[str] = set()
    for point in points:
        for quote_item in point.get("quotes") or []:
            if not isinstance(quote_item, dict):
                raise Blocked("模型给出的卖点原话格式不正确，已拒绝写入。")
            text = str(quote_item.get("text") or "")
            video_id = quote_item.get("videoId")
            if video_id not in transcripts or not text or text not in transcripts[video_id]:
                raise Blocked("模型给出的卖点原话没有逐字出现在转写里，已拒绝写入。")
            used.add(video_id)
    if not all(video_id in used for video_id in transcripts):
        raise Blocked("有已分析视频没有参与卖点提炼，已拒绝写入。")
    if len({q.get("videoId") for q in points[0].get("quotes") or [] if isinstance(q, dict)}) < 2:
        raise Blocked("主卖点没有来自两条视频的支撑，已拒绝写入。")
    if not 8 <= len(keywords) <= 30:
        raise Blocked("高频词数量不在 8–30 条，已拒绝写入。")
    return points, keywords
