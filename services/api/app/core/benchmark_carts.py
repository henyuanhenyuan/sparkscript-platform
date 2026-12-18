"""Verify product anchors for this period's chosen benchmark videos using the trusted detail bridge."""
import re
from urllib.parse import urlsplit

from pydantic import ValidationError

from app.core.research import sources as research_sources
from app.core.errors import ApiError
from app.core.research.categories import category_family, related_category
from app.core.research.evidence import ProductCard, match_cards, product_key, video_key


def _product_link(card):
    url = card.get("url") or ""
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or parts.username or parts.password:
            return ""
        if not (parts.hostname == "haohuo.jinritemai.com" and parts.path in {
            "/ecommerce/trade/detail/index.html", "/views/product/item2",
        } or re.search(r"/(?:product|item)/(?:detail/)?[0-9]+(?:/|$)", parts.path)):
            return ""
        key = product_key(url)
        return key if key.startswith("douyin-product:") else ""
    except ValueError:
        return ""


def selection_status(task, row):
    """A checkbox or a textual check note cannot substitute for a product link."""
    if row.get("selfReference"):
        # This is the product's own official board video, not another creator's
        # cart. It has no separate shopping link to verify and must not block
        # benchmark review or script generation.
        return "self"
    cards = [card for card in row.get("productCards") or []
             if card.get("source", "authorized_report") in {"video_anchor", "authorized_report", "platform_card", "product_card"}
             and _product_link(card)]
    if not cards:
        return "missing"
    from app.core.research.product_identity import product_urls
    targets = {product_key(url) for url in product_urls(task)}
    if any(_product_link(card) in targets for card in cards):
        return "same"
    category = task.get("category") or ""
    if category_family(category)[0]:
        if any(related_category(category, card.get("title")) for card in cards):
            return "related"
        if all((card.get("title") or "").strip() for card in cards):
            return "different"
    return "check"


def require_selection_link(task, row):
    status = selection_status(task, row)
    if status == "missing":
        raise ApiError(409, f"「{row['title']}」缺少可核对的抖音商品链接，请补录该视频实际挂车的商品详情。")
    if status == "different":
        raise ApiError(409, f"「{row['title']}」的挂车商品未匹配当前大类，请核对所附商品或选用其他对标。")


def pending(task):
    videos=[]
    for row in task.get("benchmarks",[]):
        if row.get("selfReference"):
            continue
        cards=row.get("productCards") or []
        if not row.get("url") or row.get("anchorLookupComplete") or row.get("cartCheckedAt") or row.get("cardChecked") and not cards:
            continue
        if any(c.get("source")=="video_anchor" for c in cards):
            continue
        key=video_key(row["url"])
        if re.fullmatch(r"dy_[0-9]{1,32}",key) and row.get("id")==key:
            videos.append(row)
    return sorted(videos,key=lambda row: row.get("cartAttemptAt") or "")


def merge_cards(existing, additions):
    # Keep distinct promotions and distinguish a manually documented link from platform evidence.
    output=list(existing or [])
    for card in additions:
        exact=next((i for i,old in enumerate(output) if old["url"]==card["url"]
                    and old.get("source")==card["source"] and old.get("promotionId")==card.get("promotionId")),None)
        if exact is None:
            output.append(card)
        else:
            output[exact]={**output[exact],**{k:v for k,v in card.items() if v is not None and v != ""}}
    return output


def anchor(raw):
    try:
        card=ProductCard.model_validate(raw).model_dump(mode="json",exclude_none=True)
    except ValidationError:
        return None
    sku=card["productId"]
    if (card["source"]!="video_anchor" or not re.fullmatch(r"[0-9]{1,32}",sku)
            or card["url"]!=f"https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id={sku}"):
        return None
    return card


