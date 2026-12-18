"""Recover a promotion only from the submitted video's own matching commerce anchor."""
import asyncio
import json
import re
from urllib.parse import urljoin, urlsplit

import httpx

OFFICIAL_HOSTS = {"v.douyin.com", "douyin.com", "www.douyin.com", "iesdouyin.com", "www.iesdouyin.com"}


def promotion_from_video(detail, video_id, sku):
    if not isinstance(detail, dict) or str(detail.get("aweme_id", "")) != video_id:
        return None
    promotions = set()

    def attached(value, depth=0):
        if depth > 6:
            return
        if isinstance(value, str):
            if len(value) > 262144:
                return
            try:
                value = json.loads(value)
            except ValueError:
                return
        if isinstance(value, list):
            for item in value[:100]:
                attached(item, depth + 1)
        elif isinstance(value, dict):
            if str(value.get("aweme_id", video_id)) != video_id:
                return
            product, promotion = str(value.get("product_id", "")), str(value.get("promotion_id", ""))
            if product == sku and re.fullmatch(r"[0-9]{1,32}", promotion):
                promotions.add(promotion)
            for key in ("product", "products", "product_info", "product_list", "goods_list", "items"):
                if key in value:
                    attached(value[key], depth + 1)

    anchor = detail.get("anchor_info")
    if isinstance(anchor, dict):
        attached(anchor.get("extra"))
    common = detail.get("common_anchor")
    if isinstance(common, dict) and str(common.get("aweme_id", video_id)) == video_id:
        entries = [common.get("basic_info")]
        scenes = common.get("anchor_scene_info_list")
        if isinstance(scenes, list):
            entries.extend(scenes[:100])
        for entry in entries:
            if isinstance(entry, dict) and str(entry.get("aweme_id", video_id)) == video_id:
                attached(entry.get("extra"))
    return next(iter(promotions)) if len(promotions) == 1 else None


def _official(url):
    try:
        parts = urlsplit(url)
        return (parts.scheme == "https" and parts.hostname in OFFICIAL_HOSTS
                and parts.port in (None, 443) and not parts.username and not parts.password)
    except (ValueError, TypeError):
        return False


async def _video_id(client, url):
    for _ in range(5):
        if not _official(url):
            return None
        match = re.fullmatch(r"/(?:share/)?video/([0-9]{1,32})/?", urlsplit(url).path)
        if match:
            return match[1]
        if urlsplit(url).hostname != "v.douyin.com":
            return None
        async with client.stream("GET", url, headers={"User-Agent": "Mozilla/5.0"}) as response:
            if not response.is_redirect or not response.headers.get("Location"):
                return None
            url = urljoin(url, response.headers["Location"])
    return None


async def resolve(product_url, sku, connection):
    if not connection or not connection.get("enabled") or not connection.get("apiKey"):
        return None
    if not isinstance(sku, str) or not re.fullmatch(r"[0-9]{1,32}", sku):
        return None
    try:
        async with asyncio.timeout(20), httpx.AsyncClient(timeout=httpx.Timeout(12, connect=5),
                                                         trust_env=False, follow_redirects=False) as client:
            video_id = await _video_id(client, product_url)
            if not video_id:
                return None
            async with client.stream("GET", connection["baseUrl"].rstrip("/") + "/api/v1/douyin/app/v3/fetch_one_video_v2",
                                     params={"aweme_id": video_id},
                                     headers={"Authorization": "Bearer " + connection["apiKey"]}) as response:
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 2_000_000:
                        return None
            payload = json.loads(body)
            data = payload.get("data") if isinstance(payload, dict) else None
            return promotion_from_video(data.get("aweme_detail") if isinstance(data, dict) else None, video_id, sku)
    except (httpx.HTTPError, ValueError, TimeoutError):
        # An unavailable original anchor does not prevent manual official selection.
        return None
