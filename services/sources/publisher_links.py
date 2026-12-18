"""Recognize retailer product destinations quoted in a publisher's own description."""

import re
from urllib.parse import parse_qs, urlsplit


def product_key(url):
    try:
        page = urlsplit(url)
        if page.scheme != "https" or page.username or page.password or page.port not in (None,443):
            return None
        host = (page.hostname or "").lower()
        query = parse_qs(page.query,max_num_fields=128)
        if host == "haohuo.jinritemai.com" and page.path in {"/ecommerce/trade/detail/index.html","/views/product/item2"}:
            key, platform = "id","douyin"
        elif host in {"item.taobao.com","detail.tmall.com","detail.m.tmall.com"} and page.path in {"/item.htm","/item.htm/"}:
            key, platform = "id","taobao"
        elif host in {"mobile.yangkeduo.com","mobile.pinduoduo.com"} and page.path == "/goods.html":
            key, platform = "goods_id","pinduoduo"
        elif host in {"item.jd.com","item.m.jd.com"}:
            found = re.fullmatch(r"/(?:product/)?([0-9]{1,32})\.html",page.path)
            return ("jd",found[1]) if found else None
        elif re.fullmatch(r"(?:www\.)?amazon\.(?:com|cn|co\.uk|co\.jp|de|fr|ca)",host):
            found = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})(?:/|$)",page.path)
            return ("amazon",found[1]) if found else None
        else:
            return None
        values = query.get(key,[])
        return (platform,values[0]) if len(values)==1 and re.fullmatch(r"[0-9]{1,32}",values[0]) else None
    except (TypeError,ValueError):
        return None


def declared_links(description, task):
    requested = {product_key(v) for v in (task.get("productUrl"),task.get("resolvedUrl")) if v}
    cards = {}
    for url in re.findall(r'https://[^\s<>"，。！？、（）【】]+',description):
        url = url.rstrip(").,;]")
        key = product_key(url)
        if key and len(url)<=2083 and key not in cards:
            cards[key] = {"url":url,"productId":key[1],"title":"","source":"publisher_link","matched":key in requested}
    return list(cards.values())[:100]