async def collect(task,emit,timestamp):
    eligible=pending(task)[:min(task["candidateCount"],40)]
    if not eligible:
        raise ApiError(409,"本期没有仍需补查小黄车的抖音作品。")
    if not research_sources.trusted_service(research_sources.settings.research_source_url.strip().rstrip("/")):
        raise ApiError(503,"请先配置受信的抖音作品详情采集服务，再补查本期小黄车。")
    wanted={row["id"]:row for row in eligible}
    leads=[{k:row[k] for k in ("url","title","platform")} for row in eligible]
    lookup={**task,"discoveryPool":[],"sourceReports":{"discovery":{"leads":leads}}}
    await emit("source.request",{"source":"benchmark_carts","total":len(eligible)})
    report=await research_sources.collect(lookup,"carts")
    at=timestamp()
    attempted={"dy_"+i for i in report.get("cardAttemptedIds",[])} & wanted.keys()
    for key in attempted:
        wanted[key]["cartAttemptAt"]=at
    checked=set()
    attached=set()
    warnings=list(report.get("warnings") or [])
    for record in [*report.get("rows",[]),*report.get("leads",[])]:
        url=record.get("url")
        if not isinstance(url,str) or urlsplit(url).scheme not in ("http","https"):
            continue
        key=video_key(url)
        if key not in attempted or record.get("cardChecked") is not True:
            continue
        raw=record.get("productCards") or []
        cards=[c for item in raw if (c:=anchor(item)) is not None]
        if len(cards)!=len(raw):
            warnings.append("部分商品卡缺少与商品编号相符的官方链接，已保留为待核。")
        if raw and not cards:
            continue
        row=wanted[key]
        row.update(cardChecked=True,cartCheckedAt=at)
        if cards:
            match_cards(task,{"productCards":cards})
            attached.add(key)
            row["productCards"]=merge_cards(row.get("productCards"),cards)
        else:
            row["anchorLookupComplete"] = True
        checked.add(key)
    receipt={"collectedAt":at,"requested":len(eligible),"attempted":len(attempted),"checked":len(checked),
             "withCards":len(attached),"remaining":len(pending(task)),"warnings":list(dict.fromkeys(warnings))}
    task["sourceReports"].setdefault("benchmarks",{})["cartLookup"]=receipt
    await emit("source.verified",{"count":len(checked),"cards":len(attached),"remaining":receipt["remaining"]})


def manual_cards(rows):
    """An operator's source report is evidence of a submitted link, never a trusted platform lookup."""
    for row in rows:
        row.pop("cardChecked",None)
        if isinstance(row.get("productCards"),list):
            for card in row["productCards"]:
                if isinstance(card,dict):
                    card["source"]="authorized_report"


def attach_manual(task,report,actor,at):
    rows=report["rows"]
    source=report["sourceUrl"]
    if len(rows)!=1 or not isinstance(rows[0].get("url"),str) or video_key(rows[0]["url"])!=video_key(source):
        raise ApiError(400,"补商品链接时请在来源页和视频链接填写同一条本期候选作品。")
    row=next((v for v in task["benchmarks"] if v["id"]==video_key(source)),None)
    if row is None:
        raise ApiError(409,"这条作品已不在本期候选中。")
    items=rows[0].get("productCards")
    if not isinstance(items,list) or not 1<=len(items)<=20:
        raise ApiError(400,"每次可为这件作品补充 1 至 20 条商品详情链接。")
    cards=[]
    for item in items:
        try:
            card=ProductCard.model_validate({"url":item["url"],"title":item.get("title","")}).model_dump(mode="json",exclude_none=True)
            if not _product_link(card):
                raise ValueError
        except (KeyError,TypeError,AttributeError,ValidationError,ValueError):
            raise ApiError(400,"请打开该视频的商品卡，复制带商品编号的抖音商品详情地址。")
        card.update(source="authorized_report",sourceUrl=source,submittedBy=actor,submittedAt=at)
        cards.append(card)
    match_cards(task,{"productCards":cards})
    existing=row.get("productCards") or []
    additions=[c for c in cards if not any(c["url"]==old["url"] for old in existing)]
    if not additions:
        return False
    if row.get("cardChecked") and not existing:
        row["anchorLookupComplete"]=True
    row["productCards"]=merge_cards(existing,additions)
    return True