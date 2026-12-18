"""Parse an operator's Buyin CSV/XLSX export without modifying original copy."""

import csv
import io
import re
import unicodedata
from pathlib import PurePath
from zipfile import BadZipFile, ZipFile
from xml.etree.ElementTree import ParseError

from pydantic import HttpUrl, TypeAdapter, ValidationError

from app.core.errors import ApiError
from app.core.research.evidence import douyin_video_url
from app.core.research.gmv import UNITS, amount, format_numeric, metric_header, report_date

MAX_FILE = 6 * 1024**2
MAX_ROWS = 2000
MAX_COLUMNS = 100
HEADERS = {
    "url": {"视频链接", "短视频链接", "作品链接", "视频地址", "url"},
    "title": {"视频标题", "短视频标题", "作品标题", "视频名称", "title"},
    "description": {"完整原始描述", "视频描述", "视频原始描述", "视频完整描述", "原始描述", "完整描述", "description"},
    "productUrl": {"商品链接", "产品链接", "producturl"},
    "cartUrl": {"小黄车链接", "小黄车商品链接", "视频挂车链接", "挂车商品链接", "carturl"},
    "transcript": {"逐字稿", "转录", "转写", "口播原文", "transcript"},
    "periodStart": {"统计开始日期","统计起始日期","起始日期","开始日期","periodstart"},
    "periodEnd": {"统计截止日期","统计结束日期","截止日期","结束日期","periodend"},
    "sourceRank": {"gmv排名","成交金额排名","短视频成交金额排名","支付金额排名","短视频支付金额排名","sourcerank"},
    "settlementRank": {"结算排名","结算金额排名","本品结算排名","本品结算金额排名","结算榜排名","settlementrank"},
    "salesVolumeText": {"销量","本品销量","销售件数","成交件数","商品销量","salesvolumetext"},
    "observedOn":{"观察日期","观察日","榜单观察日","observedon"},
    "periodLabel":{"统计期间","统计范围","时间范围","periodlabel"},
    "sourceSnapshotId":{"报表快照id","官方快照id","sourcesnapshotid"},
    "gmvMetric": {"原指标名", "原指标", "金额口径", "gmvmetric"},
    "sourceUnit": {"原金额单位", "金额单位", "sourceunit"},
}
WORK_COLUMNS = {"url", "title"}
LINK_FORMULA = re.compile(r'=HYPERLINK\(\s*"(https?://[^"\s]+)"\s*[,;]\s*"[^"]*"\s*\)', re.I)
WEB_URL = TypeAdapter(HttpUrl)


def columns(header):
    found, unit = {}, None
    for index, cell in enumerate(header):
        name = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(cell or "")).strip().lower())
        match = metric_header(name)
        settlement = re.fullmatch(r"(?:本品|商品|视频)?结算金额(?:[(/]?(亿元|万元|元|分)\)?)?",name)
        field = "settlementAmountText" if settlement else "gmv" if match else next((key for key, labels in HEADERS.items() if name in labels), None)
        if field:
            if field in found:
                raise ApiError(400, f"导出文件包含重复列 {name}，请保留一个明确口径。")
            found[field] = index
        if match:
            unit = match[1]
    if "gmv" not in found and "gmvMetric" in found:
        amount_columns = [i for i, value in enumerate(header) if str(value or "").strip() == "金额"]
        if len(amount_columns) == 1:
            found["gmv"] = amount_columns[0]
    return found, unit


def extract_url(value, field):
    raw = str(value or "").strip()
    formula = LINK_FORMULA.fullmatch(raw)
    if formula:
        raw = formula[1]
    try:
        return str(WEB_URL.validate_python(raw))
    except ValidationError as exc:
        raise ValueError(f"{field}需要可打开的 HTTP(S) 链接") from exc


class CellFormula(str):
    """Literal workbook formula. Only a fixed hyperlink target can be read."""


