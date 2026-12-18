"""Replace only untouched benchmark slots, after a source has returned a real linked alternative."""
import re
from urllib.parse import urlsplit

from app.core import benchmark_carts
from app.core.research import sources as research_sources
from app.core.errors import ApiError
from app.core.research.evidence import (benchmark_publication_window, ingest, on_domain, product_key,
                                       publication_day, rejected_benchmark_ids, video_key)


def replaceable(task):
    source=task.get("sourceReports",{}).get("benchmarks",{})
    collected={i for search in source.get("searches",[]) for i in search.get("candidateIds",[])}
    chosen=set(task.get("acceptedIds",[])) | {r["benchmarkId"] for r in task.get("scriptResults",[]) if r.get("benchmarkId")}
    fields=("manualImport","benchmarkCheck","selectionReviewedAt","openingText","closingText","quotesAt","quotesBy",
            "transcriptBy","transcriptAt","standardScriptId")
    last=task.get("lastImport") or {}
    unknown_manual=last.get("stage")=="benchmarks" and last.get("method")=="import"
    return [row for row in task.get("benchmarks",[]) if row["id"] not in chosen and not row.get("productCards")
            and not any(row.get(k) for k in fields)
            and (row.get("sourceCollectedAt") or not unknown_manual and row["id"] in collected)]


def criteria(task, slots, publication_window=None):
    source=task.get("sourceReports",{}).get("benchmarks",{})
    seen=rejected_benchmark_ids(task) | {r["id"] for r in task.get("benchmarks",[])}
    seen.update(k for receipt in source.get("searches",[]) for k in receipt.get("candidateIds",[]))
    for event in source.get("linkedReplacementHistory",[]):
        seen.update(k for pair in event.get("pairs",[]) for k in (pair["oldId"],pair["newId"]))
    observed={}
    recent=[]
    window = publication_window or benchmark_publication_window()
    discovery=task.get("sourceReports",{}).get("discovery",{})
    for video in [*task.get("discoveryPool",[]),*discovery.get("leads",[])]:
        key=video_key(video["url"])
        if (re.fullmatch(r"dy_[0-9]{1,32}",key) and key not in seen and
                any(benchmark_carts.anchor(c) for c in video.get("productCards",[]))):
            observed[key[3:]]=True
            try:
                day=publication_day(video.get("publishedAt"))
            except (TypeError,ValueError):
                continue
            if window["start"] <= day <= window["end"]:
                recent.append(video)
    return {"requestedSlots":len(slots),"excludedVideoIds":sorted(seen),"cartVideoIds":list(observed)[:40],
            "cartSearchTerms":search_hints(task,recent)}


def search_hints(task,videos):
    words=[]
    for weight,phrase in [(4,task.get("category") or ""),*[(3 if i==0 else 2,p.get("label","")) for i,p in enumerate(task.get("points",[])[:3])]]:
        words.extend((weight,w) for w in re.split(r"[\s，。；、,;:：]+",phrase) if w)
        # Publisher wording often uses short forms such as 腮红/腮红液 and 高光/高光全齐.
        for token in re.findall(r"[\u3400-\u9fff]{3,}",phrase):
            words.extend((weight/2, token[i:i+2]) for i in range(len(token)-1)
                         if not any(ch in "的了在和与及有是" for ch in token[i:i+2]))
    def search_key(value):
        return "".join((value or "").casefold().split())

    report = task.get("sourceReports", {}).get("benchmarks", {})
    completed = {search_key(row.get("searchQuery") or row.get("query"))
                 for row in report.get("searches", [])
                 if row.get("status", "completed") == "completed" and row.get("candidates") is not None}
    # Reuse the literal tags on linked works when full-caption searches stop returning new carts.
    receipt=report.get("linkedReplacement") or {}
    tags={}
    if receipt.get("replaced") == 0:
        for video in [*videos,*task.get("benchmarks",[])]:
            if not any(benchmark_carts.anchor(card) for card in video.get("productCards",[])):
                continue
            for tag in re.findall(r"#([\w\-]{2,32})",video.get("description") or video.get("title") or ""):
                score=sum(weight for weight,word in words if word in tag)
                if score and search_key(tag) not in completed:
                    tags[tag]=max(score,tags.get(tag,0))
    fragments=re.compile(r"https?://\S+|#[^\s#，。！？；、,;!?]+|【[^】]*(?:双11|双十一|双12|双十二|618|促销|满减|活动|年货节)[^】]*】|"
                         r"(?:双11|双十一|双12|双十二|618|年货节)(?:活动|大促|狂欢)?|[\r\n，。！？；,;!?|]+",re.I)
    choices=[]
    for video in videos:
        title=(video.get("title") or "").strip()
        best=None
        for content in (title,video.get("description") or ""):
            for part in fragments.split(content):
                part=part.strip(" \t#：:…")
                if len(part)<4 or re.fullmatch(r"(?:抖音)?(?:作品|视频|证据)?[\s\d_-]+",part):
                    continue
                hits=[(weight,word) for weight,word in words if word in part]
                if not hits:
                    continue
                center=part.index(max(hits)[1])
                start=max(0,min(len(part)-32,center-8))
                text=part[start:start+32].strip()
                score=sum(weight for weight,word in hits if word in text)
                if search_key(text) not in completed and (best is None or score > best[0]):
                    best=(score,text)
        if best:
            choices.append((*best,"".join(title.casefold().split()),video_key(video["url"])))
    terms = []
    used = set(completed)
    for tag in sorted(tags, key=lambda tag: -tags[tag]):
        normalized = search_key(tag)
        if normalized in used:
            continue
        terms.append(tag)
        used.add(normalized)
        if len(terms) == 4:
            break
    titles=set()
    works=set()
    for _,text,title,key in sorted(choices,key=lambda item:-item[0]):
        normalized=search_key(text)
        if normalized in used or title and title in titles or key in works:
            continue
        terms.append(text)
        used.add(normalized)
        titles.add(title)
        works.add(key)
        if len(terms)==6:
            break
    return terms


