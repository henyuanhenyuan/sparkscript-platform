"""Corroborate search-engine leads using the publisher's video metadata."""
import re
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import parse_qs, urlsplit
from publisher_links import declared_links


def product_link_in(text, requested):
    # Match the whole link, including its product identifier; a prefix can identify a different SKU.
    links = re.findall(r'https?://[^\s<>"，。！？、（）【】]+', text)
    wanted = douyin_sku(requested)
    for link in links:
        clean = link.rstrip(").,;")
        if clean == requested or (wanted and douyin_sku(clean) == wanted):
            return True
    return False


def douyin_sku(url):
    try:
        page = urlsplit(url)
        if (page.scheme != "https" or page.netloc.lower() != "haohuo.jinritemai.com"
                or page.path not in ("/ecommerce/trade/detail/index.html", "/views/product/item2")):
            return None
        values = parse_qs(page.query, max_num_fields=128).get("id", [])
        if len(values) == 1 and re.fullmatch(r"[0-9]{1,32}", values[0]):
            return values[0]
    except ValueError:
        return None


def video_format(info, allow_model=False):
    description = info.get("description") or ""
    width, height, duration = (info.get(key) or 0 for key in ("width", "height", "duration"))
    labels = set(info.get("tags") or []) | set(re.findall(r"#([\w]+)", description))
    if 0 < width < height and 0 < duration <= 15:
        style = "竖屏极短视频"
    elif "真人口播" in labels:
        style = "真人口播"
    elif labels & {"电子音", "AI配音"} and min(height, width) > 0 and width != height:
        style = "竖屏电子音" if width < height else "横屏电子音"
    else:
        if not allow_model or not os.getenv("MEDIA_MODEL_NAME"):
            return None
        from media_classifier import classify_media
        progressive = next((f for f in reversed(info.get("formats") or [])
                            if isinstance(f, dict) and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")
                            and f.get("protocol") == "https" and f.get("url")), {})
        style = classify_media(progressive.get("url") or "", width=width, height=height, duration=duration)
    return style


def verified(info, hit, task):
    description = info.get("description") or ""
    candidates = [url for url in (task.get("productUrl"), task.get("resolvedUrl")) if url]
    matched_url = next((url for url in candidates if product_link_in(description, url)), None)
    if not matched_url:
        return None
    likes = info.get("like_count")
    if type(likes) is not int or likes < 0:
        return None
    try:
        date = datetime.strptime(info["upload_date"], "%Y%m%d").date().isoformat()
    except (KeyError, TypeError, ValueError):
        return None
    style = video_format(info, allow_model=True)
    if not style:
        return None
    return {**hit, "platform": info.get("extractor_key") or urlsplit(hit["url"]).hostname,
            "sourceUrl": hit["url"], "productUrl": task.get("productUrl") or matched_url, "commerce": True,
            "description": description, "title": info.get("title") or hit.get("title") or "",
            "format": style, "likes": likes, "publishedAt": date}


def _read_hit(hit, task):
    from yt_dlp import YoutubeDL
    from yt_dlp.utils import DownloadError

    options = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True,
               "socket_timeout": 3, "retries": 0, "extractor_retries": 0, "cachedir": False,
               "allowed_extractors": ["default", "-generic"]}
    try:
        with YoutubeDL(options) as client:
            info = client.extract_info(hit["url"], download=False)
            if not isinstance(info, dict) or not info or info.get("_type") in {"playlist","multi_video"}:
                return None
            description=info.get("description") or ""
            cards=declared_links(description,task) if not (urlsplit(hit["url"]).hostname or "").endswith("douyin.com") else []
            if not task.get("benchmarkSearch"):
                direct=verified(info,hit,task)
                if direct:
                    return {**direct,"productCards":cards,"cardChecked":bool(cards)}
            row={**hit,"sourceUrl":hit["url"],"title":info.get("title") or hit.get("title") or "",
                 "description":description,"productCards":cards,"cardChecked":bool(cards),
                 "mediaVerified":bool(info.get("duration") or info.get("formats"))}
            if cards:
                best_card = next((c for c in cards if c.get("matched")), cards[0])
                row.update(commerce=True,productUrl=best_card["url"],productEvidenceUrl=hit["url"])
            style = video_format(info, allow_model=False)
            if style:
                row["format"] = style
            if type(info.get("like_count")) is int and info["like_count"]>=0:
                row["likes"]=info["like_count"]
                row["interactionEvidenceUrl"]=hit["url"]
            followers = info.get("channel_follower_count")
            if type(followers) is int and followers >= 0:
                row["followerCount"]=followers
            if info.get("upload_date"):
                try:
                    row["publishedAt"]=datetime.strptime(info["upload_date"],"%Y%m%d").date().isoformat()
                except (TypeError,ValueError):
                    pass
            if not task.get("benchmarkSearch"):
                row["_leadOnly"]=True
            return row
    except (DownloadError, ValueError, TypeError, KeyError, AttributeError, OSError):
        return None


def read_metadata(task, on_row=None):
    hits = [h for h in (task.get("hits") or []) if isinstance(h, dict) and isinstance(h.get("url"), str)]
    verified_rows = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        checks = [pool.submit(_read_hit, hit, task) for hit in hits]
        for check in as_completed(checks):
            try:
                row = check.result()
            except Exception:
                continue
            if row:
                verified_rows[row["url"]] = row
                if on_row is not None:
                    on_row(row)
    return {"rows": [verified_rows[h["url"]] for h in hits if h["url"] in verified_rows]}