def read_table(lines, hyperlinks=None):
    iterator = enumerate(lines, start=1)
    for line, cells in iterator:
        if line > 12:
            return None
        mapping, unit = columns(cells)
        settlement="settlementAmountText" in mapping
        period=({"periodStart","periodEnd"} <= mapping.keys() or {"periodLabel","observedOn"} <= mapping.keys())
        if settlement and WORK_COLUMNS <= mapping.keys() and ("settlementRank" not in mapping or not period):
            raise ApiError(400,"本品结算榜请提供官方结算排名和近30天统计期间；另列的成交金额不能证明作品属于 GMV 前十。")
        if WORK_COLUMNS <= mapping.keys() and ("gmv" in mapping or settlement and period):
            metric = str(cells[mapping["gmv"]]).strip() if "gmv" in mapping else ""
            settle_unit=None
            if settlement:
                label=unicodedata.normalize("NFKC",str(cells[mapping["settlementAmountText"]]))
                declared=re.search(r"(亿元|万元|元|分)\)?$",label.strip())
                settle_unit=declared[1] if declared else None
            break
    else:
        return None

    rows = []
    for line, cells in iterator:
        if not any(value is not None and (not isinstance(value, str) or value.strip()) for value in cells):
            continue
        if len(cells) > MAX_COLUMNS or len(rows) >= MAX_ROWS:
            raise ApiError(413, "导出表格最多支持 2,000 条数据和 100 列。")
        values = {field: cells[index] if index < len(cells) else None for field, index in mapping.items()}
        try:
            for field in ("url", "productUrl", "cartUrl"):
                if field in mapping and hyperlinks:
                    values[field] = hyperlinks.get((line, mapping[field] + 1), values[field])
            if isinstance(values["title"], CellFormula) or isinstance(values.get("description"), CellFormula):
                raise ValueError("作品标题和描述须为原文，不能使用公式")
            if isinstance(values.get("transcript"), CellFormula):
                raise ValueError("转录必须是原文，不能使用公式")
            title_val = values["title"]
            if isinstance(title_val, (int, float)) and not isinstance(title_val, bool):
                title_val = format_numeric(title_val)
            if not isinstance(title_val, str) or not title_val.strip():
                raise ValueError("缺少视频标题")
            values["title"] = title_val
            for opt_text in ("description", "transcript"):
                raw_opt = values.get(opt_text)
                if isinstance(raw_opt, CellFormula):
                    raise ValueError(f"{opt_text} 不能使用工作表公式")
                if raw_opt is None:
                    values.pop(opt_text, None)
                    continue
                if isinstance(raw_opt, (int, float)) and not isinstance(raw_opt, bool):
                    raw_opt = format_numeric(raw_opt)
                raw_str = str(raw_opt)
                if raw_str.strip():
                    values[opt_text] = raw_str
                else:
                    values.pop(opt_text, None)
            for opt_text in ("periodLabel", "sourceSnapshotId", "gmvMetric", "sourceUnit"):
                raw_opt = values.get(opt_text)
                if isinstance(raw_opt, CellFormula):
                    raise ValueError(f"{opt_text} 不能使用工作表公式")
                if raw_opt is None:
                    values.pop(opt_text, None)
                    continue
                if isinstance(raw_opt, (int, float)) and not isinstance(raw_opt, bool):
                    raw_opt = format_numeric(raw_opt)
                cleaned_opt = str(raw_opt).strip()
                if cleaned_opt:
                    values[opt_text] = cleaned_opt
                else:
                    values.pop(opt_text, None)
            values["url"] = extract_url(values["url"], "视频链接")
            if not douyin_video_url(values["url"]):
                raise ValueError("视频链接须指向具体抖音作品")
            prod_raw = values.get("productUrl")
            if prod_raw is not None and str(prod_raw).strip():
                values["productUrl"] = extract_url(prod_raw, "商品链接")
            else:
                values.pop("productUrl", None)
            cart = values.pop("cartUrl", None)
            if cart is not None and str(cart).strip():
                values["productCards"] = [{"url": extract_url(cart, "小黄车商品链接"), "source": "authorized_report"}]
                values["cardChecked"] = True
            if settlement:
                values.update(rankingMetric="settlement",settlementSortEvidence="source_rank")
                if values.get("settlementAmountText") is None or isinstance(values["settlementAmountText"],CellFormula):
                    raise ValueError("需要官方显示的原始结算金额或档位")
                values["settlementAmountText"]=format_numeric(values["settlementAmountText"]).strip()
                if not values["settlementAmountText"]:
                    raise ValueError("需要官方显示的原始结算金额或档位")
                if settle_unit:
                    values["settlementUnit"]=settle_unit
                if values.get("salesVolumeText") is not None:
                    if isinstance(values["salesVolumeText"],CellFormula):
                        raise ValueError("销量不能是工作表公式")
                    sales_text = format_numeric(values["salesVolumeText"]).strip()
                    if sales_text:
                        values["salesVolumeText"] = sales_text
                    else:
                        values.pop("salesVolumeText", None)
            raw_gmv = values.get("gmv")
            gmv_blank = raw_gmv is None or (isinstance(raw_gmv, str) and raw_gmv.strip() in ("", "-", "--", "—", "暂无", "未披露"))
            if not settlement or not gmv_blank:
                declared_metric = str(values.get("gmvMetric") or metric).strip()
                metric_match = metric_header(declared_metric)
                if not metric_match:
                    raise ValueError("原指标须为 GMV、成交金额或支付金额")
                separate_unit = str(values.pop("sourceUnit", "") or "").strip()
                if separate_unit and separate_unit not in UNITS:
                    raise ValueError("金额单位须明确为元、万元、亿元或分")
                units = {u for u in (unit, metric_match[1], separate_unit) if u}
                if len(units) > 1:
                    raise ValueError("成交金额的列单位与原金额单位冲突")
                values["sourceAmount"] = format_numeric(values["gmv"]).strip()
                try:
                    values["gmv"], stated_unit = amount(values["gmv"], next(iter(units), None))
                except ValueError:
                    from app.core.research.rankings import money_bounds
                    if not settlement or money_bounds(values["sourceAmount"],next(iter(units),None))[2]:
                        raise
                    values["gmvDisplayText"]=values.pop("sourceAmount")
                    values.pop("gmv")
                    stated_unit=None
                values["gmvMetric"] = declared_metric
                if stated_unit:
                    values["sourceUnit"] = stated_unit
                elif settlement and "gmv" in values:
                    values["gmvDisplayText"]=values.pop("sourceAmount")
                    values.pop("gmv")
            else:
                values.pop("gmv",None)
                values.pop("gmvMetric",None)
                values.pop("sourceUnit",None)
            for key in ("periodStart","periodEnd","observedOn","sourceRank","settlementRank"):
                raw_field = values.get(key)
                if raw_field is None or (isinstance(raw_field, str) and not raw_field.strip()):
                    values.pop(key,None)
                elif key in ("sourceRank","settlementRank"):
                    if isinstance(raw_field, (bool, CellFormula)):
                        raise ValueError("来源排名需要正整数")
                    if isinstance(raw_field, float):
                        if not raw_field.is_integer() or raw_field < 1:
                            raise ValueError("来源排名需要正整数")
                        values[key] = int(raw_field)
                    else:
                        rank_str = str(raw_field).strip()
                        if not rank_str.isdecimal() or int(rank_str)<1:
                            raise ValueError("来源排名需要正整数")
                        values[key]=int(rank_str)
                else:
                    values[key]=report_date(raw_field)
        except ValueError as exc:
            raise ApiError(400, f"表格第 {line} 行：{exc}。") from exc
        rows.append({**values, "platform": "抖音"})
    if not rows:
        raise ApiError(400, "导出文件只有表头，请加入视频记录。")
    return rows


