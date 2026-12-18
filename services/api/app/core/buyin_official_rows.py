"""Identifiers and checks for a complete settlement table captured in an official browser."""
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

from app.core.errors import ApiError

KIND = "official_report_rows"
CHINA = timezone(timedelta(hours=8))


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode("utf8")).hexdigest()


def work_url(value):
    if not value:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"https://(?:www\.)?douyin\.com/video/\d{1,32}", value):
        raise ValueError("作品链接需要官方详情中的抖音视频地址")
    return "https://www.douyin.com/video/" + value.rsplit("/", 1)[1]


def capture_count(binding):
    partial, count = binding.get("partial", False), binding.get("availableRows", 10)
    if (type(partial) is not bool or type(count) is not int or not 1 <= count <= 10
            or partial != (count < 10) or partial and binding.get("sourceExhausted") is not True):
        raise ValueError("部分官方榜单须明确证明来源已耗尽并保留全部实际名次")
    return count


def read_capture(binding, sku):
    report = binding["reportUrl"]
    address = urlsplit(report)
    observed = datetime.fromisoformat(binding["observedAt"])
    if (not sku.isdecimal() or binding.get("productId") != sku or binding.get("rankingMetric") != "settlement"
            or address.scheme != "https" or address.netloc != "buyin.jinritemai.com"
            or binding.get("periodLabel") != "近30天" or binding.get("page") != 1
            or binding.get("sortVerified") is not True or binding.get("sortField") not in ("结算金额", "本品结算金额")
            or binding.get("sortDirection") not in ("desc", "descending") or observed.tzinfo is None
            or observed.astimezone(CHINA).date().isoformat() != binding.get("observedOn")
            or observed > datetime.now(timezone.utc) + timedelta(minutes=2)):
        raise ValueError("只接受该商品在百应近30天结算金额降序第一页的完整观察")
    rows = binding["rows"]
    count = capture_count(binding)
    if len(rows) != count or [r.get("settlementRank") for r in rows] != list(range(1,count+1)):
        raise ValueError("官方榜单须完整保留前十名，或来源已耗尽时的全部连续原行")
    entries = []
    events = {}
    links = set()
    for row in rows:
        rank, author, caption, published, raw_date = (row.get("settlementRank"), row.get("author"),
            row.get("description"), row.get("publishedAt"), row.get("sourcePublishedDate",row.get("publishedAt")))
        try:
            raw_date_ok = isinstance(raw_date, str) and (
                raw_date.replace("/", "-") == published
                or date(*map(int, re.split(r"[-/.]", raw_date.strip()))).isoformat() == published
            )
        except (TypeError, ValueError):
            raw_date_ok = False
        if (type(rank) is not int or not isinstance(author,str) or not 0 < len(author.strip()) <= 300
                or not isinstance(caption,str) or not caption.strip() or len(caption)>120000
                or caption.rstrip().endswith(("…","...")) or not date.fromisoformat(published) <= observed.astimezone(CHINA).date()
                or not raw_date_ok
                or not isinstance(row.get("settlementAmountText"),str) or not row["settlementAmountText"].strip()
                or not isinstance(row.get("salesVolumeText"),str) or not row["salesVolumeText"].strip()
                or row.get("sourceUrl",report) != report):
            raise ValueError(f"第 {rank} 行缺少可辨认的作者、日期、完整原文或原始成交数据")
        # Equal captions on the same day can be different official rows when
        # their published settlement/sales bands differ. Rows that are identical
        # in every captured field still require distinct work links.
        event = (author.strip(), published, caption.strip(),
                 row["settlementAmountText"].strip(), row["salesVolumeText"].strip())
        link = work_url(row.get("url"))
        # Exhausted partial observations retain distinct official ranks even when
        # captions coincide. Their work links remain pending; they do not complete
        # a ten-work board. A repeated verified work URL is never a new work.
        prior = events.get(event)
        if (prior is not None and not binding.get("partial") and (not link or None in prior)) or (link and link in links):
            raise ValueError("同一榜单出现重复作品或重复原行")
        events.setdefault(event,set()).add(link)
        if link:
            links.add(link)
        entries.append((rank,caption,author,raw_date,row["settlementAmountText"],row["salesVolumeText"]))
    # The earlier authorized partial importer used precisely these original fields in this order.
    def fingerprint(entries):
        return "workbench-capture-" + digest([report,binding["observedAt"],entries])
    snapshot = fingerprint(entries)
    supplied = binding.get("sourceSnapshotId")
    if supplied and supplied != snapshot:
        legacy_dates = [(r,c,a,dt.replace("-","/"),m,q) for r,c,a,dt,m,q in entries]
        if supplied != fingerprint(legacy_dates):
            raise ValueError("提交的快照标识与同次官方观测时间和十条原行不一致")
        snapshot = supplied
    cooked = []
    for row in rows:
        rank = row["settlementRank"]
        original_id = "buyin_row_" + digest([sku,snapshot,rank])[:32]
        link = work_url(row.get("url"))
        cooked.append({**row,"sourceSnapshotId":snapshot,"officialRowId":original_id,"url":link,
            "evidenceType":"official_report_row","linkStatus":"verified" if link else "pending",
            "rankingMetric":"settlement","platform":"抖音","commerce":True,"sourceUrl":report,"descriptionSourceUrl":report,
            "title":row.get("title") or row["description"][:300],"settlementSortEvidence":"descending_column",
            **{k:binding[k] for k in ("periodLabel","observedOn","periodStart","periodEnd") if binding.get(k)}})
    return snapshot, cooked


def reconcile_links(previous, incoming):
    """For a replay of the same official observation, only allow additive link evidence."""
    by_rank = {r["settlementRank"]: r for r in previous}
    for row in incoming:
        old = by_rank.get(row["settlementRank"])
        if not old or old.get("sourceSnapshotId") != row["sourceSnapshotId"]:
            continue
        keys = ("sourceUrl","settlementAmountText","salesVolumeText","description","publishedAt")
        try:
            old_link = work_url(old.get("url"))
            row_link = work_url(row.get("url"))
        except ValueError as exc:
            raise ApiError(409, "既有官方原行的作品链接格式无效，请复核原始榜单。") from exc
        if (any(old.get(k) != row.get(k) for k in keys) or old.get("author",row["author"]) != row["author"]
                or old_link and row_link and old_link != row_link):
            raise ApiError(409,"该名次与既有官方原行或已核对作品不同，请复核原始榜单。")
        if old_link:
            row["url"], row["linkStatus"] = old_link, "verified"
        if old.get("id") and (old.get("officialRowId") or len(previous)==10 and old.get("url")):
            row["id"] = old["id"]
    links = [r["url"] for r in incoming if r.get("url")]
    if len(links)!=len(set(links)):
        raise ApiError(409,"同一作品链接不能绑定到两个结算名次。")
