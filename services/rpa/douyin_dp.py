"""DrissionPage 驱动的抖音采集引擎。

使用本机 Edge 和独立 profile（默认 var/dp-douyin），先在可见窗口扫码登录一次，
之后内置 RPA 用同一 profile 无头采集。这样复用真实浏览器与登录态，不伪造签名。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlparse

ROOT = Path(__file__).resolve().parents[2]
PROFILE = Path(os.environ.get("RPA_DP_PROFILE") or ROOT / "var" / "dp-douyin")
COOKIE_FILE = Path(os.environ.get("RPA_DP_COOKIES") or ROOT / "var" / "dp-douyin-cookies.json")
EDGE = os.environ.get("RPA_EDGE_PATH") or r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PORT = int(os.environ.get("RPA_DP_PORT") or 9334)
FOLLOWERS_MAX = 100_000
# DrissionPage 复用同一浏览器实例；多任务并发时串行执行搜索，避免互相抢标签页。
_SEARCH_LOCK = threading.Lock()


class Blocked(Exception):
    pass


def _options(headless: bool, port: int = PORT):
    from DrissionPage import ChromiumOptions

    options = ChromiumOptions()
    options.set_browser_path(EDGE)
    options.set_user_data_path(str(PROFILE))
    options.set_local_port(port)
    options.headless(headless)
    options.set_argument("--no-first-run")
    options.set_argument("--disable-blink-features=AutomationControlled")
    options.set_argument("--lang=zh-CN")
    return options


def _save_cookies(page) -> None:
    try:
        cookies = page.cookies(all_domains=True)
    except TypeError:
        cookies = page.cookies()
    except Exception:  # noqa: BLE001
        return
    try:
        import tempfile

        COOKIE_FILE.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(cookies, ensure_ascii=False).encode("utf-8")
        fd, tmp_name = tempfile.mkstemp(dir=COOKIE_FILE.parent, prefix=".dp-cookies-", suffix=".tmp")
        try:
            if os.name != "nt":
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
            os.replace(tmp_name, COOKIE_FILE)
        except OSError:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    except OSError:
        pass


def _load_cookies(page) -> None:
    if not COOKIE_FILE.exists():
        return
    try:
        cookies = json.loads(COOKIE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(cookies, list) or not cookies:
        return
    try:
        page.set.cookies(cookies)
    except Exception:  # noqa: BLE001 - expired/invalid cookies are ignored
        pass


CDP_ADDR = (os.environ.get("RPA_CDP_ADDR") or "").strip()


def connect_or_launch(headless: bool = True):
    """Attach to the user's persistent browser when RPA_CDP_ADDR is set."""
    from DrissionPage import ChromiumPage

    if CDP_ADDR:
        try:
            return ChromiumPage(CDP_ADDR), False
        except Exception:  # noqa: BLE001 - configured debug port not running; launch our own Edge
            pass
    page = ChromiumPage(_options(headless))
    _load_cookies(page)
    return page, True


def open_page(headless: bool = True):
    page, _ = connect_or_launch(headless)
    return page


def _wait_results(page, progress, timeout: int = 420) -> list:
    """Wait for search results, asking the user to clear a captcha if needed."""
    deadline = time.time() + timeout
    last_notice = 0.0
    while True:
        elements = page.eles('css:a[href*="/video/"]')
        if elements:
            return elements
        title = page.title or ""
        if ("验证" in title or "安全" in title) and progress and time.time() - last_notice > 5:
            progress("抖音要求验证：请在浏览器窗口完成验证或登录，完成后会自动继续。", {"percent": 0})
            last_notice = time.time()
        if time.time() >= deadline:
            return []
        page.scroll.to_bottom()
        page.wait(3)


def _cookie_names(page) -> set[str]:
    try:
        cookies = page.cookies()
    except Exception:  # noqa: BLE001
        return set()
    return {str(item.get("name")) for item in cookies if isinstance(item, dict)}


def logged_in(page) -> bool:
    return bool({"sessionid", "sid_guard"} & _cookie_names(page))


def login(timeout_seconds: int = 300) -> bool:
    from DrissionPage import ChromiumPage

    PROFILE.mkdir(parents=True, exist_ok=True)
    page = ChromiumPage(_options(False))
    try:
        page.get("https://www.douyin.com/", timeout=45)
        page.wait.doc_loaded(timeout=30)
        page.wait(2)
        deadline = time.time() + timeout_seconds
        while time.time() < deadline:
            if logged_in(page):
                page.wait(2)
                _save_cookies(page)
                return True
            time.sleep(2)
        return False
    finally:
        page.quit()


def _today() -> date:
    return (datetime.now(timezone.utc) + timedelta(hours=8)).date()


