"""Standalone metasearch backend for installations without a SearXNG service."""
import re
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlencode, urlsplit, parse_qs

from ddgs import DDGS
import jieba.posseg as posseg


def publisher_video(url):
    if not isinstance(url,str) or len(url)>2083 or re.search(r"[\s\x00-\x1f\x7f]", url):
        return False
    try:
        page=urlsplit(url)
        host=(page.hostname or "").lower()
        if page.scheme!="https" or page.username or page.password or page.port not in (None,443):
            return False
        def at(domain):
            return host==domain or host.endswith("."+domain)
        if at("douyin.com"):
            return bool(re.fullmatch(r"/video/[0-9]{1,32}/?",page.path))
        if at("bilibili.com"):
            return bool(re.fullmatch(r"/video/(?:BV[0-9A-Za-z]+|av[0-9]+)/?",page.path))
        if at("kuaishou.com"):
            return bool(re.fullmatch(r"/short-video/[\w-]+/?",page.path))
        if at("xiaohongshu.com"):
            return bool(re.fullmatch(r"/(?:explore|discovery/item)/[\w-]+/?",page.path))
        if at("youtube.com"):
            return bool(re.fullmatch(r"/shorts/[\w-]+/?",page.path) or (page.path=="/watch" and
                        re.fullmatch(r"[\w-]+",parse_qs(page.query,max_num_fields=128).get("v",[""])[0])))
        return host=="youtu.be" and bool(re.fullmatch(r"/[\w-]+/?",page.path))
    except ValueError:
        return False


def product_terms(title):
    words = [(w, flag) for w, flag in posseg.cut(title) if re.search(r"[\w\u3400-\u9fff]", w)]
    if not words:
        return title
    first = words[0][0]
    for i, (word, flag) in enumerate(words[1:], start=1):
        if flag == "n" and len(word) >= 2:
            if i+1 < len(words) and words[i+1][1] == "ng":
                word += words[i+1][0]
            return first + " " + word
    return title


def _lookup(method, term, backend, limit):
    client = DDGS(timeout=7)
    if method == "videos":
        rows = client.videos(term, region="cn-zh", backend=backend or "auto", max_results=limit) or []
        return [(r.get("content"), r.get("title"), r.get("description") or "") for r in rows if isinstance(r, dict)]
    rows = client.text(term, region="cn-zh", backend=backend, max_results=limit) or []
    return [(r.get("href"), r.get("title"), r.get("body") or "") for r in rows if isinstance(r, dict)]


def search(task, on_hit=None, on_warning=None, on_search=None, on_success=None):
    title = str(task.get("searchName") or task.get("productName") or "").strip()
    query = product_terms(title) if title else str(task.get("resolvedUrl") or task.get("productUrl") or "").strip()
    providers = [("text", query + " site:douyin.com/video", "bing", "Bing 抖音视频搜索"),
                 ("text", query + " 带货视频", "bing", "Bing 跨平台搜索"),
                 ("videos", title or query, None, "公开视频搜索")]
    limit=16
    if task.get("benchmarkSearch"):
        goal=str(task.get("query") or "").strip()
        if not goal:
            return {"hits": [], "warnings": []}
        full=(query+" "+goal).strip()
        providers=[("text", term+" site:"+site, "bing", label) for term,site,label in [
            (goal,"bilibili.com/video", "Bing 哔哩哔哩品类卖点搜索"), (full,"douyin.com/video", "Bing 抖音商品搜索"),
            (goal,"kuaishou.com/short-video","Bing 快手品类卖点搜索"), (goal,"youtube.com/watch","Bing YouTube 品类卖点搜索"),
            (goal,"xiaohongshu.com","Bing 小红书品类卖点搜索"),(full,"bilibili.com/video","Bing 哔哩哔哩商品搜索")]]
        providers += [("videos",full,"bing","Bing 视频搜索"),("text",goal+" 带货视频","bing","Bing 品类卖点搜索")]
        limit=min(100,max(8,int(task.get("requestedSlots") or task.get("candidateCount") or 10)*2))
    elif not query:
        return {"hits": [], "warnings": []}
    hits, warnings = {}, []
    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        futures = {pool.submit(_lookup,kind,term,engine,limit):(name,kind,term,engine)
                   for kind,term,engine,name in providers}
        for future in as_completed(futures):
            name,kind,term,engine=futures[future]
            page = "https://www.bing.com/videos/search?" if kind=="videos" else "https://www.bing.com/search?"
            search_url = page + urlencode({"q":term}) if engine=="bing" else None
            receipt = {"query":task.get("query"),"searchQuery":term,"searchUrl":search_url,
                       "observedOn":datetime.now(timezone(timedelta(hours=8))).date().isoformat()}
            try:
                matches = future.result()
            except Exception:
                warning = name + "未取得结果，请稍后重试或检查搜索服务。"
                warnings.append(warning)
                if on_warning:
                    on_warning(warning)
                if on_search and task.get("benchmarkSearch") and search_url:
                    on_search({**receipt,"status":"failed","candidates":None})
                continue
            if on_success:
                on_success()
            if on_search and task.get("benchmarkSearch") and search_url:
                urls=list(dict.fromkeys(url for url,_,_ in matches if publisher_video(url)))[:200]
                on_search({**receipt,"status":"completed","candidates":len(urls),"candidateUrls":urls})
            for url, title, snippet in matches:
                if publisher_video(url) and url not in hits:
                    hit = {"url": url, "title": str(title or ""), "searchQuery":term, "searchSnippet":str(snippet)[:800],
                           "searchProvider":name}
                    if search_url:
                        hit["searchUrl"]=search_url
                    hits[url] = hit
                    if on_hit:
                        on_hit(hit)
    return {"hits": list(hits.values()), "warnings": warnings}