def worksheet_links(archive, path):
    from defusedxml import ElementTree as safe_xml
    from openpyxl.packaging.relationship import get_rels_path
    from openpyxl.utils.cell import coordinate_to_tuple

    declarations = {}
    with archive.open(path) as source:
        for _, node in safe_xml.iterparse(source):
            local = node.tag.rsplit("}", 1)[-1]
            if local == "c" and node.get("r"):
                row, col = coordinate_to_tuple(node.get("r"))
                if row > MAX_ROWS + 12 or col > MAX_COLUMNS:
                    raise ApiError(413, "工作表行列数超出范围，请只保留导出的数据区域。")
            if local == "hyperlink" and node.get("ref") and ":" not in node.get("ref"):
                rel = node.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
                if rel:
                    declarations[coordinate_to_tuple(node.get("ref"))] = rel
            node.clear()
    if not declarations:
        return {}
    with archive.open(get_rels_path(path)) as source:
        targets = {rel.get("Id"): rel.get("Target") for rel in safe_xml.parse(source).getroot()
                   if rel.get("TargetMode") == "External" and rel.get("Type", "").endswith("/hyperlink")}
    return {cell: targets[rel] for cell, rel in declarations.items() if rel in targets}


def xlsx_rows(data):
    from openpyxl import DEFUSEDXML, load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    if not DEFUSEDXML:
        raise ApiError(503, "请安装并启用 defusedxml 后读取 XLSX 文件。")
    try:
        with ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 256 or sum(x.file_size for x in entries) > 32 * 1024**2:
                raise ApiError(413, "工作簿解压内容过大，请单独导出 GMV 数据表。")
            links = {item.filename: worksheet_links(archive, item.filename) for item in entries
                     if re.fullmatch(r"xl/worksheets/[^/]+\.xml", item.filename)}
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=False, keep_links=False)
        try:
            found = None
            if len(book.worksheets) > 20:
                raise ApiError(413, "工作表过多，请单独导出 GMV 数据表。")
            for sheet in book.worksheets:
                if sheet.sheet_state != "visible":
                    continue
                if (sheet.max_row or 0) > MAX_ROWS + 12 or (sheet.max_column or 0) > MAX_COLUMNS:
                    raise ApiError(413, "工作表行列数超出范围，请只保留导出的数据区域。")
                cells = sheet.iter_rows(max_row=MAX_ROWS + 12, max_col=MAX_COLUMNS)
                values = ([CellFormula(c.value) if c.data_type == "f" else c.value for c in row] for row in cells)
                rows = read_table(values, links.get(sheet._worksheet_path))
                if rows is not None:
                    if found is not None:
                        raise ApiError(400, "检测到多张 GMV 数据表，请单独导出当前商品的一张表。")
                    found = rows
            return found
        finally:
            book.close()
    except ApiError:
        raise
    except (BadZipFile, InvalidFileException, ParseError, OSError, ValueError, KeyError, IndexError,
            TypeError, SyntaxError, RuntimeError) as exc:
        raise ApiError(400, "无法读取 XLSX 文件，请使用标准的未加密工作簿。") from exc


def parse_buyin_file(filename, data):
    if not data or len(data) > MAX_FILE:
        raise ApiError(413, "文件不能为空，最大为 6 MiB。")
    extension = PurePath(filename or "").suffix.lower()
    if extension == ".xlsx":
        rows = xlsx_rows(data)
    elif extension == ".csv":
        try:
            try:
                decoded = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                decoded = data.decode("gb18030")
            if "\x00" in decoded:
                raise ValueError("invalid text")
            rows = read_table(csv.reader(io.StringIO(decoded, newline=""), strict=True))
        except (UnicodeError, csv.Error, ValueError) as exc:
            raise ApiError(400, "无法读取 CSV，请使用 UTF-8 或 GB18030 编码及英文逗号分隔。") from exc
    else:
        raise ApiError(415, "请上传 .csv 或 .xlsx 格式的百应导出文件。")
    if rows is None:
        raise ApiError(400, "未识别百应榜单表头。请提供作品链接和标题，以及精确成交金额，或本品结算金额、结算排名及近30天统计期间。")
    return rows