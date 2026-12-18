"""Match search results against the named product, selling point, and category."""

import re
import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import jieba
from web_search import product_terms

NOISE = {"视频","带货","推荐","好用","分享","商品","同款","日常","直播","测评","产品","种草","款式","真的","大家"}
TRACKING = {"share_token","share_app_id","share_author_id","share_iid","enter_from","from","timestamp"}


def video_key(url):
    # Shared wire identity with the research API for already presented or removed candidates.
    parts = urlsplit(url)
    host_tail = (parts.hostname or "").lower().split(".")[-2:]
    if host_tail in (["douyin", "com"], ["iesdouyin", "com"]):
        found = re.search(r"/(?:video|share/video)/(\d+)(?:/|$)", parts.path)
        if found:
            return "dy_" + found[1]
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if key == "modal_id" and re.fullmatch(r"[0-9]{1,32}", value):
                return "dy_" + value
    query = sorted((k,v) for k,v in parse_qsl(parts.query,keep_blank_values=True) if k not in TRACKING and not k.startswith("utm_"))
    canonical = urlunsplit((parts.scheme.lower(),parts.netloc.lower(),parts.path.rstrip("/"),urlencode(query),""))
    return "v_" + hashlib.sha256(canonical.encode()).hexdigest()[:32]


def words(text):
    tokens=[s.strip().lower() for s in jieba.cut(text or "")]
    return list(dict.fromkeys(s for s in tokens if 2<=len(s)<=40 and not s.isdigit() and s not in NOISE and re.search(r"\w",s)))


def rank(task):
    category=task.get("category") or ""
    name=task.get("searchName") or task.get("productName") or ""
    product=product_terms(name).lower().split() if name else []
    cate=words(category)
    query=task.get("query") or ""
    selling=words(query.removesuffix(category).strip() if category else query)
    excluded=set(task.get("excludedVideoIds") or [])
    ranked=[]
    ignored=[]
    for row in task.get("hits") or []:
        if not isinstance(row, dict):
            continue
        url = row.get("url")
        if not isinstance(url, str) or not url.strip():
            continue
        try:
            identity = video_key(url)
        except ValueError:
            continue
        if identity in excluded:
            ignored.append(url)
            continue
        title = row.get("title") if isinstance(row.get("title"), str) else ""
        desc = row.get("description") if isinstance(row.get("description"), str) else ""
        snippet = row.get("searchSnippet") if isinstance(row.get("searchSnippet"), str) else ""
        fields=[("作品标题", title),("发布者原文", desc[:16000]),
                ("搜索摘录", snippet[:800])]
        content=" ".join(v for _,v in fields).lower()
        brand=product[0] if product else ""
        actual_product=[p for p in product if len(p)>=2 and p in content and p not in NOISE]
        actual_category=[p for p in cate if p in content]
        actual_sell=[p for p in selling if p in content]
        full_name=bool(name and len(name)>=3 and name.lower() in content)
        if not (full_name or len(set(actual_product))>=2
                or (actual_category and (actual_sell or brand in actual_product))
                or (not category and len(set(actual_sell))>=2)
                or (set(actual_product)-{brand} and actual_sell)):
            continue
        terms=list(dict.fromkeys([*actual_product,*actual_category,*actual_sell]))[:8] or [name]
        evidence = []
        for source, value in fields:
            found = [term for term in terms if term.lower() in value.lower()]
            if found:
                evidence.append(source+"含「"+"、".join(found)+"」")
        if evidence:
            ranked.append({"url":row["url"],"id":identity,"evidence":"；".join(evidence)[:600],
                           "score":len(set(actual_product))+2*len(actual_sell)+len(actual_category)+int(full_name)})
    return {"ranked":sorted(ranked,key=lambda row:-row["score"]), "ignored":ignored}