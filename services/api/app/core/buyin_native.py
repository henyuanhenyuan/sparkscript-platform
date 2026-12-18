"""Read the explicitly selected existing Buyin window through Windows accessibility."""
import base64
from datetime import date
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import parse_qs, urlsplit

from app.core import buyin_setup_store as store, buyin_official_rows
from app.core.errors import ApiError

SCRIPT = store.ROOT / "services/sources/buyin_native.ps1"


def invoke(action, window=None, *, sku=None, promotion_id=None, name=None):
    selected_script = SCRIPT.with_name("buyin_work_links.ps1") if action == "work-links" else SCRIPT
    if os.name != "nt" or not selected_script.is_file():
        raise ApiError(409, "当前主机无法连接现有百应窗口。")
    payload = {"action": action}
    if action == "work-links":
        payload["bridgeFile"] = str(SCRIPT)
    if window:
        payload.update(handle=window["handle"], pid=window["pid"])
    if sku:
        payload["sku"] = sku
    if promotion_id:
        payload["promotionId"] = promotion_id
    if name:
        payload["name"] = name
    encoded = base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")
    path = str(selected_script).replace("'", "''")
    command = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
               "& ([scriptblock]::Create([IO.File]::ReadAllText('" + path + "',[Text.Encoding]::UTF8))) -Payload '" + encoded + "'")
    arguments = [str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"),
                 "-NoProfile", "-NonInteractive", "-EncodedCommand", base64.b64encode(command.encode("utf-16-le")).decode("ascii")]
    try:
        result = subprocess.run(arguments, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=140 if action == "work-links" else
                                        100 if action == "find-product" else
                                        50 if action == "capture" else
                                        35 if action == "find" else 20,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        if len(result.stdout) > 2_000_000:
            raise ValueError("Oversized native result")
        response = json.loads(result.stdout.decode("utf-8-sig"))
        if not isinstance(response, dict):
            raise ValueError("Invalid native result")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise ApiError(503, "暂时无法读取现有百应窗口，请保留原窗口并稍后重试。") from exc
    if response.get("ok") is not True:
        raise ApiError(409, str(response.get("error") or "请切回已登录的原百应窗口后再核对。")[:500],
                       {"nativeCode": response.get("code"), "nativeLine": response.get("line"),
                        "nativeExceptionType": response.get("exceptionType"),
                        **({"nativePhase":response.get("phase"),"nativeRow":response.get("row")} if action == "work-links" else {})})
    return response


def find_existing():
    window = invoke("find").get("window")
    if window is None:
        return None
    validate_window(window)
    # Login state is verified by the attached worker. Returning an official
    # Buyin window here lets the worker inspect it instead of refusing to connect.
    return window


def find_product(window, sku, name=None):
    """Search the attached window's official selection square for this exact SKU."""
    if not isinstance(sku, str) or not re.fullmatch(r"[0-9]{1,32}", sku):
        raise ApiError(409, "商品编号应为纯数字，无法在百应选品广场查找。")
    result = invoke("find-product", window, sku=sku, name=(name or "")[:200])
    identifier = result.get("promotionId")
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9]{1,32}", identifier):
        raise ApiError(409, "百应选品广场没有返回本商品的推广编号，请稍后重试。")
    next_window = result.get("window")
    if next_window:
        validate_window(next_window)
    return {"promotionId": identifier, "window": next_window}


def promotion_from_url(value):
    """Return the promotion id only from an official product-decision URL."""
    try:
        parts = urlsplit(value)
        if (parts.scheme != "https" or parts.hostname != "buyin.jinritemai.com"
                or parts.port not in (None, 443) or parts.username or parts.password
                or parts.path != "/dashboard/merch-picking-library/merch-promoting"):
            return None
        ids = parse_qs(parts.query).get("id", [])
    except (TypeError, ValueError):
        return None
    return ids[0] if len(ids) == 1 and re.fullmatch(r"[0-9]{1,32}", ids[0]) else None


def promotion_from_window(window):
    """Read the promotion the user has already opened in the attached window."""
    result = invoke("inspect", window)
    return promotion_from_url((result.get("window") or {}).get("url"))


def validate_window(window):
    try:
        url = urlsplit(window["url"])
        valid = (type(window["handle"]) is int and window["handle"] > 0 and type(window["pid"]) is int
                 and window["pid"] > 0 and url.scheme == "https" and url.hostname == "buyin.jinritemai.com"
                 and url.port in (None, 443) and not url.username and not url.password)
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ApiError(409, "原窗口地址或身份已改变，请重新连接当前百应窗口。")


def snapshot(report, sku, promotion_id):
    from app.core.buyin_product_entry import promotion_page
    if (not isinstance(report, dict) or report.get("productId") != sku or report.get("promotionId") != promotion_id
            or report.get("reportUrl") != promotion_page(promotion_id)):
        raise ApiError(409, "原窗口中的商品与本任务不一致，请切换至本商品榜单。")
    cooked = {**report, "mode": "snapshot", "evidenceType": "official_report_rows"}
    product = "https://haohuo.jinritemai.com/ecommerce/trade/detail/index.html?id=" + sku
    try:
        rows = []
        for item in report["rows"]:
            original = {key:item[key] for key in ("settlementRank","description","title","author","publishedAt",
                        "sourcePublishedDate","settlementAmountText","salesVolumeText","url","sourceUrl") if key in item}
            row = {**original, "platform": "抖音", "productUrl": product, "commerce": True,
                   "rankingMetric": "settlement", "settlementSortEvidence": "descending_column",
                   "periodLabel": report["periodLabel"], "observedOn": report["observedOn"]}
            row["publishedAt"] = date.fromisoformat(row["publishedAt"].replace("/", "-")).isoformat()
            rows.append(row)
        cooked["rows"] = rows
        buyin_official_rows.read_capture(cooked, sku)
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(409, "原窗口榜单尚未满足同商品、近30天、降序前十及完整原文的核对条件。") from exc
    return cooked
