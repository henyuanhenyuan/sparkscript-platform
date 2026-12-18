"""GMV import units and source dates, preserving what is explicit in the report."""

import math
import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import parse_qsl, urlsplit

from app.core.errors import ApiError

GMV_HEADER = re.compile(r"(?:本品|短视频|视频)?(?:成交金额|支付金额|gmv)(?:[(/]?(亿?元|万元|分)\)?)?")
MONEY = re.compile(r"[¥￥]?\s*(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*(亿元|亿|万元|万|元|分)?")
UNITS = {"元":Decimal(1),"万元":Decimal(10000),"亿元":Decimal(100000000),"分":Decimal(".01")}


class PartialReportMismatch(ApiError):
    def __init__(self, message):
        super().__init__(409, message)


def metric_header(label):
    return GMV_HEADER.fullmatch(re.sub(r"\s+","",unicodedata.normalize("NFKC",label).lower()))


def format_numeric(value):
    if isinstance(value, bool):
        raise ValueError("数值格式无效")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("数值格式无效")
        text = format(Decimal(str(value)), "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError("数值格式无效")
        text = format(value, "f")
        return text.rstrip("0").rstrip(".") if "." in text else text
    return str(value) if value is not None else ""


def amount(value, header_unit=None):
    raw = unicodedata.normalize("NFKC", format_numeric(value)).strip()
    match = MONEY.fullmatch(raw)
    if not match:
        raise ValueError("成交金额需要准确数值，不接受区间、公式或隐藏金额")
    cell_unit = {"万":"万元","亿":"亿元"}.get(match[3],match[3])
    if cell_unit and header_unit and cell_unit!=header_unit:
        raise ValueError("成交金额的列单位与单元格单位冲突")
    number = match[1].replace(",","")+(match[2] or "")
    if len(number)>24:
        raise ValueError("成交金额超出范围")
    stated = cell_unit or header_unit or ("元" if raw.startswith(("¥","￥")) else None)
    value = Decimal(number)*UNITS[stated or "元"]
    if value>=10**15 or value*100!=(value*100).to_integral_value():
        raise ValueError("成交金额须在支持范围内且可精确到分")
    return format(value.quantize(Decimal(".01")),"f"),stated


def report_date(value):
    if isinstance(value,datetime):
        return value.date().isoformat()
    if isinstance(value,date):
        return value.isoformat()
    raw = unicodedata.normalize("NFKC", str(value) if value is not None else "").strip()
    match = re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ T]\d{1,2}:\d{2}(?::\d{2})?)?", raw)
    if match:
        try:
            return date(int(match[1]), int(match[2]), int(match[3])).isoformat()
        except ValueError as exc:
            raise ValueError("统计日期需要年、月、日") from exc
    try:
        return date.fromisoformat(raw.replace("/","-")).isoformat()
    except ValueError as exc:
        raise ValueError("统计日期需要年、月、日") from exc


def supplement_buyin(previous, incoming):
    """Complete a partial export only when the rows identify the same GMV report."""
    eligible = [row for row in incoming.values() if row.get("sourceRank", 1) <= 10]
    if not previous or len(eligible) >= 10 or not eligible:
        return incoming
    result = {row["id"]: row for row in previous}
    if all(row["id"] in result and all(result[row["id"]].get(key) == value for key, value in row.items())
           for row in eligible):
        return result
    rows = [*previous, *eligible]
    def source_identity(row):
        parsed = urlsplit(row.get("sourceUrl") or "")
        filters = sorted((key,value) for key,value in parse_qsl(parsed.query, keep_blank_values=True)
                         if key.replace("_","").lower() not in {"page","pageno","pagenum","pagenumber","pagesize","offset"})
        return parsed.scheme, parsed.netloc, parsed.path, tuple(filters), parsed.fragment
    sources = {source_identity(row) for row in rows}
    periods = {(row.get("periodStart"), row.get("periodEnd")) for row in rows}
    metrics = {re.search(r"支付金额|成交金额|gmv", header.group()).group()
               for row in rows if row.get("gmvMetric") and (header := metric_header(row["gmvMetric"]))}
    same_source = len(sources) == 1 and bool(rows[0].get("sourceUrl"))
    starts = {start for start, _ in periods if start}
    ends = {end for _, end in periods if end}
    source_dates = {}
    snapshot_ids = set()
    if same_source:
        for key, value in parse_qsl(urlsplit(rows[0]["sourceUrl"]).query):
            key = key.replace("_","").lower()
            if key in ("snapshotid","reportid") and value.strip():
                snapshot_ids.add(value)
            if key in ("startdate","enddate"):
                try:
                    source_dates.setdefault(key, set()).add(report_date(value))
                except ValueError:
                    raise PartialReportMismatch("百应来源页的统计日期无法核对，请提供完整前十条。") from None
    starts.update(source_dates.get("startdate", ()))
    ends.update(source_dates.get("enddate", ()))
    dated = len(periods) == 1 and all(next(iter(periods))) or set(source_dates) == {"startdate", "enddate"}
    consistent = len(starts) <= 1 and len(ends) <= 1 and not (starts and ends and min(starts) > min(ends))
    if not same_source or not consistent or not (dated or len(snapshot_ids) == 1) or len(metrics) > 1:
        raise PartialReportMismatch("本次不足十条，无法确认与已有百应记录是同一份榜单。请核对来源页、统计起止日期和成交指标，或导入完整前十条。")
    for row in eligible:
        old = result.get(row["id"])
        if len(previous) == 10 and not old:
            raise PartialReportMismatch("已有完整前十条。如需更换榜单内的作品，请导入完整的新榜单。")
        if old and (old.get("gmvCents") != row["gmvCents"] or
                    old.get("sourceRank") and row.get("sourceRank") and old["sourceRank"] != row["sourceRank"]):
            raise PartialReportMismatch("同一榜单内该视频已有不同的成交金额或来源排名。请核对后导入完整前十条进行更正。")
        result[row["id"]] = {**(old or {}), **row}
    return result