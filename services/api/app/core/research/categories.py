"""Recognize declared sibling forms of a commerce category."""
import re
import unicodedata

FAMILIES = {
    "腮红": ("腮红", "液体腮红", "双头腮红", "腮红液", "液态腮红", "腮红棒", "粉状腮红", "腮红膏"),
    "眉笔": ("眉笔", "双头眉笔", "水眉笔"),
}
ACCESSORY = re.compile(r"腮红刷|粉扑|配件|替芯|收纳盒|适用于|兼容")


def category_family(category):
    value=unicodedata.normalize("NFKC", category or "").strip()
    for name,terms in FAMILIES.items():
        if name in value and not ACCESSORY.search(value):
            return name,terms
    return "",()


def category_terms(category):
    return category_family(category)[1][:5]


def related_category(category, product_title):
    family,_=category_family(category)
    title=unicodedata.normalize("NFKC", product_title or "")
    return family if family and family in title and not ACCESSORY.search(title) else ""


INFER_TERMS = (
    ("彩妆", ("唇油", "唇膜", "唇膏", "润唇", "口红", "唇釉", "高光", "水光", "妆前",
              "粉底", "眉笔", "眼影", "腮红", "遮瑕", "彩妆", "美妆", "化妆品")),
    ("护肤", ("面膜", "精华", "水乳", "面霜", "洁面", "防晒", "卸妆", "护肤", "补水", "保湿")),
    ("个护", ("洗发", "护发", "沐浴", "身体乳", "个护")),
)


def infer_category(product_name):
    """Fill a missing search category from a product name with an explicit form."""
    text = unicodedata.normalize("NFKC", product_name or "")
    for group, terms in INFER_TERMS:
        if any(term in text for term in terms):
            return group
    return ""
