"""Authorized Douyin detail lookup, anonymous local-browser fallback, and bounded playback downloads."""
import asyncio
import ipaddress
import logging
import re
import socket
from urllib.parse import urljoin, urlsplit

import httpx
import urllib3

from app.core.config import settings
from app.core.errors import ApiError
from app.core.integrations import get_connection

log = logging.getLogger(__name__)
VIDEO_ID = re.compile(r"dy_([0-9]{1,32})")
CDNS = ("douyinvod.com", "douyin.com", "douyincdn.com", "amemv.com", "bytecdn.cn")
MAX_BYTES = 96 * 1024 * 1024


def _download(url, destination):
    for _ in range(4):
        page = urlsplit(url)
        host = page.hostname or ""
        if page.scheme != "https" or page.port not in (None, 443) or page.username or page.password or not any(
            host == domain or host.endswith("." + domain) for domain in CDNS
        ):
            raise ValueError("unapproved media address")
        raw_addresses = {item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        parsed_ips = [ipaddress.ip_address(address) for address in raw_addresses]
        if not parsed_ips or any(not ip.is_global for ip in parsed_ips):
            raise ValueError("nonpublic media address")
        # Prefer IPv4 ahead of IPv6 so IPv4-only hosts/containers don't fail on AAAA-first lexicographic order.
        addresses = [str(ip) for ip in sorted(parsed_ips, key=lambda ip: (ip.version != 4, str(ip)))]
        target = page.path + (("?" + page.query) if page.query else "")
        last_error: Exception | None = None
        redirected = False
        for address in addresses:
            try:
                with urllib3.HTTPSConnectionPool(address, 443, server_hostname=host, assert_hostname=host) as pool:
                    with pool.urlopen("GET", target, headers={
                                          "Host": host, "Accept-Encoding": "identity", "Accept": "*/*",
                                          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                                                        "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0",
                                          "Referer": "https://www.douyin.com/"},
                                      redirect=False, retries=False, preload_content=False,
                                      timeout=urllib3.Timeout(connect=5, read=8)) as response:
                        if response.status in (301, 302, 303, 307, 308):
                            url = urljoin(url, response.headers["Location"])
                            redirected = True
                            break
                        if response.status != 200 or int(response.headers.get("Content-Length", 0)) > MAX_BYTES:
                            raise ValueError("media unavailable")
                        with destination.open("wb") as file:
                            length = 0
                            for chunk in response.stream(128 * 1024, decode_content=False):
                                length += len(chunk)
                                if length > MAX_BYTES:
                                    raise ValueError("media too large")
                                file.write(chunk)
                        with destination.open("rb") as file:
                            if file.read(12)[4:8] != b"ftyp":
                                raise ValueError("not MP4 media")
                        return
            except (OSError, urllib3.exceptions.HTTPError) as exc:
                last_error = exc
                continue
        if redirected:
            continue
        if last_error is not None:
            raise last_error
    raise ValueError("media redirects exceeded")


def save_video(urls, destination):
    for url in urls:
        try:
            _download(url,destination)
            return
        except (OSError, ValueError, KeyError, urllib3.exceptions.HTTPError):
            continue
    raise ApiError(422, "抖音未提供可读取的原视频，请重试或补充授权来源。")


def _detail_urls(item):
    video = item.get("video") or {}
    entries = [video.get(key) for key in ("play_addr_h264","play_addr","download_addr")]
    entries.extend(rate.get("play_addr") for rate in (video.get("bit_rate") or [])[:8] if isinstance(rate,dict))
    groups = [entry.get("url_list") or [] for entry in entries if isinstance(entry,dict)]
    return list(dict.fromkeys(url for group in groups for url in group if isinstance(url,str) and url.startswith("https://")))[:18]


def _is_media_url(url):
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    return ("/video/tos/" in parts.path and "mime_type=video_mp4" in parts.query
            and any(host == domain or host.endswith("." + domain) for domain in CDNS))


def local_media_urls(video_id):
    """Read a public work's own media URL in a fresh anonymous local browser.

    The paid detail source can be out of credit. Douyin still serves the video
    to a normal anonymous browser, so this reads the media request that the
    official page itself makes. It uses no saved profile or login cookies.
    """
    match = VIDEO_ID.fullmatch(video_id)
    if not match:
        return []
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return []
    found = []
    try:
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(channel="msedge", headless=True, args=["--mute-audio"])
            except Exception:  # noqa: BLE001 - fall back to bundled Chromium on Linux/Docker
                browser = playwright.chromium.launch(headless=True, args=["--mute-audio"])
            try:
                context = browser.new_context(locale="zh-CN")
                page = context.new_page()

                def collect(request):
                    url = request.url
                    if _is_media_url(url) and url not in found:
                        found.append(url)

                page.on("request", collect)
                page.goto("https://www.douyin.com/video/" + match[1],
                          wait_until="domcontentloaded", timeout=30000)
                for _ in range(40):
                    if found:
                        break
                    page.wait_for_timeout(500)
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001 - anonymous fallback is best-effort
        log.warning("Anonymous browser media fallback failed for %s: %s", video_id, exc)
        return []
    return found[:6]


async def video_urls(video_id):
    match = VIDEO_ID.fullmatch(video_id)
    if not match:
        raise ApiError(422,"需要一条可核实的抖音作品链接。")
    connection = await get_connection("tikhub")
    if connection is None:
        connection = {"enabled": True, "apiKey": settings.tikhub_api_key.strip(),
                      "baseUrl": settings.tikhub_base_url.strip() or "https://api.tikhub.io"}
    if not connection["enabled"]:
        raise ApiError(503,"请先在接口设置中启用抖音数据源。")
    failure = None
    if not connection.get("apiKey"):
        failure = ApiError(503,"请先在接口设置中启用抖音数据源。")
    else:
        try:
            async with httpx.AsyncClient(timeout=20,trust_env=False,follow_redirects=False) as client:
                response = await client.get(connection["baseUrl"].rstrip("/") + "/api/v1/douyin/app/v3/fetch_one_video_v2",
                    params={"aweme_id":match[1]},headers={"Authorization":"Bearer "+connection["apiKey"]})
                if response.status_code == 402:
                    failure = ApiError(503,"抖音数据源余额不足，且本机匿名浏览器未能读取该视频；请稍后重试。")
                else:
                    response.raise_for_status()
                    data = response.json().get("data")
                    item = data.get("aweme_detail") if isinstance(data, dict) else None
                    if not isinstance(item,dict) or str(item.get("aweme_id")) != match[1]:
                        failure = ApiError(422,"返回的抖音详情与当期作品编号不符。")
                    else:
                        urls = _detail_urls(item)
                        if urls:
                            return urls
                        failure = ApiError(422,"抖音未返回可读取的原视频，且本机匿名浏览器未能读取该视频。")
        except (ValueError,httpx.HTTPError):
            failure = ApiError(502,"抖音作品详情暂时读取失败，且本机匿名浏览器未能读取该视频。")
    # The paid detail source can be out of balance or unavailable. Read the
    # public work's own media URL from a fresh anonymous local browser instead
    # of stopping the analysis stage.
    local = await asyncio.to_thread(local_media_urls, video_id)
    if local:
        return local
    raise failure