def _parse_day(text: str) -> date | None:
    text = (text or "").strip()
    for pattern in (r"(\d{4})-(\d{1,2})-(\d{1,2})", r"(\d{4})年(\d{1,2})月(\d{1,2})日"):
        match = re.search(pattern, text)
        if match:
            try:
                return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            except ValueError:
                return None
    match = re.search(r"(\d{1,2})-(\d{1,2})", text)
    if match:
        today = _today()
        month, day = int(match.group(1)), int(match.group(2))
        try:
            parsed = date(today.year, month, day)
            if parsed > today:
                parsed = date(today.year - 1, month, day)
            return parsed
        except ValueError:
            return None
    return None


def _count(text) -> int | None:
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return int(text)
    value = str(text).strip().replace(",", "").replace(" ", "")
    match = re.search(r"([\d.]+)\s*([万wW亿]?)", value)
    if not match:
        return None
    try:
        number = float(match.group(1))
    except ValueError:
        return None
    unit = match.group(2)
    if unit in ("万", "w", "W"):
        number *= 10_000
    elif unit == "亿":
        number *= 100_000_000
    return int(number)


def _text(element) -> str:
    try:
        return str(element.text or "").strip() if element else ""
    except Exception:  # noqa: BLE001
        return ""


def _attr(element, name: str) -> str:
    try:
        return str(element.attr(name) or "").strip() if element else ""
    except Exception:  # noqa: BLE001
        return ""


def _json_value(html: str, key: str):
    match = re.search(rf'"{re.escape(key)}"\s*:\s*("(?:(?:\\.)|[^"\\])*"|\d+)', html)
    if not match:
        return None
    raw = match.group(1)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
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


def search(
    query: str,
    limit: int = 10,
    progress=None,
    product: str | None = None,
    time_budget: float | None = None,
    headless: bool = True,
) -> dict:
    with _SEARCH_LOCK:
        return _search(query, limit, progress, product, time_budget, headless)


