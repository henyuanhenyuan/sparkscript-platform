"""Canonical product address when the source link cannot be resolved by a provider."""
import re


def product_url(task: dict) -> str:
    """Prefer an explicitly confirmed SKU over a still-unresolved source link."""
    task = task or {}
    manual = str(task.get("manualSku") or "").strip()
    if re.fullmatch(r"[0-9]{1,32}", manual):
        return "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + manual
    return str(task.get("resolvedProductUrl") or task.get("productUrl") or "")


def product_urls(task: dict) -> list[str]:
    """All accepted identities: explicit SKU first, then provider-resolved and source links."""
    task = task or {}
    values = [product_url(task), task.get("resolvedProductUrl"), task.get("productUrl")]
    return list(dict.fromkeys(str(value) for value in values if value))