def verified_cards(row):
    if not row.get("publishedAt") or not row.get("similarityEvidence") or not isinstance(row.get("url"),str):
        return []
    dy=on_domain(row["url"],"douyin.com") or on_domain(row["url"],"iesdouyin.com")
    cards=[]
    tokens={v.rstrip(").,;") for v in re.findall(r'https?://[^\s<>"，。！？、）【】]+',row.get("description") or "")}
    for card in row.get("productCards",[]):
        if not isinstance(card,dict):
            continue
        if dy:
            if row.get("cardChecked") is True and (checked:=benchmark_carts.anchor(card)):
                cards.append(checked)
        elif card.get("source")=="publisher_link" and isinstance((url:=card.get("url")),str) and url in tokens:
            dest=urlsplit(url)
            if dest.scheme=="https" and not dest.username and not dest.password and not product_key(url).startswith(("https:","http:")):
                cards.append(card)
    return cards


async def replace(task,emit,timestamp):
    slots=replaceable(task)
    if not slots:
        raise ApiError(409,"本期没有可由带商品链接的作品替换的未编辑候选。")
    window = benchmark_publication_window()
    options=criteria(task,slots,window)
    await emit("source.request",{"source":"benchmark_linked","total":len(slots), "benchmarkPublicationWindow": window})
    report=await research_sources.collect({**task,"linkedBenchmarkRequest":options, "benchmarkPublicationWindow":window},"benchmarks")
    report["benchmarkPublicationWindow"] = window
    from app.core.research.product_identity import product_urls
    products={product_key(url) for url in product_urls(task)}
    if (report.get("query")!=task["query"] or not report.get("sourceUrl") or product_key(report["sourceUrl"]) not in products
            or report.get("productUrl") and product_key(report["productUrl"]) not in products):
        raise ApiError(502,"补位回执与任务的原始商品或本次品类卖点检索词不符。")
    searches=[s for s in report.get("searches",[]) if s.get("status","completed")!="failed" and s.get("candidates") is not None]
    if not searches:
        raise ApiError(503,"本次未取得真实执行的对标搜索回执，已保留原名单。")
    observed={(video_key(url),s.get("searchQuery") or s["query"]) for s in searches
              for url in s.get("candidateUrls",[]) if s["candidates"]>0}
    rows=[]
    excluded=set(options["excludedVideoIds"])
    for row in report["rows"]:
        cards=verified_cards(row)
        if cards and video_key(row["url"]) not in excluded and (video_key(row["url"]),row.get("searchQuery")) in observed:
            rows.append({**row,"productCards":cards})
    scratch={**task,"benchmarks":[],"acceptedIds":[],"removedIds":list(excluded),"rejectedBenchmarks":[],
             "batchPresented":False,"candidateCount":len(slots)}
    if rows:
        ingest(scratch,"benchmarks",{**report,"rows":rows},benchmark_window=window)
    at=timestamp()
    additions=scratch["benchmarks"]
    by_id={}
    pairs=[]
    for old,new in zip(slots,additions):
        new["sourceCollectedAt"]=at
        by_id[old["id"]]=new
        pairs.append({"oldId":old["id"],"oldUrl":old["url"],"newId":new["id"],"newUrl":new["url"]})
    task["benchmarks"]=[by_id.get(row["id"],row) for row in task["benchmarks"]]
    saved=task["sourceReports"].setdefault("benchmarks",{})
    from app.core.research.operations import search_history
    saved["searches"]=search_history(task,report,at)
    saved["benchmarkPublicationWindow"] = window
    info={"collectedAt":at,"requested":len(slots),"replaced":len(pairs),"remaining":len(slots)-len(pairs),
          "pairs":pairs,"warnings":list(report.get("warnings") or [])}
    if not pairs:
        info["warnings"].append("本次未取得新的、可核验商品链接的对标，已保留所有原候选。")
    elif info["remaining"]:
        info["warnings"].append(f"本次替换 {len(pairs)} 条，其余原候选继续保留。")
    saved["linkedReplacement"]=info
    if pairs:
        saved.setdefault("linkedReplacementHistory",[]).append({"collectedAt":at,"pairs":pairs})
    await emit("source.verified",{"count":len(pairs),"remaining":info["remaining"]})