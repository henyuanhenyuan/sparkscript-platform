"""TikHub 抖音采集客户端（可选后端）。

配置 TIKHUB_API_KEY 或 ~/.config/tikhub/credentials.json 的 api_key 后，
内置 RPA 优先用 TikHub 接口采集：近一个月搜索 → 按点赞 → 单视频详情核验商品卡。
接口失败、额度不足或采不到时回退浏览器采集。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path

BASE = (os.environ.get("TIKHUB_BASE_URL") or "https://api.tikhub.io").rstrip("/")
TIMEOUT = float(os.environ.get("TIKHUB_TIMEOUT_SECONDS") or "45")
FOLLOWERS_MAX = int(os.environ.get("TIKHUB_FOLLOWERS_MAX") or "100000")
SEARCH_DAYS = 30


def _load_token() -> str:
    token = (os.environ.get("TIKHUB_API_KEY") or "").strip()
    if token:
        return token
    candidates = [
        os.environ.get("TIKHUB_CREDENTIALS"),
        str(Path.home() / ".config" / "tikhub" / "credentials.json"),
    ]
    for candidate in candidates:
        if not candidate:
            continue
        try:
            data = json.loads(Path(candidate).expanduser().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        value = str((data or {}).get("api_key") or "").strip()
        if value:
            return value
    return ""


TOKEN = _load_token()


class Blocked(Exception):
    pass


def enabled() -> bool:
    return bool(TOKEN)


def _call(path: str, params: dict | None = None, body: dict | None = None) -> dict:
    if not TOKEN:
        raise Blocked("未配置 TIKHUB_API_KEY")
    url = BASE + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method="POST" if body is not None else "GET",
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Origin": BASE,
            "Referer": BASE + "/",
            "Sec-Fetch-Dest": "empty",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-Site": "same-site",
        },
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return json.loads(response.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", "replace")[:300]
            if error.code in (403, 429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise Blocked(f"TikHub 接口 {error.code}：{detail}") from error
        except Exception as error:  # noqa: BLE001 - surface quota/network failures to the caller
            if attempt < 2:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise Blocked(f"TikHub 请求失败：{error}") from error
    raise Blocked("TikHub 请求重试仍未成功")


def search_items(keyword: str) -> list[dict]:
    """按近一个月搜索视频；返回带 itemId/title/likes/fans/createTime 的条目。"""
    payload = _call(
        "/api/v1/douyin/search/fetch_video_search_v3",
        body={"query": keyword, "date_type": SEARCH_DAYS, "label_type": 0, "duration_type": 0},
    )
    data = payload.get("data")
    items = data.get("data") if isinstance(data, dict) else None
    items = items if isinstance(items, list) else []
    return [
        item
        for item in items
        if isinstance(item, dict) and str(item.get("itemId") or "").strip().isdigit()
    ]


def video_detail(video_id: str) -> dict | None:
    payload = _call(
        "/api/v1/douyin/app/v3/fetch_one_video_v2", params={"aweme_id": video_id}
    )
    data = payload.get("data")
    detail = data.get("aweme_detail") if isinstance(data, dict) else None
    return detail if isinstance(detail, dict) else None


def shop_from_detail(detail: dict | None) -> tuple[str, str, bool]:
    """返回 (商品标题, 商品ID, 是否核实到商品卡)。"""
    if not isinstance(detail, dict):
        return "", "", False
    anchor = detail.get("anchor_info")
    extra = anchor.get("extra") if isinstance(anchor, dict) else None
    if isinstance(extra, str):
        try:
            extra = json.loads(extra)
        except json.JSONDecodeError:
            extra = None
    if isinstance(extra, list):
        extra = next((item for item in extra if isinstance(item, dict)), None)
    if not isinstance(extra, dict):
        extra = {}
    title = str(extra.get("title") or "").strip()
    product_id = str(extra.get("product_id") or "").strip()
    has_shop = bool(product_id or extra.get("promotion_id"))
    return title, product_id, has_shop


def _number(value) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip().replace(",", "")
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(万|w|W|亿)?", text)
    if not match:
        return None
    number = float(match.group(1))
    unit = match.group(2)
    if unit in ("万", "w", "W"):
        number *= 10_000
    elif unit == "亿":
        number *= 100_000_000
    return int(number)


def to_number(value) -> int | None:
    return _number(value)


def _month_before(day: date) -> date:
    year, month = day.year, day.month - 1
    if month == 0:
        year, month = year - 1, 12
    while True:
        try:
            return date(year, month, day.day)
        except ValueError:
            day = day.replace(day=day.day - 1)


def _published(item: dict) -> date | None:
    raw = str(item.get("createTime") or "").strip()
    try:
        return datetime.strptime(raw[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def basic_reason(item: dict, observed: date, product: str) -> str:
    """不调用详情的范围过滤；返回空串表示可以进入详情核验。"""
    published = _published(item)
    if not published or published < _month_before(observed) or published > observed:
        return "超出近1个月窗口"
    followers = _number(item.get("fans"))
    if not followers:
        return "粉丝数未知"
    if followers > FOLLOWERS_MAX:
        return "粉丝超过10万"
    title = str(item.get("title") or "")
    creator = str(item.get("nickname") or "")
    haystack = f"{title} {creator}"
    if any(
        word in haystack
        for word in ("直播回放", "直播切片", "信息流广告", "游戏", "电视剧", "电竞")
    ):
        return "直播、广告或无关素材"
    # 商品名过短时（如只写了类目）不做排除，避免把所有同类候选都误杀。
    if product and len(product) >= 4 and product in haystack:
        return "含目标商品或品牌"
    return ""


def normalize(
    item: dict,
    query: str,
    observed: date,
    product: str,
    detail: dict | None,
) -> tuple[dict | None, str]:
    reason = basic_reason(item, observed, product)
    if reason:
        return None, reason
    shop_title, product_id, has_shop = shop_from_detail(detail)
    if not has_shop:
        return None, "未核实同视频商品卡"
    video_id = str(item.get("itemId") or "").strip()
    published = _published(item)
    followers = _number(item.get("fans")) or 0
    likes = _number(item.get("likes")) or 0
    description = str(item.get("title") or "").strip()
    creator = str(item.get("nickname") or "").strip() or "未知达人"
    segments = [part.strip() for part in re.split(r"[。！？!?；;\n]+", description) if part.strip()][:10]
    cart_url = (
        f"https://haohuo.jinritemai.com/views/product/item2?id={product_id}"
        if product_id
        else ""
    )
    return (
        {
            "videoId": video_id,
            "url": f"https://www.douyin.com/video/{video_id}",
            "title": (description or creator)[:200],
            "creator": creator[:80],
            "query": query,
            "likes": int(likes),
            "publishedOn": published.isoformat() if published else observed.isoformat(),
            "followers": int(followers),
            "contentType": "ugc",
            "shoppingCart": True,
            "cartUrl": cart_url,
            "shoppingLabel": "购物｜" + (shop_title or "商品卡"),
            "shoppingEvidenceUrl": (
                "https://www.douyin.com/search/"
                + urllib.parse.quote(query)
                + f"?modal_id={video_id}"
            ),
            "metricsEvidenceUrl": f"https://www.douyin.com/video/{video_id}",
            "openingText": description[:200],
            "visual": "TikHub 搜索与视频详情（含商品卡）",
            "reason": f"在「{query}」按点赞搜索；粉丝 {followers}，用于参考开头与卖点结构。",
            "role": "hook",
            "duplicateNote": "",
            "structure": (
                [{"label": part[:40], "keep": True, "reason": ""} for part in segments]
                or [{"label": "整段口播", "keep": True, "reason": ""}]
            ),
        },
        "",
    )