def _search(
    query: str,
    limit: int = 10,
    progress=None,
    product: str | None = None,
    time_budget: float | None = None,
    headless: bool = True,
) -> dict:
    """搜索抖音并按点赞返回合格候选（近1个月、粉丝≤10万、挂小黄车）。"""
    today = _today()
    floor = _month_before(today)
    deadline = time.monotonic() + float(time_budget or 600)
    search_url = "https://www.douyin.com/search/" + quote(query) + "?type=video"
    page, owned = connect_or_launch(headless=headless)
    results: list[dict] = []
    skipped: dict[str, int] = {}
    try:
        page.get(search_url, timeout=60)
        page.wait.doc_loaded(timeout=30)
        page.wait(2)
        if not logged_in(page):
            raise Blocked("抖音未登录：请先运行 services/rpa/login_douyin_dp.py 扫码登录一次。")
        elements = _wait_results(page, progress)
        if not elements:
            raise Blocked(
                "抖音搜索页没有解析到视频链接：通常是验证码未完成、登录态失效或页面结构变化。"
                "请在打开的浏览器里完成验证/登录后重试，或提供 RPA_DOUYIN_STATE。"
            )
        links = []
        seen: set[str] = set()
        for element in elements:
            href = _attr(element, "href")
            match = re.search(r"/video/(\d+)", urlparse(href).path)
            if not match or match.group(1) in seen:
                continue
            seen.add(match.group(1))
            links.append({"videoId": match.group(1), "url": f"https://www.douyin.com/video/{match.group(1)}"})
        if progress:
            progress(f"搜索「{query}」拿到 {len(links)} 条视频，开始核对。", {"found": len(links), "target": limit})
        if not links:
            raise Blocked(
                "抖音搜索页没有解析到视频链接：请确认已登录（services/rpa/login_douyin_dp.py）、"
                "没有被验证码拦截，或稍后重试。"
            )
        for index, item in enumerate(links[: max(limit * 4, 20)], start=1):
            if time.monotonic() > deadline:
                skipped["采集超时"] = skipped.get("采集超时", 0) + 1
                break
            page.get(item["url"], timeout=60)
            page.wait.doc_loaded(timeout=30)
            page.wait(2)
            html = page.html or ""
            body_text = _text(page.ele("tag:body"))
            author = _text(page.ele('css:[data-e2e="video-author-name"]', timeout=2))
            likes_text = _text(page.ele('css:[data-e2e="video-player-digg"]', timeout=1))
            followers_text = _text(page.ele('css:[data-e2e="follower-count"]', timeout=2))
            publish_text = _text(page.ele('css:[data-e2e="publish-time"]', timeout=2))
            desc = _text(page.ele('css:[data-e2e="video-desc"]', timeout=2))
            cart = _attr(page.ele('css:a[href*="haohuo.jinritemai.com"]', timeout=1), "href")
            followers = _count(followers_text) or _count(_json_value(html, "follower_count"))
            if not followers:
                match = re.search(r"粉丝\s*([\d.]+[万亿]?)\s*获赞", body_text)
                followers = _count(match.group(1)) if match else None
            likes = _count(likes_text) or _count(_json_value(html, "digg_count")) or 0
            created = _json_value(html, "create_time")
            published = _parse_day(publish_text)
            if not published:
                match = re.search(r"发布时间[：:]\s*(20\d{2}-\d{2}-\d{2})", body_text)
                published = _parse_day(match.group(1)) if match else None
            if not published and isinstance(created, (int, float)) and created > 0:
                published = (datetime.fromtimestamp(created, timezone.utc) + timedelta(hours=8)).date()
            description = desc or _text(page.ele("css:meta[name=description]")) or ""
            if not author:
                author = str(_json_value(html, "nickname") or "未知达人")
            haystack = f"{description} {author}"
            if any(word in haystack for word in ("直播回放", "直播切片", "信息流广告", "游戏", "电视剧", "电竞")):
                skipped["直播、广告或无关素材"] = skipped.get("直播、广告或无关素材", 0) + 1
                continue
            if product and len(product) >= 4 and product in haystack:
                skipped["含目标商品或品牌"] = skipped.get("含目标商品或品牌", 0) + 1
                continue
            if not followers:
                skipped["粉丝数未知"] = skipped.get("粉丝数未知", 0) + 1
                continue
            if followers > FOLLOWERS_MAX:
                skipped["粉丝超过10万"] = skipped.get("粉丝超过10万", 0) + 1
                continue
            if not published or published < floor or published > today:
                skipped["超出近1个月窗口"] = skipped.get("超出近1个月窗口", 0) + 1
                continue
            # 与源采集范围一致：必须打开同一视频的商品卡弹层，核实「购物｜…」挂车证据。
            modal_url = f"https://www.douyin.com/search/{quote(query)}?modal_id={item['videoId']}"
            page.get(modal_url, timeout=60)
            page.wait.doc_loaded(timeout=30)
            page.wait(2)
            shop = page.ele("css:.xgplayer-shop-anchor", timeout=3)
            shopping_label = (_text(shop).split("\n")[0] if shop else "").strip()
            if not re.match(r"^购物\s*[|｜]", shopping_label):
                skipped["未核实同视频商品卡"] = skipped.get("未核实同视频商品卡", 0) + 1
                continue
            likes = _count(_text(page.ele('css:[data-e2e="video-player-digg"]', timeout=2))) or likes
            cart = cart or _attr(page.ele('css:a[href*="haohuo.jinritemai.com"]', timeout=1), "href")
            segments = [part.strip() for part in re.split(r"[。！？!?；;\n]+", description) if part.strip()][:10]
            results.append(
                {
                    "videoId": item["videoId"],
                    "url": item["url"],
                    "title": (description or author)[:200],
                    "creator": author[:80],
                    "query": query,
                    "likes": int(likes),
                    "publishedOn": published.isoformat(),
                    "followers": int(followers),
                    "contentType": "ugc",
                    "shoppingCart": True,
                    "cartUrl": cart,
                    "shoppingLabel": shopping_label,
                    "shoppingEvidenceUrl": modal_url,
                    "metricsEvidenceUrl": item["url"],
                    "openingText": description[:200],
                    "visual": "抖音视频页首帧与文案（DrissionPage 记录）",
                    "reason": f"在「{query}」搜索结果中按点赞筛选；粉丝 {followers}，用于参考开头与卖点结构。",
                    "role": "hook" if len(results) < max(5, limit // 2) else "selling",
                    "duplicateNote": "",
                    "structure": (
                        [{"label": part[:40], "keep": True, "reason": ""} for part in segments]
                        or [{"label": "整段口播", "keep": True, "reason": ""}]
                    ),
                }
            )
            if progress:
                progress(
                    f"已核对 {index} 条，合格 {len(results)}/{limit} 条。",
                    {
                        "found": len(links),
                        "visited": index,
                        "valid": len(results),
                        "target": limit,
                        "percent": min(95, round(len(results) / max(limit, 1) * 95)),
                    },
                )
            if len(results) >= limit:
                break
        if not results:
            reasons = "、".join(f"{key}{value}条" for key, value in skipped.items()) or "无可用样本"
            raise Blocked(f"已核对视频，但没有一条同时满足近1个月、粉丝≤10万、有挂车证据：{reasons}。")
        return {
            "observedOn": today.isoformat(),
            "platform": "douyin_web",
            "sort": "likes_desc",
            "searches": [
                {"query": query, "searchUrl": search_url, "evidenceUrl": search_url, "observedOn": today.isoformat()}
            ],
            "results": sorted(results, key=lambda item: -item["likes"]),
            "skipped": skipped,
        }
    finally:
        if owned:
            page.quit()
